"""Proofread an existing alignment in reading order, with independent source and target cursors."""

from __future__ import annotations

import argparse
from collections import Counter
from decimal import InvalidOperation
import json
from pathlib import Path

from bookalign.align.path import encode
from bookalign.align.queues import Queues, Row, build_queues, expand_path, reciprocal_prefix
from bookalign.align.windows import review_intervals
from bookalign.decision_session import DecisionSession, JevBackend
from bookalign.models.types import AlignmentResult
from bookalign.proof_queries import chapter_query, neighbor_query, queue_answers, queue_query, row_query
from bookalign.review import _chapter_ranges, add_decision_options, decision_session, write_review_artifacts
from bookalign.slices import inspect_saved_books


class _Requests:
    """Keep a text-free account of every screen and retry, including skipped requests."""

    def __init__(self, session: DecisionSession | None):
        self.session = session
        self.backend = session.backend if session else JevBackend()
        self.log = []

    def accepts(self, query):
        check = getattr(self.backend, "accepts", None)
        return check is None or check(query)

    def ask(self, query, ranges):
        measure = getattr(self.backend, "request_bytes", None)
        entry = {
            "number": len(self.log) + 1, "stage": query.mode.removeprefix("proof_"),
            "pairs": ranges, "questions": len(query.questions), "bytes": measure(query) if measure else None,
        }
        self.log.append(entry)
        if not self.accepts(query):
            reply = {"reason": "oversized_window"}
        elif self.session is None:
            reply = {"reason": "local_only"}
        else:
            reply = self.session.ask(query)
        entry.update({k: reply[k] for k in ("origin", "key", "reason") if k in reply})
        return entry, reply.get("answers")

    def batches(self, items, size, make):
        pending = []
        for item in items:
            if pending and (len(pending) == size or not self.accepts(make([*pending, item]))):
                yield pending, make(pending)
                pending = []
            pending.append(item)
        if pending:
            yield pending, make(pending)


def _chapter_pass(blocks: list[Queues], entries, requests, scope, threshold):
    ready = []
    for n, (block, entry) in enumerate(zip(blocks, entries, strict=True)):
        if not block.left or not block.right:
            entry["status"] = "one_sided"
        elif scope == "rows":
            entry["status"] = "bypassed"
        else:
            ready.append(n)

    def make(indices):
        return chapter_query([blocks[i] for i in indices])

    for indices, query in requests.batches(ready, 4, make):
        req, answers = requests.ask(query, [list(blocks[i].bounds) for i in indices])
        for pos, i in enumerate(indices, 1):
            entry = entries[i]
            entry["request"] = req["number"]
            if answers is None:
                entry.update(status="pending", reason=req["reason"])
                continue
            p = answers[f"c{pos}"]["noul"]
            entry.update(probability=p, status="agree" if p >= threshold else "uncertain")
            if p < threshold:
                _check_neighbors(blocks, i, entry, requests, threshold)


def _check_neighbors(blocks, index, entry, requests, threshold):
    """A competing target is a lead for chapter re-planning, never a cross-job edit."""
    current = blocks[index]
    options = [index]
    for n in (index - 1, index + 1):
        if not 0 <= n < len(blocks):
            continue
        other = blocks[n]
        if (other.right and other.target_spine != current.target_spine and
                (other.bounds[1] == current.bounds[0] or current.bounds[1] == other.bounds[0])):
            options.append(n)
    options.sort()
    if entry["probability"] <= 1 - threshold:
        entry["status"] = "hold"
    if len(options) == 1:
        return
    candidates = [blocks[i] for i in options]
    req, answers = requests.ask(neighbor_query(current, candidates), [list(b.bounds) for b in candidates])
    detail = {"request": req["number"]}
    entry["comparison"] = detail
    if not answers:
        detail["reason"] = req["reason"]
        return
    choice = answers["chapter"]
    key = choice["choice"]
    prob = choice["probabilities"][key]
    selected = None if key == "none" else options[int(key[1:]) - 1]
    detail["preferred_block"] = selected
    detail["probability"] = prob
    detail["options"] = [
        {"block": n, "target_spine": blocks[n].target_spine, "probability": choice["probabilities"][f"c{i}"]}
        for i, n in enumerate(options, 1)
    ]
    detail["none_probability"] = choice["probabilities"]["none"]
    if prob >= threshold:
        entry["status"] = "uncertain" if selected == index else "hold"
    elif selected is not None and selected != index and prob > 0.5 and entry["probability"] < 0.5:
        # Both checks point away from the current target. Pause for a human,
        # without ever moving, merging or reassigning whole sections.
        entry["status"] = "hold"


