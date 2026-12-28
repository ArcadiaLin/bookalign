"""Build a fixed review set and score a text-free review. This command never calls a provider."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from bookalign.align.path import decode, spans
from bookalign.alignment_json import load_alignment_snapshot, save_alignment_result
from bookalign.benchmark import differences, load_suite
from bookalign.models.types import AlignedPair, AlignmentResult, Segment

SUITE = Path(__file__).with_name("decision_cases.json")


def fixtures(suite: Path = SUITE):
    drafts = json.loads(suite.read_text(encoding="utf-8"))["cases"]
    pairs = []
    windows = {}
    for chapter, (case, sample) in enumerate(zip(load_suite(suite), drafts, strict=True)):
        draft = decode(sample["draft"], len(case.source), len(case.target))
        start = len(pairs)
        left = [Segment(s, "", chapter, i, None) for i, s in enumerate(case.source)]
        right = [Segment(t, "", chapter, i, None) for i, t in enumerate(case.target)]
        for i, k, j, l in spans(draft):
            pairs.append(AlignedPair(left[i:k], right[j:l], 1.0, job_id=str(chapter)))
        windows[start, len(pairs)] = case, draft
    return AlignmentResult(pairs, "mul", "zh", "paragraph", score_kind="placeholder"), windows


def score(windows, report: dict) -> dict:
    """Keep possible alternatives distinct from recommendations above threshold."""
    seen, counts, rows = set(), Counter(), []
    squared_error = 0.0
    for item in report["windows"]:
        key = tuple(item["pairs"])
        if key in seen or key not in windows:
            raise ValueError("Unexpected window. Use default window settings on the fixture.")
        seen.add(key)
        case, draft = windows[key]
        source, target = differences(draft, case.gold)
        wrong = bool(source or target)
        label = "wrong" if wrong else "correct"
        counts[label] += 1
        counts[f"{item['status']}_{label}"] += 1
        counts["source_errors"] += len(source)
        counts["target_errors"] += len(target)
        if "agreement_probability" in item:
            probability = item["agreement_probability"]
            if type(probability) not in (int, float) or not 0 <= probability <= 1:
                raise ValueError("Invalid agreement probability")
            squared_error += (probability - int(not wrong)) ** 2
            counts["screened"] += 1
            if probability < 0.5:
                counts[f"below_half_{label}"] += 1
        row = {"case": case.name, "wrong": wrong, "status": item["status"]}
        for name in ("agreement_probability", "valid_probability", "weakest_choice"):
            if name in item:
                row[name] = item[name]
        kind = "suggested" if item["status"] == "suggest" else "alternative"
        candidate = item.get(f"{kind}_path")
        if candidate:
            path = decode(candidate, len(case.source), len(case.target))
            left, right = differences(path, case.gold)
            exact = not left and not right
            counts[kind] += 1
            counts[f"{kind}_exact"] += int(exact)
            for side, old, new in (("source", source, left), ("target", target, right)):
                counts[f"{kind}_{side}_fixes"] += len(set(old) - set(new))
                counts[f"{kind}_{side}_regressions"] += len(set(new) - set(old))
            row.update(candidate=kind, exact=exact)
        rows.append(row)
    if seen != set(windows):
        raise ValueError("Incomplete report for the decision fixture")
    return {
        "mode": report["mode"], "usage": report["usage"], "counts": dict(counts),
        "agreement_brier": squared_error / counts["screened"] if counts["screened"] else None,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alignment", type=Path, help="Write a new fixture or verify an existing one")
    parser.add_argument("--report", type=Path, help="Score a report created by bookalign.review")
    args = parser.parse_args()
    expected, windows = fixtures()
    if args.report is None:
        save_alignment_result(expected, args.alignment, overwrite=False)
        print(f"Wrote {len(windows)} original bilingual examples. No network requests.")
        return
    alignment, fingerprint = load_alignment_snapshot(args.alignment)
    report = json.loads(args.report.read_text(encoding="utf-8"))
    if alignment != expected or report.get("alignment_sha256") != fingerprint:
        parser.error("The report and fixture must belong to the same original examples")
    print(json.dumps(score(windows, report), indent=2))


if __name__ == "__main__":
    main()
