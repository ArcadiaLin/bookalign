"""Offline review-budget curves. Score reachable reference paths or replay an existing cache."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
import json
from pathlib import Path
from random import Random

from benchmarks.replay_examples import EXAMPLES, ROOT, cases_from_book
from bookalign.align.aligner import align_segments
from bookalign.align.length import CPU_ALIGNERS, LengthAligner
from bookalign.align.path import Steps, decode
from bookalign.benchmark import Case, correspondences, differences, load_suite, measure, reference_links, summarize
from bookalign.decision_session import DecisionSession, JevBackend
from bookalign.decisions import make_query, interpret
from bookalign.models.types import Segment
from bookalign.review import ReviewTask, plan_reviews, prioritize


@dataclass
class _Chapter:
    case: Case
    path: Steps
    reference: tuple
    errors: set[int]


def _plan(cases: list[Case], stride: int, engine: str):
    chapters = {}
    tasks = []
    offset = 0
    for case in cases:
        result = align_segments(
            [Segment(t, "", 0, i, None) for i, t in enumerate(case.source)],
            [Segment(t, "", 0, i, None) for i, t in enumerate(case.target)],
            source_lang=case.language, target_lang=case.target_language,
            granularity="paragraph", aligner=LengthAligner.from_name(engine),
        )
        path = tuple((len(p.source), len(p.target)) for p in result.pairs)
        # Freeze a single closest full reference before evaluating the windows.
        def distance(ref):
            left, right = differences(path, (ref,))
            return len(left) + len(right), len(left)

        closest = min(case.gold, key=distance)
        case = replace(case, gold=(closest,))
        chapters[offset] = _Chapter(case, path, correspondences(closest), set(measure(case, path)["source_errors"]))
        tasks.extend(replace(t, offset=offset) for t in plan_reviews(result, stride=stride))
        offset += len(result.pairs)
    return chapters, list(prioritize(tasks))


def _reachable(task: ReviewTask, chapter: _Chapter, mode: str) -> Steps | None:
    w = task.window
    if mode == "links":
        return reference_links(w, chapter.reference)
    for path in w.candidates:
        src, tgt = correspondences(path)
        i, j = w.source_start, w.target_start
        if ([range(r.start + j, r.stop + j) for r in src] == chapter.reference[0][i:w.source_stop]
                and [range(r.start + i, r.stop + i) for r in tgt] == chapter.reference[1][j:w.target_stop]):
            return path
    return None


def _score(chapters, edits) -> dict:
    rows, fixed, spoiled = [], 0, 0
    for offset, chapter in chapters.items():
        path = list(chapter.path)
        for start, stop, new in sorted(edits.get(offset, []), reverse=True):
            path[start:stop] = new
        row = measure(chapter.case, tuple(path))
        remaining = set(row["source_errors"])
        fixed += len(chapter.errors - remaining)
        spoiled += len(remaining - chapter.errors)
        rows.append(row)
    return {"source_fixes": fixed, "source_regressions": spoiled, **summarize(rows)}


def curve(
    cases: list[Case], *, mode: str = "links", stride: int = 32, caps: list[int] | None = None,
    cache_dir: Path | None = None, threshold: float = 0.85, shuffle_seed: int | None = None,
    max_bytes: int | None = None, engine: str = "length-rules",
) -> dict:
    if not cases or mode not in ("links", "paths") or not 0.5 < threshold <= 1:
        raise ValueError("Expected cases, a valid mode and a threshold in (0.5, 1]")
    chapters, tasks = _plan(cases, stride, engine)
    if shuffle_seed is not None:
        Random(shuffle_seed).shuffle(tasks)
    n = sum(len(c.source) for c in cases)
    backend = JevBackend()
    replay = DecisionSession(backend, cache_dir) if cache_dir is not None else None
    edits = defaultdict(list)
    budget = [(cap, None) for cap in sorted(set(caps))] if caps is not None else [
        (n * rate // 5000, rate) for rate in (0, 50, 125, 250)
    ]
    if not budget or budget[0][0] < 0 or (max_bytes is not None and max_bytes < 0):
        raise ValueError("Expected nonnegative request caps")
    candidates = [task for task in tasks if len(task.window.candidates) >= 2]
    iterator = iter(candidates)
    requests = questions = oversized = request_bytes = 0
    rows = []
    for cap, rate in budget:
        while requests < cap and (task := next(iterator, None)) is not None:
            w = task.window
            query = make_query(w, task.source, task.target, mode)
            if not backend.accepts(query):
                oversized += 1
                continue
            size = backend.request_bytes(query)
            if max_bytes is not None and request_bytes + size > max_bytes:
                iterator = iter(())
                break
            request_bytes += size
            requests += 1
            questions += len(query.questions)
            chosen = None
            if replay:
                reply = replay.ask(query)
                if "answers" in reply:
                    decision = interpret(query, reply["answers"], w, threshold)
                    if decision["status"] == "suggest":
                        chosen = decode(decision["suggested_path"], w.source_stop - w.source_start,
                                        w.target_stop - w.target_start)
            else:
                chosen = _reachable(task, chapters[task.offset], mode)
            if chosen and chosen != query.original:
                edits[task.offset].append((w.start, w.stop, chosen))
        rows.append({
            "cap_per_5000": rate, "request_cap": cap, "windows_selected": requests,
            "questions": questions, "oversized_skipped": oversized, "request_bytes": request_bytes,
            "cache_hits": replay.hits if replay else None,
            "cached_input_tokens": replay.cached_tokens if replay else None,
            **_score(chapters, edits),
        })
    return {
        "evaluation": "cache_replay" if replay else "oracle_reachable",
        "mode": mode, "engine": engine, "stride": stride, "shuffle_seed": shuffle_seed, "max_bytes": max_bytes,
        "threshold": threshold if replay else None, "live_requests": 0, "eligible_windows": len(candidates),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--suite", type=Path)
    inputs.add_argument("--example", choices=tuple(EXAMPLES))
    parser.add_argument("--scenario", choices=("unchanged", "shift", "join"), default="shift")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--caps", nargs="+", type=int, help="Absolute window caps instead of caps per 5000 rows")
    parser.add_argument("--cache-dir", type=Path, help="Replay matching decisions only. No network access")
    parser.add_argument("--threshold", type=float, default=0.85)
    parser.add_argument("--stride", type=int, default=32)
    parser.add_argument("--max-bytes", type=int, help="Also cap total serialized request bytes, not tokens")
    parser.add_argument("--mode", choices=("links", "paths"), default="links")
    parser.add_argument("--engine", choices=CPU_ALIGNERS, default="length-rules")
    parser.add_argument("--shuffle-seed", type=int, help="Shuffle the same eligible windows to compare scheduling")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    path = args.suite or ROOT / "examples" / EXAMPLES[args.example]
    if args.output and args.output.resolve() == path.resolve():
        parser.error("Choose a separate report path")
    cases = load_suite(path) if args.suite else cases_from_book(path, args.example, args.scenario, args.offset)
    result = curve(cases, mode=args.mode, stride=args.stride, caps=args.caps, cache_dir=args.cache_dir,
                   threshold=args.threshold, shuffle_seed=args.shuffle_seed, max_bytes=args.max_bytes,
                   engine=args.engine)
    if args.example:
        result.update(example=args.example, scenario=args.scenario, offset=args.offset)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(result["evaluation"], result["mode"], "live requests: 0")
    for row in result["rows"]:
        print(row["windows_selected"], "windows,", row["source_errors"], "source errors,",
              row["source_errors_per_1000"], "per 1000, longest drift", row["longest_source_drift"],
              "fixed", row["source_fixes"], "regressions", row["source_regressions"])


if __name__ == "__main__":
    main()
