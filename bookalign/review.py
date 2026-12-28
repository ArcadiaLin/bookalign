"""Plan and replay bounded alignment reviews without modifying the original JSON."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import dataclass
from decimal import InvalidOperation
import json
from math import isfinite
import os
from pathlib import Path

from bookalign.align.windows import Window, review_windows
from bookalign.alignment_json import load_alignment_snapshot
from bookalign.decision_session import DecisionSession, JevBackend
from bookalign.decisions import (
    group_followups, interpret, interpret_audit, interpret_followup, make_audit_query, make_followup_query,
    make_query,
)
from bookalign.gemini import GeminiBackend
from bookalign.models.types import AlignmentResult
from bookalign.output_paths import check_outputs


@dataclass(frozen=True)
class ReviewTask:
    offset: int
    source: list[str]
    target: list[str]
    window: Window

    @property
    def start(self) -> int:
        return self.offset + self.window.start

    @property
    def stop(self) -> int:
        return self.offset + self.window.stop


def _chapter_ranges(alignment: AlignmentResult, *, isolate_crossings: bool = False):
    """Stop at chapter, user slice and human correction boundaries."""
    start = 0
    last = [None, None]
    for index, pair in enumerate(alignment.pairs):
        if not pair.source and not pair.target:
            raise ValueError(f"Empty alignment step at pair {index}")
        if pair.locked or (isolate_crossings and any(
            len({s.chapter_idx for s in units}) > 1 for units in (pair.source, pair.target)
        )):
            if start < index:
                yield start, index
            start = index + 1
            last = [None, None]
            continue
        if not isfinite(pair.score) or (alignment.score_kind == "path_margin" and pair.score < 0):
            raise ValueError(f"Invalid score at pair {index}")
        current = []
        for segments in (pair.source, pair.target):
            chapters = {s.chapter_idx for s in segments}
            if len(chapters) > 1:
                raise ValueError(f"Split cross-chapter pair {index} before local review")
            current.append(next(iter(chapters), None))
        if ((index > start and pair.job_id != alignment.pairs[index - 1].job_id)
                or any(new is not None and old is not None and new != old for old, new in zip(last, current))):
            yield start, index
            start = index
            last = [None, None]
        last = [old if new is None else new for old, new in zip(last, current)]
    if start < len(alignment.pairs):
        yield start, len(alignment.pairs)


def plan_reviews(
    alignment: AlignmentResult, *, stride: int = 32, candidates: int = 5,
    pair_range: tuple[int, int] | list[int] | None = None,
) -> list[ReviewTask]:
    if pair_range is not None and (
        not isinstance(pair_range, (list, tuple)) or len(pair_range) != 2
        or any(type(n) is not int for n in pair_range)
        or not 0 <= pair_range[0] < pair_range[1] <= len(alignment.pairs)
        or pair_range[1] - pair_range[0] > 32
    ):
        raise ValueError("Select 1 to 32 consecutive pairs using zero-based START and exclusive STOP")
    tasks = []
    for start, stop in _chapter_ranges(alignment):
        local = None
        if pair_range is not None:
            if pair_range[0] < start or pair_range[1] > stop:
                continue
            local = pair_range[0] - start, pair_range[1] - start
        pairs = alignment.pairs[start:stop]
        left = [s.text for p in pairs for s in p.source]
        right = [s.text for p in pairs for s in p.target]
        steps = tuple((len(p.source), len(p.target)) for p in pairs)
        margins = tuple(p.score for p in pairs) if alignment.score_kind == "path_margin" else None
        for window in review_windows(left, right, steps, margins, rules=alignment.aligner_name != "length",
                                     stride=stride, candidates=candidates, manual_range=local,
                                     anchors=alignment.aligner_name == "length-anchors"):
            tasks.append(ReviewTask(start, left, right, window))
    if pair_range is not None and len(tasks) != 1:
        raise ValueError("Keep the pair range inside one chapter and slice, without crossing locked pairs")
    return tasks


def _spread(items: list[ReviewTask]):
    """Visit midpoints of successively shorter intervals across the entire book."""
    queue = deque([(0, len(items))])
    while queue:
        left, right = queue.popleft()
        if left < right:
            mid = (left + right) // 2
            yield items[mid]
            queue.extend([(left, mid), (mid + 1, right)])


def prioritize(tasks: list[ReviewTask]):
    # Keep one slot in four for apparently unambiguous stretches when possible.
    checks = list(_spread([t for t in tasks if "spot_check" in t.window.reasons]))
    risks = sorted(_spread([t for t in tasks if "spot_check" not in t.window.reasons]),
                   key=lambda t: t.window.priority)
    for index in range(max((len(risks) + 2) // 3, len(checks))):
        yield from risks[index * 3:index * 3 + 3]
        if index < len(checks):
            yield checks[index]


def plan_requests(tasks: list[ReviewTask], mode: str, *, backend, audit_batch_size: int = 4):
    """Pack eligible windows in rank order without making a request."""
    if type(audit_batch_size) is not int or not 1 <= audit_batch_size <= 8:
        raise ValueError("Audit batch size must be between 1 and 8")
    pending = []
    accepts = getattr(backend, "accepts", None)

    def audit(group):
        return make_audit_query([(t.window, t.source, t.target) for t in group])

    for task in tasks:
        if len(task.window.candidates) < 2:
            continue
        if mode != "audit":
            yield [task], make_query(task.window, task.source, task.target, mode)
            continue
        if pending and (len(pending) == audit_batch_size
                        or (accepts and not accepts(audit([*pending, task])))):
            yield pending, audit(pending)
            pending = []
        pending.append(task)
    if pending:
        yield pending, audit(pending)


def _followup_batches(tasks, by_start, backend, limit):
    """Screen first. Missing or failed audits cannot start a second request."""
    suspects = [t for t in tasks if by_start[t.start].get("agreement_probability", 1) < 0.5]
    accepts = getattr(backend, "accepts", None)
    pending = []
    for task in sorted(suspects, key=lambda t: by_start[t.start]["agreement_probability"]):
        query = make_followup_query(task.window, task.source, task.target)
        style = "text"
        if accepts and not accepts(query):
            query = make_query(task.window, task.source, task.target)
            style = "labels"
        if pending and (len(pending) == limit or
                        (accepts and not accepts(group_followups([q for _, q, _ in pending] + [query])))):
            yield pending
            pending = []
        pending.append((task, query, style))
    if pending:
        yield pending


def _record_followup(info, task, query, style, response, request, prefix, threshold):
    info["questions"] += len(query.questions)
    info["followup"] = {"request": request, "options": style, "prefix": prefix,
                        **{k: response[k] for k in ("key", "origin", "reason") if k in response}}
    if "answers" not in response:
        return
    answers = {name: response["answers"][prefix + name] for name in query.questions}
    result = interpret_followup(query, answers, task.window, threshold)
    if result["status"] == "suggest":
        info.pop("reason", None)
    elif info["status"] == "flag":
        result["status"] = "flag"
    info.update(result)


def review(
    alignment: AlignmentResult, *, session: DecisionSession | None = None,
    mode: str = "links", threshold: float = 0.85, stride: int = 32, candidates: int = 5,
    audit_batch_size: int = 4, followup_batch_size: int = 1,
    pair_range: tuple[int, int] | list[int] | None = None,
) -> dict:
    if not 0.5 < threshold <= 1:
        raise ValueError("threshold must be in (0.5, 1]")
    if mode not in ("paths", "links", "audit", "cascade"):
        raise ValueError("mode must be paths, links, audit or cascade")
    if type(followup_batch_size) is not int or not 1 <= followup_batch_size <= 4:
        raise ValueError("Follow-up batch size must be between 1 and 4")
    primary = "audit" if mode == "cascade" else mode
    tasks = list(prioritize(plan_reviews(alignment, stride=stride, candidates=candidates, pair_range=pair_range)))
    by_start = {}
    for rank, task in enumerate(tasks, 1):
        by_start[task.start] = {
            **task.window.summary(), "pairs": [task.start, task.stop], "id": f"window-{task.start:06d}",
            "rank": rank, "questions": 0, "status": "review", "reason": "no_alternative",
        }
    backend = session.backend if session else JevBackend()
    size = getattr(backend, "request_bytes", None)
    planned_bytes = 0 if size else None
    requests = 0
    for batch, query in plan_requests(tasks, primary, backend=backend, audit_batch_size=audit_batch_size):
        requests += 1
        if size:
            planned_bytes += size(query)
        response = session.ask(query) if session else {"status": "review", "reason": "local_only"}
        for n, task in enumerate(batch, 1):
            info = by_start[task.start]
            del info["reason"]
            info.update(request=requests, questions=1 if primary == "audit" else len(query.questions))
            if "answers" not in response:
                info.update(response)
            elif primary == "audit":
                name = f"w{n}"
                info.update(key=response["key"], origin=response["origin"], question=name)
                info.update(interpret_audit(response["answers"][name]["noul"], threshold))
            else:
                info.update(response)
                info.update(interpret(query, response["answers"], task.window, threshold))
    first_pass = requests
    if mode == "cascade" and session is not None:
        for followups in _followup_batches(tasks, by_start, backend, followup_batch_size):
            grouped = group_followups([q for _, q, _ in followups])
            requests += 1
            if size:
                planned_bytes += size(grouped)
            response = session.ask(grouped)
            for index, (task, query, style) in enumerate(followups, 1):
                prefix = f"w{index}_" if len(followups) > 1 else ""
                _record_followup(by_start[task.start], task, query, style, response, requests, prefix, threshold)
    items = sorted(by_start.values(), key=lambda item: item["pairs"][0])
    return {
        "version": 1, "pair_count": len(alignment.pairs), "score_kind": alignment.score_kind,
        "locked_pairs": sum(p.locked for p in alignment.pairs),
        **({"pair_range": list(pair_range)} if pair_range is not None else {}),
        "planned_requests": requests, "planned_request_bytes": planned_bytes,
        **({"audit_batch_size": audit_batch_size} if primary == "audit" else {}),
        **({"planned_followups": requests - first_pass, "followup_batch_size": followup_batch_size,
            "followup_windows": sum("followup" in item for item in items)} if mode == "cascade" else {}),
        "planned_questions": sum(t["questions"] for t in items),
        "stride": stride, "candidates": candidates, "mode": mode, "threshold": threshold,
        "usage": session.summary() if session else {"mode": "off", "requests": 0, "estimated_usd": 0.0},
        "counts": dict(Counter(item["status"] for item in items)),
        "windows": items,
    }


def write_review_artifacts(
    source: Path, output: Path, html: Path | None = None, *, evaluator=review, **options,
) -> tuple[AlignmentResult, dict]:
    """Render a queue and an optional editor from one immutable file snapshot."""
    session = options.get("session")
    check_outputs([source, *(options.get("books") or ())], [output, html],
                  directories=[session.cache_dir] if session else [])
    alignment, identity = load_alignment_snapshot(source)
    result = evaluator(alignment, **options)
    result["alignment_sha256"] = identity
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    if html:
        from bookalign.review_html import write_review_html

        write_review_html(alignment, result, html)
    return alignment, result


def add_decision_options(parser: argparse.ArgumentParser, *, payload: str = "selected passages") -> None:
    parser.add_argument("--dm", choices=("off", "replay", "jev", "gemini-replay", "gemini"), default="off",
                        help=f"Only jev and gemini send {payload} to a provider and may incur charges. "
                             "Use replay for Jev or gemini-replay for Gemini to read the local cache only.")
    parser.add_argument("--env-file", type=Path, help="Explicit Gemini settings file, only with --dm gemini")
    parser.add_argument("--cache-dir", type=Path, help="Default: decision-cache beside the report")
    parser.add_argument("--max-requests", type=int, default=250)
    parser.add_argument("--max-input-tokens", type=int, help="Default 200000 (Jev) or 300000 (Gemini)")
    parser.add_argument("--max-usd", help="Default 0.01 (Jev) or 0.03 (Gemini)")


def decision_session(parser: argparse.ArgumentParser, args) -> DecisionSession | None:
    if args.dm == "jev" and not os.environ.get("TYPESAFE_API_KEY"):
        parser.error("Live Jev requires TYPESAFE_API_KEY")
    if args.env_file:
        if args.dm != "gemini":
            parser.error("--env-file requires --dm gemini")
        if any(p and p.resolve() == args.env_file.resolve() for p in (args.alignment, args.output, args.html)):
            parser.error("Keep the settings file separate from the input and review artifacts")
    if args.dm == "off":
        return None
    if args.dm == "gemini":
        check_outputs([args.env_file], [args.output, args.html])
        backend = GeminiBackend.from_environment(args.env_file)
    elif args.dm == "gemini-replay":
        backend = GeminiBackend()
    else:
        backend = JevBackend()
    return DecisionSession(
        backend, args.cache_dir or args.output.parent / "decision-cache", live=args.dm in ("jev", "gemini"),
        max_requests=args.max_requests, max_input_tokens=args.max_input_tokens, max_usd=args.max_usd,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alignment", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="Write a text-free JSON report")
    parser.add_argument("--html", type=Path, help="Optional local two-column review page containing book text")
    parser.add_argument("--stride", type=int, default=32, help="Spot-check interval, or 0 to disable")
    parser.add_argument("--candidates", type=int, default=5)
    parser.add_argument("--pair-range", type=int, nargs=2, metavar=("START", "STOP"),
                        help="Inspect only this zero-based half-open range of up to 32 pairs within a slice")
    parser.add_argument("--mode", choices=("links", "paths", "audit", "cascade"), default="links",
                        help="Audit only screens. Cascade follows likely mismatches with detailed choices")
    parser.add_argument("--audit-batch-size", type=int, help="Audit windows per request, 1–8 (default 4)")
    parser.add_argument("--followup-batch-size", type=int, help="Cascade follow-ups per request, 1–4 (default 1)")
    parser.add_argument("--threshold", type=float, default=0.85, help="Advisory only. Never applies changes")
    add_decision_options(parser)
    args = parser.parse_args()
    if args.audit_batch_size is not None and args.mode not in ("audit", "cascade"):
        parser.error("--audit-batch-size requires --mode audit or cascade")
    if args.followup_batch_size is not None and args.mode != "cascade":
        parser.error("--followup-batch-size requires --mode cascade")
    try:
        session = decision_session(parser, args)
        _, result = write_review_artifacts(
            args.alignment, args.output, args.html, session=session, mode=args.mode,
            threshold=args.threshold, stride=args.stride, candidates=args.candidates,
            pair_range=args.pair_range,
            audit_batch_size=4 if args.audit_batch_size is None else args.audit_batch_size,
            followup_batch_size=1 if args.followup_batch_size is None else args.followup_batch_size,
        )
    except (ValueError, InvalidOperation, OSError) as error:
        parser.error(str(error))
    print(json.dumps({key: result[key] for key in (
        "counts", "planned_requests", "planned_followups", "followup_windows",
        "planned_questions", "planned_request_bytes", "usage",
    ) if key in result}))


if __name__ == "__main__":
    main()