def _walk(block, rows, requests, lookahead, trace):
    """Advance local heads independently. Commit nothing until both ends rejoin."""
    i, j = rows[0].i, rows[0].j
    end_i, end_j = rows[-1].k, rows[-1].l
    if i == end_i or j == end_j:
        return None, None, "one_sided"
    if end_i - i == end_j - j == 1 and len(rows) == 1:
        return None, None, "isolated_mismatch"
    steps = []
    weakest = 1.0
    size, labels = lookahead, True
    while i < end_i and j < end_j:
        a, b = min(i + size, end_i), min(j + size, end_j)
        left, right = block.left[i:a], block.right[j:b]
        query = queue_query(left, right, labels=labels)
        if not requests.accepts(query) and size > 2 and size <= lookahead and labels:
            size = max(2, size // 2)
            continue
        req, answers = requests.ask(query, [[rows[0].start, rows[-1].stop]])
        turn = {"request": req["number"], "source": [i, a], "target": [j, b],
                "options": "labels" if labels else "text"}
        trace.append(turn)
        if answers is None:
            turn["stop"] = req["reason"]
            return None, None, req["reason"]
        turn["choices"] = {
            key: {"choice": answer["choice"], "probability": answer["probabilities"][answer["choice"]]}
            for key, answer in answers.items()
        }
        prefix = reciprocal_prefix(*queue_answers(query, answers), more_left=a < end_i, more_right=b < end_j)
        turn.update(advance=encode(prefix.steps), stop=prefix.reason)
        if not prefix.steps:
            # At most one second look per cursor position. Widen on an open
            # edge, or spell out the options when labels alone were ambiguous.
            if size == lookahead and labels:
                if size < 8 and (a < end_i or b < end_j):
                    size = min(size * 2, 8)
                    continue
                if prefix.reason in ("nonreciprocal", "uncertain_link") and requests.accepts(
                    queue_query(left, right, labels=False)
                ):
                    labels = False
                    continue
            return None, None, prefix.reason
        weakest = min(weakest, prefix.weakest)
        turn["weakest_choice"] = prefix.weakest
        i += sum(s for s, _ in prefix.steps)
        j += sum(t for _, t in prefix.steps)
        steps.extend(prefix.steps)
        size, labels = lookahead, True
        if a == end_i and b == end_j and prefix.reason != "closed":
            return None, None, prefix.reason
    if i != end_i or j != end_j or not steps:
        return None, None, "unconfirmed_tail"
    return tuple(steps), weakest, "closed"


def _regions(checks, threshold):
    """Join weak rows across request boundaries. Missing votes never count as anchors."""
    start = None
    for n, check in enumerate(checks):
        p = check.get("agreement_probability")
        if p is not None and p < threshold:
            if start is None:
                start = n
        elif start is not None:
            yield start, n
            start = None
    if start is not None:
        yield start, len(checks)


def _window(alignment, block, rows, checks, requests, lookahead, threshold, chapter_status, bounded):
    start, stop = rows[0].start, rows[-1].stop
    original = tuple((len(p.source), len(p.target)) for p in alignment.pairs[start:stop])
    low = min(c["agreement_probability"] for c in checks)
    window = {
        "id": f"window-{start:06d}", "pairs": [start, stop],
        "source": [rows[0].i, rows[-1].k], "target": [rows[0].j, rows[-1].l],
        "reasons": ["queue_mismatch" if low < 0.5 else "uncertain_rows"],
        "candidates": [encode(original)], "minimum_row_probability": low,
        "status": "flag" if low <= 1 - threshold else "review", "reason": "uncertain_rows",
        "trace": [],
    }
    if low >= 0.5:
        return window
    if not bounded:
        window["reason"] = "incomplete_context"
        return window
    path, confidence, reason = _walk(block, rows, requests, lookahead, window["trace"])
    if not path:
        window["reason"] = reason
        return window
    proposed = expand_path(alignment, block, rows, path)
    window["weakest_choice"] = confidence
    if proposed == original:
        window["reason"] = "conflicting_decisions"
    elif confidence >= threshold and chapter_status != "uncertain":
        window.update(status="suggest", suggested_path=encode(proposed))
        del window["reason"]
    else:
        window.update(reason="uncertain_choice" if confidence < threshold else "uncertain_chapter",
                      alternative_path=encode(proposed))
    return window


def _batch_ranges(block, requests, size):
    """Use exactly the full-pass batch boundaries, including the provider size limit."""
    start = 0
    for rows, _ in requests.batches(block.rows, size, lambda part: row_query(block, part)):
        yield start, start + len(rows)
        start += len(rows)


def _seed_batches(intervals, batches):
    """Keep each risk area and one sample midpoint per quiet interval."""
    selected = {}
    for start, stop, reasons in intervals:
        if reasons == ("spot_check",):
            selected[(start + stop - 1) // 2] = reasons
        else:
            for i in range(start, stop):
                selected[i] = reasons
    for a, b in batches:
        reasons = {reason for i in range(a, b) for reason in selected.get(i, ())}
        if reasons:
            yield a, b, sorted(reasons)


def _selection(block, entry, runs):
    entry["planned_pairs"] = sum(block.rows[b - 1].stop - block.rows[a].start for a, b in runs)
    gaps = zip([0, *(b for _, b in runs)], [*(a for a, _ in runs), len(block.rows)])
    entry["unselected"] = [
        [block.rows[a].start, block.rows[b - 1].stop] for a, b in gaps if a < b
    ]


def _plan_rows(alignment, block, entry, focus, batches):
    """Use the same local selection as review, projected onto the chosen grain."""
    first, last = block.bounds
    pairs = alignment.pairs[first:last]
    entry["source_only_pairs"] = sum(not p.target for p in pairs)
    entry["target_only_pairs"] = sum(not p.source for p in pairs)
    entry["mostly_gaps"] = (entry["source_only_pairs"] + entry["target_only_pairs"]) * 2 > len(pairs)
    entry["largest_group"] = max(r.stop - r.start for r in block.rows)
    if not focus:
        entry["planned_pairs"] = last - first
        return [(0, len(block.rows))]

    steps = tuple((r.k - r.i, r.l - r.j) for r in block.rows)
    margins = None
    if alignment.score_kind == "path_margin":
        margins = tuple(min(p.score for p in alignment.pairs[r.start:r.stop]) for r in block.rows)
    intervals = review_intervals(steps, margins)
    if batches is not None:
        intervals = _seed_batches(intervals, batches)
    runs = []
    entry["focus"] = []
    for start, stop, reasons in intervals:
        bounds = [block.rows[start].start, block.rows[stop - 1].stop]
        entry["focus"].append({"pairs": bounds, "reasons": list(reasons)})
        if batches is None and runs and start == runs[-1][1]:
            runs[-1] = (runs[-1][0], stop)
        else:
            runs.append((start, stop))
    _selection(block, entry, runs)
    return runs


def _follow_edges(checks, threshold, batches):
    """Expand once at each exposed edge. Do not leap over a failed request."""
    edges = set()
    for start, stop in _regions(checks, threshold):
        if any(c["agreement_probability"] < 0.5 for c in checks[start:stop]):
            for i in (start - 1, stop):
                if 0 <= i < len(checks) and checks[i].get("reason") == "not_selected":
                    edges.add(i)
    return [(a, b) for a, b in batches if a in edges or b - 1 in edges]


def _screen(alignment, block, entry, requests, batch_size, lookahead, threshold, runs, batches):
    checks = [{"pairs": [r.start, r.stop], "reason": "not_selected"} for r in block.rows]
    windows = []

    def make(rows):
        return row_query(block, rows)

    def check(index, rows, query, *, extra=False):
        bounds = [rows[0].start, rows[-1].stop]
        req, answers = requests.ask(query, [bounds])
        if extra:
            req["expanded"] = True
            entry.setdefault("expanded", []).append(bounds)
        if req.get("reason") == "oversized_window":
            entry.setdefault("oversized_ranges", []).append(bounds)
        for pos, row in enumerate(rows, 1):
            result = {"pairs": [row.start, row.stop], "request": req["number"]}
            if answers:
                result["agreement_probability"] = answers[f"r{pos}"]["noul"]
            else:
                result["reason"] = req["reason"]
            checks[index + pos - 1] = result

    if batches is None:
        for begin, end in runs:
            for rows, query in requests.batches(block.rows[begin:end], batch_size, make):
                check(begin, rows, query)
                begin += len(rows)
    else:
        for begin, end in runs:
            rows = block.rows[begin:end]
            check(begin, rows, make(rows))
        more = _follow_edges(checks, threshold, batches)
        for begin, end in more:
            rows = block.rows[begin:end]
            check(begin, rows, make(rows), extra=True)
        if more:
            _selection(block, entry, sorted(runs + more))
    entry["checks"] = checks
    for start, stop in _regions(checks, threshold):
        bounded = ((start == 0 or "agreement_probability" in checks[start - 1])
                   and (stop == len(checks) or "agreement_probability" in checks[stop]))
        windows.append(_window(alignment, block, block.rows[start:stop], checks[start:stop],
                               requests, lookahead, threshold, entry["status"], bounded))
    return windows


def _inventory(alignment, start, stop, level):
    blocks, skipped = [], []
    cursor = start
    for first, last in _chapter_ranges(alignment, isolate_crossings=True):
        first, last = max(first, start), min(last, stop)
        if first >= last:
            continue
        if cursor < first:
            skipped.extend(_skipped(alignment, cursor, first))
        blocks.append(build_queues(alignment, first, last, level))
        cursor = last
    if cursor < stop:
        skipped.extend(_skipped(alignment, cursor, stop))
    return blocks, skipped


def _skipped(alignment, start, stop):
    for i in range(start, stop):
        reason = "locked" if alignment.pairs[i].locked else "cross_chapter"
        yield {"pairs": [i, i + 1], "reason": reason}


def _coverage(alignment, start, stop, chapters, skipped, log):
    scanned = 0
    pending = []
    for entry in chapters:
        checked = 0
        if "checks" in entry:
            for row in entry["checks"]:
                a, b = row["pairs"]
                if "agreement_probability" in row:
                    checked += b - a
                else:
                    pending.append(a)
        else:
            pending.append(entry["pairs"][0])
        entry["screened_pairs"] = checked
        scanned += checked
    pending.extend(s["pairs"][0] for s in skipped if s["reason"] != "locked")
    locked = sum(s["reason"] == "locked" for s in skipped)
    priorities = [c for c in chapters if c["status"] == "hold" or c["mostly_gaps"] or c.get("oversized_ranges")]
    priorities.sort(key=lambda c: (c["status"] != "hold", not c["mostly_gaps"], c["block"]))
    missed = [r for r in log if "reason" in r]
    return {
        "selected_pairs": stop - start, "locked_pairs": locked, "screened_pairs": scanned,
        "unchecked_pairs": stop - start - scanned - locked,
        "first_unchecked_pair": min(pending, default=None),
        "unanswered_by_reason": dict(Counter(r["reason"] for r in missed)),
        "unanswered_followups": sum(r["stage"] in ("neighbors", "links") or "expanded" in r for r in missed),
        "expanded_batches": sum("expanded" in r for r in log),
        "expanded_pairs": sum(b - a for c in chapters for a, b in c.get("expanded", [])),
        "not_selected_pairs": sum(c["pairs"][1] - c["pairs"][0] - c["planned_pairs"] for c in chapters),
        "oversized_ranges": sum(len(c.get("oversized_ranges", [])) for c in chapters),
        "mostly_gap_blocks": sum(c["mostly_gaps"] for c in chapters),
        "check_first": [
            {"block": c["block"], "pairs": c["pairs"], "reason": "chapter_hold" if c["status"] == "hold"
             else "mostly_gaps" if c["mostly_gaps"] else "oversized_window"} for c in priorities[:5]
        ],
        "cross_chapter_pairs": sum(s["reason"] == "cross_chapter" for s in skipped),
        "retained_source": len(alignment.retained_source_segments),
        "retained_target": len(alignment.retained_target_segments),
    }


def proofread(
    alignment: AlignmentResult, *, session: DecisionSession | None = None,
    scope: str = "full", level: str = "paragraph", focus: bool = False,
    batch_size: int = 8, lookahead: int = 4, follow_drift: bool = False,
    books: tuple[Path, Path] | list[Path] | None = None,
    threshold: float = 0.85, pair_range: tuple[int, int] | list[int] | None = None,
) -> dict:
    """Read the draft only. Each screened pair belongs to one and only one check."""
    if scope not in ("full", "chapters", "rows") or level not in ("paragraph", "unit"):
        raise ValueError("Expected scope full, chapters or rows and level paragraph or unit")
    if not 0.5 < threshold <= 1:
        raise ValueError("Use a confidence threshold in (0.5, 1]")
    if type(batch_size) is not int or not 1 <= batch_size <= 24:
        raise ValueError("Use a batch size of 1 to 24 rows")
    if type(lookahead) is not int or not 2 <= lookahead <= 8:
        raise ValueError("Use a lookahead of 2 to 8 units on each side")
    count = len(alignment.pairs)
    if not count:
        raise ValueError("No aligned pairs to proofread")
    if pair_range is not None and (
        not isinstance(pair_range, (tuple, list)) or len(pair_range) != 2
        or any(type(n) is not int for n in pair_range)
        or not 0 <= pair_range[0] < pair_range[1] <= count
    ):
        raise ValueError("Use a zero-based pair range with an exclusive end inside the alignment")
    start, stop = pair_range or (0, count)
    blocks, skipped = _inventory(alignment, start, stop, level)
    inventory = None
    if books is not None:
        _, inventory = inspect_saved_books(alignment, books)
    chapters = [
        {"block": n, "pairs": list(b.bounds), "source_spine": b.source_spine, "target_spine": b.target_spine,
         "source_units": len(b.left), "target_units": len(b.right), "rows": len(b.rows)}
        for n, b in enumerate(blocks)
    ]
    requests = _Requests(session)
    focus = focus or follow_drift
    plans = []
    for block, entry in zip(blocks, chapters, strict=True):
        batches = list(_batch_ranges(block, requests, batch_size)) if follow_drift else None
        plans.append((_plan_rows(alignment, block, entry, focus, batches), batches))
    _chapter_pass(blocks, chapters, requests, scope, threshold)
    windows = []
    if scope != "chapters":
        for block, entry, (selected, batches) in zip(blocks, chapters, plans, strict=True):
            if entry["status"] in ("one_sided", "hold"):
                continue
            if entry["status"] == "pending" and session is not None:
                continue
            windows.extend(_screen(alignment, block, entry, requests, batch_size, lookahead, threshold,
                                   selected, batches))
    for rank, window in enumerate(sorted(windows, key=lambda w: w["minimum_row_probability"]), 1):
        window["rank"] = rank
    coverage = _coverage(alignment, start, stop, chapters, skipped, requests.log)
    if inventory:
        coverage["missing_body_paragraphs"] = {
            side: inventory[side]["incomplete_body_count"] for side in ("source", "target")
        }
    return {
        "version": 1, "mode": "proofread", "pair_count": count, "score_kind": alignment.score_kind,
        "scope": scope, "level": level, "focus": focus, "selection": [start, stop], "batch_size": batch_size,
        "lookahead": lookahead, "threshold": threshold, "locked_pairs": sum(p.locked for p in alignment.pairs),
        "coverage": coverage, "inventory": inventory, "follow_drift": follow_drift,
        "chapters": chapters, "skipped": skipped, "requests": requests.log,
        "chapter_counts": dict(Counter(c["status"] for c in chapters)),
        "planned_requests": len(requests.log),
        "planned_questions": sum(r["questions"] for r in requests.log),
        "planned_request_bytes": (sum(r["bytes"] for r in requests.log)
                                  if all(r["bytes"] is not None for r in requests.log) else None),
        "usage": session.summary() if session else {"mode": "off", "requests": 0, "estimated_usd": 0.0},
        "counts": dict(Counter(w["status"] for w in windows)), "windows": windows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alignment", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="Text-free proofread report")
    parser.add_argument("--html", type=Path, help="Local review editor containing suspected passages")
    parser.add_argument("--books", type=Path, nargs=2, metavar=("ORIGINAL", "TRANSLATION"),
                        help="Also check the entire native draft locally against both EPUBs before screening")
    parser.add_argument("--scope", choices=("full", "chapters", "rows"), default="full",
                        help="Check sections then rows, just sections, or rows of already verified sections")
    parser.add_argument("--level", choices=("paragraph", "unit"), default="paragraph",
                        help="Combine sentence pairs at paragraph boundaries or use the original segments")
    parser.add_argument("--focus", action="store_true",
                        help="Only screen local risk areas and sparse samples. Skipped pairs remain unchecked.")
    parser.add_argument("--follow-drift", action="store_true",
                        help="Sample full-pass batches, then check at most one adjacent batch per exposed mismatch edge")
    parser.add_argument("--pair-range", type=int, nargs=2, metavar=("START", "STOP"),
                        help="Restrict both sides to these original pairs, zero-based and stop exclusive")
    parser.add_argument("--batch-size", type=int, default=8, help="Row questions per request, 1–24")
    parser.add_argument("--lookahead", type=int, default=4, help="Initial items per queue head, 2–8")
    parser.add_argument("--threshold", type=float, default=0.85)
    add_decision_options(parser)
    args = parser.parse_args()
    try:
        _, report = write_review_artifacts(
            args.alignment, args.output, args.html, evaluator=proofread, session=decision_session(parser, args),
            scope=args.scope, level=args.level, focus=args.focus, pair_range=args.pair_range, books=args.books,
            batch_size=args.batch_size, lookahead=args.lookahead, threshold=args.threshold, follow_drift=args.follow_drift,
        )
    except (ValueError, InvalidOperation, OSError) as error:
        parser.error(str(error))
    print(json.dumps({key: report[key] for key in (
        "chapter_counts", "coverage", "counts", "planned_requests", "planned_questions", "usage",
    )}))


if __name__ == "__main__":
    main()
