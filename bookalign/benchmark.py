"""Reproducible paragraph-level evaluation. No model is needed to score saved paths."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from time import perf_counter

from bookalign.align.aligner import build_aligned_pairs
from bookalign.align.bertalign_adapter import BertalignAdapter
from bookalign.align.path import Steps, decode, encode, spans
from bookalign.align.length import LengthAligner
from bookalign.align.windows import Window, review_windows
from bookalign.align.links import link_options, path_from_links
from bookalign.api import get_chapter_records, load_extraction_json
from bookalign.models.types import Segment


@dataclass(frozen=True)
class Case:
    name: str
    language: str
    target_language: str
    category: str
    source: list[str]
    target: list[str]
    gold: tuple[Steps, ...]


def _texts(data, root, language, cache):
    if isinstance(data, list):
        texts = data
    else:
        path = (root / data["extraction"]).resolve()
        if path not in cache:
            cache[path] = load_extraction_json(path)
        book = cache[path]
        if book.language != language:
            raise ValueError(f"Expected language {language}, got {book.language}")
        records = get_chapter_records(
            book, data["chapter_id"], granularity="paragraph", include_retained=False
        )
        texts = [
            r.segment.text for r in records
            if data.get("start_para", 0) <= r.segment.paragraph_idx <= data.get("end_para", float("inf"))
        ]
    if not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise ValueError("Each benchmark side must contain non-empty paragraphs")
    return texts


def load_suite(path: Path) -> list[Case]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("version") != 1 or not payload.get("cases"):
        raise ValueError("Expected a non-empty version 1 benchmark suite")
    cases = []
    cache = {}
    seen = set()
    for sample in payload["cases"]:
        name = sample["id"]
        if not name or name in seen or not sample.get("gold"):
            raise ValueError(f"Case {name!r} must have a unique id and at least one gold path")
        seen.add(name)
        lang = sample["language"]
        target_lang = sample.get("target_language", "zh")
        src = _texts(sample["source"], path.parent, lang, cache)
        tgt = _texts(sample["target"], path.parent, target_lang, cache)
        gold = tuple(decode(path, len(src), len(tgt)) for path in sample["gold"])
        cases.append(Case(name, lang, target_lang, sample["category"], src, tgt, gold))
    return cases


def correspondences(steps: Steps):
    """Compare the set of counterparts for every paragraph, including empty sets."""
    source, target = [], []
    for i, k, j, l in spans(steps):
        source.extend([range(j, l)] * (k - i))
        target.extend([range(i, k)] * (l - j))
    return source, target


def differences(prediction: Steps, acceptable: tuple[Steps, ...]) -> tuple[list[int], list[int]]:
    observed = correspondences(prediction)

    def errors(reference):
        expected = correspondences(reference)
        return tuple(
            [k for k, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
            for left, right in zip(observed, expected)
        )

    # Never combine incompatible partial answers from different gold paths.
    return min(map(errors, acceptable), key=lambda x: (len(x[0]) + len(x[1]), len(x[0])))


def _longest_run(indices: list[int]) -> int:
    best = current = 0
    previous = -2
    for index in indices:
        current = current + 1 if index == previous + 1 else 1
        best = max(best, current)
        previous = index
    return best


def measure(case: Case, prediction: Steps) -> dict:
    src, tgt = differences(prediction, case.gold)
    return {
        "id": case.name, "language": case.language, "target_language": case.target_language,
        "category": case.category, "path": encode(prediction),
        "source_count": len(case.source), "target_count": len(case.target),
        "source_errors": src, "target_errors": tgt,
        "longest_source_drift": _longest_run(src),
        "longest_target_drift": _longest_run(tgt),
    }


def reference_links(window: Window, reference) -> Steps | None:
    """Reconstruct one whole reference window from legal link choices, if possible."""
    i, k = window.source_start, window.source_stop
    j, l = window.target_start, window.target_stop
    links = [(r.start - j, r.stop - j) if r else None for r in reference[0][i:k]]
    if not any(links) or len(window.candidates) < 2:
        return None
    choices = link_options(window.candidates[0])
    if not all(link in options.values() for link, options in zip(links, choices, strict=True)):
        return None
    try:
        path = path_from_links(links, l - j)
    except ValueError:
        return None
    _, right = correspondences(path)
    if [range(r.start + i, r.stop + i) for r in right] != reference[1][j:l]:
        return None
    return path


def _review_coverage(row: dict, windows: list[Window], case: Case) -> None:
    """A candidate counts only if it fits both sides of a complete reference window."""
    references = [correspondences(path) for path in case.gold]
    reports = []
    for window in windows:
        i, k = window.source_start, window.source_stop
        j, l = window.target_start, window.target_stop
        acceptable = []
        for index, path in enumerate(window.candidates):
            src, tgt = correspondences(path)
            left = [range(r.start + j, r.stop + j) for r in src]
            right = [range(r.start + i, r.stop + i) for r in tgt]
            if any(left == s[i:k] and right == t[j:l] for s, t in references):
                acceptable.append(index)
        reports.append({
            **window.summary(), "acceptable": acceptable,
            "links_available": any(reference_links(window, ref) is not None for ref in references),
            "source_errors": sum(i <= x < k for x in row["source_errors"]),
            "target_errors": sum(j <= x < l for x in row["target_errors"]),
        })
    row["windows"] = reports


def summarize(rows: list[dict]) -> dict:
    result = {"cases": len(rows)}
    windows = [w for row in rows for w in row.get("windows", [])]
    if "windows" in rows[0]:
        result["windows"] = len(windows)
        result["spot_checks"] = sum("spot_check" in w["reasons"] for w in windows)
        result["windows_without_correct_option"] = sum(not w["acceptable"] for w in windows)
    for side in ("source", "target"):
        total = sum(r[f"{side}_count"] for r in rows)
        errors = sum(len(r[f"{side}_errors"]) for r in rows)
        result[f"{side}_count"] = total
        result[f"{side}_errors"] = errors
        result[f"{side}_errors_per_1000"] = round(1000 * errors / total, 2)
        result[f"longest_{side}_drift"] = max(r[f"longest_{side}_drift"] for r in rows)
        if "windows" in rows[0]:
            result[f"{side}_errors_in_windows"] = sum(w[f"{side}_errors"] for w in windows)
            result[f"{side}_errors_with_valid_option"] = sum(
                w[f"{side}_errors"] for w in windows if w["acceptable"]
            )
            result[f"{side}_errors_with_valid_links"] = sum(
                w[f"{side}_errors"] for w in windows if w["links_available"]
            )
    return result


def _index_baseline(n: int, m: int) -> Steps:
    return ((1, 1),) * min(n, m) + ((1, 0),) * max(n - m, 0) + ((0, 1),) * max(m - n, 0)


def _bertalign(case: Case, model_path: Path, device: str) -> Steps:
    """Run the optional adapter on exactly the same paragraph rows as the CPU engines."""
    if not model_path or not model_path.is_dir():
        raise ValueError("Bertalign benchmark requires --model-path pointing to local weights")
    engine = BertalignAdapter(
        model_name=str(model_path.resolve()), device=device,
        src_lang=case.language, tgt_lang=case.target_language,
    )
    beads = engine.align(case.source, case.target)
    source = [Segment(t, "", 0, i, None) for i, t in enumerate(case.source)]
    target = [Segment(t, "", 0, i, None) for i, t in enumerate(case.target)]
    return tuple((len(p.source), len(p.target)) for p in build_aligned_pairs(source, target, beads))


def evaluate(
    cases: list[Case], engine: str, predictions: dict | None = None,
    *, stride: int = 32, candidates: int = 5, diverse: bool = True,
    model_path: Path | None = None, device: str = "cpu",
) -> dict:
    if not cases:
        raise ValueError("Cannot score an empty suite")
    rows = []
    by_language = defaultdict(list)
    started = perf_counter()
    for case in cases:
        n, m = len(case.source), len(case.target)
        analysis = None
        if predictions is not None:
            prediction = decode(predictions[case.name], n, m)
        elif engine == "index":
            prediction = _index_baseline(n, m)
        elif engine == "bertalign":
            prediction = _bertalign(case, model_path, device)
        elif engine in ("length", "length-rules"):
            rules = engine == "length-rules"
            analysis = LengthAligner(rules=rules).analyze(case.source, case.target)
            prediction = analysis.steps
        else:
            raise ValueError(f"Unknown engine {engine}")
        row = measure(case, prediction)
        if analysis is not None or (engine == "bertalign" and predictions is None):
            windows = review_windows(
                case.source, case.target, prediction, analysis.margins if analysis else None,
                rules=engine != "length",
                stride=stride, candidates=candidates, diverse=diverse,
            )
            _review_coverage(row, windows, case)
        rows.append(row)
        by_language[f"{case.language}-{case.target_language}"].append(row)
    return {
        "engine": engine, "summary": summarize(rows),
        "review": {"stride": stride, "candidates": candidates, "diverse": diverse},
        "by_language": {key: summarize(group) for key, group in by_language.items()},
        "cases": rows, "elapsed_seconds": round(perf_counter() - started, 5),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--engine", choices=("index", "length", "length-rules", "bertalign"), default="index")
    parser.add_argument("--model-path", type=Path, help="Local model directory for Bertalign")
    parser.add_argument("--device", default="cpu", help="Device for the optional Bertalign benchmark")
    parser.add_argument("--stride", type=int, default=32, help="Set 0 to disable spot checks")
    parser.add_argument("--candidates", type=int, default=5)
    parser.add_argument("--cost-only", action="store_true", help="Rank candidates solely by length model cost")
    parser.add_argument("--predictions", type=Path, help="JSON object mapping case IDs to paths")
    parser.add_argument("--output", type=Path, help="Save the detailed report, without the book text")
    args = parser.parse_args()
    if args.engine == "bertalign" and not args.predictions and not (args.model_path and args.model_path.is_dir()):
        parser.error("Bertalign benchmark requires --model-path pointing to local weights")
    predictions = None
    if args.predictions:
        predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
    report = evaluate(
        load_suite(args.suite), "saved" if args.predictions else args.engine, predictions,
        stride=args.stride, candidates=args.candidates, diverse=not args.cost_only,
        model_path=args.model_path, device=args.device,
    )
    if args.output:
        if args.output.resolve() in {f.resolve() for f in (args.suite, args.predictions) if f}:
            parser.error("Report must not overwrite a benchmark input")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
