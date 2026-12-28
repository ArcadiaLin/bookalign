"""Replay real decisions on original examples. No key, network or optional model is used."""

from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re

from benchmarks.decision_eval import fixtures, SUITE
from benchmarks.demo import harbor_cases, write_book
from bookalign.align.base import BaseAligner
from bookalign.align.length import LengthAligner
from bookalign.align.path import decode, spans
from bookalign.align.queues import build_queues
from bookalign.alignment_json import save_alignment_result
from bookalign.benchmark import load_suite, measure, summarize
from bookalign.corrections import apply_corrections
from bookalign.decision_session import DecisionSession
from bookalign.epub.audit import audit_epub
from bookalign.gemini import GeminiBackend
from bookalign.pipeline import run_bilingual_epub_pipeline
from bookalign.proofread import proofread
from bookalign.review import _chapter_ranges, write_review_artifacts

STORY = Path(__file__).with_name("proofread_cases.json")
RECORDS = Path(__file__).with_name("proofread_replay")


class RecordedLaBSE(BaseAligner):
    """Reproduce the recorded sentence indices only when both sentence lists match."""

    score_kind = "placeholder"
    name = "bertalign-labse-replay"

    def align(self, src_texts, tgt_texts):
        paths = json.loads((RECORDS / "labse.json").read_text(encoding="utf-8"))
        key = sha256(json.dumps([src_texts, tgt_texts], ensure_ascii=False).encode()).hexdigest()
        if key not in paths:
            raise ValueError("The extraction changed. Unable to replay the recorded LaBSE path.")
        steps = decode(paths[key], len(src_texts), len(tgt_texts))
        return [(list(range(i, k)), list(range(j, l)), 1.0) for i, k, j, l in spans(steps)]


def restore_cache(folder: Path):
    folder.mkdir(parents=True)
    for line in (RECORDS / "answers.jsonl").read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if not re.fullmatch("[0-9a-f]{64}", item["key"]) or item["model"] != GeminiBackend.model:
            raise ValueError("Invalid recorded response")
        with (folder / f"{item['key']}.json").open("x", encoding="utf-8") as stream:
            stream.write(line)


def replay(folder, cache, *, scope="full", books=None, follow_drift=False):
    session = DecisionSession(GeminiBackend(), cache)
    book, report = write_review_artifacts(
        folder / "alignment.json", folder / "report.json", folder / "review.html",
        evaluator=proofread, session=session, scope=scope, books=books, follow_drift=follow_drift,
    )
    if session.calls or session.hits != report["planned_requests"] or report["coverage"]["unanswered_by_reason"]:
        raise ValueError(f"Incomplete offline replay for {folder.name}")
    return book, report


def totals(report):
    return {"requests": report["planned_requests"], "questions": report["planned_questions"],
            "recorded_tokens": report["usage"]["replayed_input_tokens"],
            "screened_pairs": report["coverage"]["screened_pairs"],
            "unchecked_pairs": report["coverage"]["unchecked_pairs"],
            "expanded_batches": report["coverage"]["expanded_batches"],
            "sent": report["usage"]["requests"], "windows": report["counts"]}


def paragraph_scores(book, cases):
    # Ignore approval locks for measurement, preserving chapter / job boundaries.
    view = replace(book, pairs=[replace(p, locked=False) for p in book.pairs])
    rows = []
    for case, (start, stop) in zip(cases, _chapter_ranges(view), strict=True):
        block = build_queues(view, start, stop, "paragraph")
        for units, expected in ((block.left, case.source), (block.right, case.target)):
            if ["".join(u.text.split()) for u in units] != ["".join(t.split()) for t in expected]:
                raise ValueError("The fixture no longer contains exactly the labelled paragraphs")
        path = tuple((r.k - r.i, r.l - r.j) for r in block.rows)
        rows.append(measure(case, path))
    return rows


def assess(folder, cache, cases, *, books=None, follow_drift=False):
    """Only in these labelled examples, simulate choosing every closed candidate."""
    book, report = replay(folder, cache, books=books, follow_drift=follow_drift)
    patch = {k: report[k] for k in ("version", "alignment_sha256", "selection")}
    patch.update(kind="proofread", edits=[])
    for w in report["windows"]:
        path = w.get("suggested_path") or w.get("alternative_path")
        if path:
            patch["edits"].append({"id": w["id"], "pairs": w["pairs"],
                                   "original": w["candidates"][0], "path": path})
    selected = apply_corrections(book, patch, alignment_sha256=report["alignment_sha256"]) if patch["edits"] else book
    for side in ("source", "target"):
        if ([s for p in selected.pairs for s in getattr(p, side)]
                != [s for p in book.pairs for s in getattr(p, side)]):
            raise ValueError("A correction changed the text or its order")
    before, after = (paragraph_scores(b, cases) for b in (book, selected))
    score = {**totals(report), "before": summarize(before), "after": summarize(after), "cases": []}
    for old, new, (a, b) in zip(before, after, _chapter_ranges(book), strict=True):
        flags = [w for w in report["windows"] if a <= w["pairs"][0] < b]
        score["cases"].append({
            "id": old["id"], "draft": old["path"], "with_candidates": new["path"],
            "original_wrong": bool(old["source_errors"] or old["target_errors"]),
            "candidates_exact": not (new["source_errors"] or new["target_errors"]),
            "review_windows": len(flags), "suggestions": sum("suggested_path" in f for f in flags),
            "alternatives": sum("alternative_path" in f for f in flags),
        })
    if all(c["candidates_exact"] for c in score["cases"]):
        (folder / "example-edits.json").write_text(json.dumps(patch, indent=2), encoding="utf-8")
        save_alignment_result(selected, folder / "reviewed.json", overwrite=False)
    return score


