"""Offline sentence-level cross-check on the seven bundled Text+Berg German/French files."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import runpy

from bookalign.align.length import CPU_ALIGNERS, LengthAligner
from bookalign.align.path import spans
from bookalign.benchmark import _longest_run, correspondences


VENDOR = Path(__file__).resolve().parents[1] / "bookalign/vendor/bertalign"
DATA = VENDOR / "text+berg"


def read_sample(name):
    def lines(folder):
        return (DATA / folder / name).read_text(encoding="utf-8-sig").splitlines()

    left, right = lines("de"), lines("fr")
    gold = []
    for line in lines("gold"):
        if line.strip():
            source, target = line.split(":")
            gold.append((json.loads(source), json.loads(target)))
    return left, right, gold


def relations(gold, n, m):
    """Keep arbitrary index sets, including omissions, crossings and repeated indices."""
    source, target = defaultdict(set), defaultdict(set)
    for lhs, rhs in gold:
        for ids, size in ((lhs, n), (rhs, m)):
            if any(type(i) is not int or not 0 <= i < size for i in ids):
                raise ValueError("Text+Berg reference index out of bounds")
        for i in lhs:
            source[i].update(rhs)
        for j in rhs:
            target[j].update(lhs)
    return source, target


def evaluate(engine: str, *, vendor_f1: bool = False):
    rows, labels, guesses = [], [], []
    for path in sorted((DATA / "gold").glob("[0-9][0-9][0-9]")):
        left, right, gold = read_sample(path.name)
        expected = relations(gold, len(left), len(right))
        steps = LengthAligner.from_name(engine).analyze(left, right).steps
        observed = correspondences(steps)
        row = {"id": path.name}
        for side, mapping, ranges in zip(("source", "target"), expected, observed):
            wrong = [i for i, r in enumerate(ranges) if i in mapping and mapping[i] != set(r)]
            row[side + "_labelled"] = len(mapping)
            row[side + "_unlabelled"] = len(ranges) - len(mapping)
            row[side + "_errors"] = len(wrong)
            row[side + "_longest"] = _longest_run(wrong)
        rows.append(row)
        labels.append(gold)
        guesses.append([(list(range(i, k)), list(range(j, l))) for i, k, j, l in spans(steps)])
    summary = {"documents": len(rows)}
    for side in ("source", "target"):
        for key in ("labelled", "unlabelled", "errors", "longest"):
            name = f"{side}_{key}"
            summary[name] = (max if key == "longest" else sum)(row[name] for row in rows)
    if vendor_f1:
        scorer = runpy.run_path(str(VENDOR / "bertalign/eval.py"))["score_multiple"]
        summary["vendor_metrics"] = scorer(labels, guesses)
    return {"summary": summary, "documents": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--vendor-f1", action="store_true", help="Also use the vendor scorer (requires NumPy)")
    args = parser.parse_args()
    reports = {}
    for name in CPU_ALIGNERS:
        try:
            reports[name] = evaluate(name, vendor_f1=args.vendor_f1)
        except ModuleNotFoundError as exc:
            if exc.name != "numpy":
                raise
            parser.error("For vendor F1 use uv run --with numpy python -m benchmarks.textberg --vendor-f1")
        print(name, json.dumps(reports[name]["summary"]))
    if args.output:
        if args.output.resolve().is_relative_to(VENDOR.resolve()):
            parser.error("Do not write reports into the vendored data")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(reports, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