def swapped(folder, book, cache):
    """Swap neighboring target chapters in pairs, then check chapter selection only."""
    ranges = list(_chapter_ranges(book))
    pairs = []
    for i, (start, stop) in enumerate(ranges):
        a, b = ranges[i ^ 1]
        source = [s for p in book.pairs[start:stop] for s in p.source]
        target = [s for p in book.pairs[a:b] for s in p.target]
        pairs.append(replace(book.pairs[start], source=source, target=target))
    save_alignment_result(replace(book, pairs=pairs), folder / "alignment.json", overwrite=False)
    _, report = replay(folder, cache, scope="chapters")
    found = sum(c.get("comparison", {}).get("preferred_block") == (i ^ 1)
                for i, c in enumerate(report["chapters"]))
    return {**totals(report), "chapters": len(pairs), "right_neighbor": found, "status": report["chapter_counts"]}


def run(output: Path):
    if output.exists() and any(output.iterdir()):
        raise ValueError("Choose a new or empty replay directory")
    cache = output / "cache"
    restore_cache(cache)
    summary = {}
    for name, suite in (("short", SUITE), ("clock", STORY)):
        original, _ = fixtures(suite)
        save_alignment_result(original, output / name / "alignment.json", overwrite=False)
        summary[name] = assess(output / name, cache, load_suite(suite))
        if name == "clock":
            summary["clock-swapped"] = swapped(output / "clock-swapped", original, cache)

    harbor = output / "harbor"
    harbor.mkdir()
    cases = harbor_cases()
    write_book(harbor / "source.epub", "ja", [c.source for c in cases])
    write_book(harbor / "target.epub", "zh", [c.target for c in cases])
    book = run_bilingual_epub_pipeline(
        source_epub_path=harbor / "source.epub", target_epub_path=harbor / "target.epub",
        output_path=harbor / "draft.epub", aligner=LengthAligner(rules=True),
        alignment_json_output_path=harbor / "alignment.json",
    )
    summary["harbor"] = assess(harbor, cache, cases, books=(harbor / "source.epub", harbor / "target.epub"))
    summary["harbor-swapped"] = swapped(output / "harbor-swapped", book, cache)

    story = load_suite(STORY)
    source, target = output / "source.epub", output / "target.epub"
    write_book(source, "en", [c.source for c in story])
    write_book(target, "zh", [c.target for c in story])
    settings = dict(source_epub_path=source, target_epub_path=target, source_lang="en", target_lang="zh")
    for name, aligner in (("length", LengthAligner.from_name("length-anchors")), ("labse", RecordedLaBSE())):
        folder = output / name
        folder.mkdir()
        draft = run_bilingual_epub_pipeline(**settings, aligner=aligner, output_path=folder / "draft.epub",
                                            alignment_json_output_path=folder / "alignment.json")
        summary[name] = assess(folder, cache, story, books=(source, target))
        sampled = output / f"{name}-drift"
        save_alignment_result(draft, sampled / "alignment.json", overwrite=False)
        summary[sampled.name] = assess(sampled, cache, story, books=(source, target), follow_drift=True)
        reviewed = folder / "reviewed.json"
        if reviewed.exists():
            for mode in ("simple", "source_layout"):
                path = folder / f"{mode}.epub"
                run_bilingual_epub_pipeline(**settings, output_path=path, builder_mode=mode,
                                            alignment_json_input_path=reviewed, report_path=path.with_suffix(".json"))
                if audit_epub(path)["issues"]:
                    raise ValueError(f"EPUB verification failed for {name}/{mode}")
    (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("out/proofread-demo"))
    args = parser.parse_args()
    try:
        result = run(args.output)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for name, section in result.items():
        print(f"{name}: {section['requests']} cached responses, {section['recorded_tokens']} recorded tokens")
    print(f"Open {args.output / 'labse' / 'review.html'} or {args.output / 'length' / 'review.html'}. No network requests.")
