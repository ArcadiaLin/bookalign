"""Create an editable chapter plan without embeddings, external services or model calls."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from bookalign.api import extract_book, save_extraction_json
from bookalign.models.types import BookExtraction
from bookalign.chapters import ExtractedChapter, _looks_like_paratext, chapter_number, match_extracted_chapters
from bookalign.slices import inspect_slice_plan, inventory_id


def _chapters(extraction: BookExtraction, granularity: str):
    records = extraction.paragraph_segments if granularity == "paragraph" else extraction.sentence_segments
    groups = defaultdict(list)
    for record in records:
        groups[record.segment.chapter_idx].append(record.segment)
    result = []
    for chapter in extraction.chapters:
        segments = groups[chapter.spine_idx]
        body = [s for s in segments if s.alignment_role == "align"]
        if body:
            title = chapter.document_title if chapter.document_title is not None else chapter.title
            result.append(ExtractedChapter(
                chapter.spine_idx, SimpleNamespace(title=title), segments, body,
                [s for s in segments if s.alignment_role != "align"],
            ))
    return result


def _seam(single, first, second):
    """A cut must be open on both queues and flanked by independent lexical matches."""
    from bookalign.align.anchors import lexical_anchors
    from bookalign.align.length import LengthAligner
    from bookalign.align.path import spans

    n, a, b = map(len, (single, first, second))
    if min(a, b) < 2 or abs(n - a - b) >= min(abs(n - a), abs(n - b)):
        return None
    left = [s.text for s in single]
    right = [s.text for s in first + second]
    try:
        analysis = LengthAligner(rules=True).analyze(left, right)
    except ValueError:
        # A chapter exceeding the local search budget must stay pending.
        return None
    rows = {j: i for i, k, j, l in spans(analysis.steps) if k - i == l - j == 1}
    cut = rows.get(a)
    if not cut or rows.get(a - 1) != cut - 1:
        return None
    witnesses = {j for i, (j, _) in lexical_anchors(left, right).items() if rows.get(j) == i}
    if not (any(a - 8 <= j < a for j in witnesses) and any(a <= j < a + 8 for j in witnesses)):
        return None
    return cut


def _continuation(match, following, by_spine):
    """Recognize an unnumbered middle file only between two corresponding chapter starts."""
    current = (match.source_chapter, match.target_chapter)
    after = (following.source_chapter, following.target_chapter)
    if match.heading_number is None or following.heading_number != match.heading_number + 1:
        return None
    gaps = [y.spine_idx - x.spine_idx for x, y in zip(current, after)]
    if sorted(gaps) != [1, 2]:
        return None
    split = gaps.index(2)
    middle = by_spine[split].get(current[split].spine_idx + 1)
    if (not middle or chapter_number(middle) is not None or _looks_like_paratext(middle)
            or middle.segments[0].paratext_kind == "chapter_heading"):
        return None
    single = current[1-split].alignment_segments
    cut = _seam(single, current[split].alignment_segments, middle.alignment_segments)
    if cut is not None:
        return split, middle.spine_idx, single[cut].paragraph_idx, cut
    return None


def propose_plan(
    source: BookExtraction, target: BookExtraction, *, granularity: str = "paragraph",
    keep_unmatched: bool = False,
) -> dict:
    """Use the entry point's chapter matcher and make every skipped chapter visible."""
    if granularity not in ("paragraph", "sentence"):
        raise ValueError("Choose sentence or paragraph granularity")
    left, right = _chapters(source, granularity), _chapters(target, granularity)
    matches = match_extracted_chapters(left, right)
    authored = {"source": source.chapters, "target": target.chapters}
    cursors = {"source": 0, "target": 0}
    jobs = []
    pending = []

    def append(**fields):
        jobs.append({"job_id": f"job-{len(jobs)+1:04d}", "granularity": granularity, **fields})

    def advance(side, spine):
        chapters = authored[side]
        while cursors[side] < len(chapters):
            chapter = chapters[cursors[side]]
            cursors[side] += 1
            if chapter.spine_idx == spine:
                return chapter
            spec = {"chapter_id": chapter.chapter_id}
            if not chapter.alignment_paragraph_count:
                append(**{side: spec}, retain_reason="paratext")
            elif keep_unmatched:
                append(**{side: spec}, retain_reason=f"unmatched_{side}_chapter")
            else:
                pending.append({"before_job": len(jobs), "side": side, **spec,
                                "spine_idx": chapter.spine_idx, "paragraphs": chapter.alignment_paragraph_count,
                                "is_paratext": chapter.is_paratext})
        if spine is not None:
            raise ValueError(f"Non-monotone chapter match on {side} at spine {spine}")

    by_spine = [{ch.spine_idx: ch for ch in side} for side in (left, right)]
    for index, match in enumerate(matches):
        src = advance("source", match.source_chapter.spine_idx)
        tgt = advance("target", match.target_chapter.spine_idx)
        counts = (src.alignment_paragraph_count, tgt.alignment_paragraph_count)
        flags = []
        if src.is_paratext or tgt.is_paratext:
            flags.append("possible_paratext")
        if max(counts) >= 6 and max(counts) > 2 * min(counts):
            flags.append("uneven_paragraph_counts")
        split = None
        if granularity == "paragraph" and not (src.is_paratext or tgt.is_paratext) and index + 1 < len(matches):
            split = _continuation(match, matches[index + 1], by_spine)
        if split is None:
            append(source={"chapter_id": src.chapter_id}, target={"chapter_id": tgt.chapter_id},
                   heuristic_score=round(match.score, 4), body_paragraphs=counts, flags=flags)
            continue
        side, spine, boundary, cut = split
        multi, single = ("source", "target") if side == 0 else ("target", "source")
        head, whole = (src, tgt) if side == 0 else (tgt, src)
        tail = advance(multi, spine)
        for part, bounds, size in ((head, {"end_para": boundary - 1}, cut),
                                   (tail, {"start_para": boundary}, counts[1-side] - cut)):
            sizes = (part.alignment_paragraph_count, size)
            append(**{single: {"chapter_id": whole.chapter_id, **bounds}, multi: {"chapter_id": part.chapter_id}},
                   body_paragraphs=sizes if side == 0 else sizes[::-1], flags=["review_continuation"])
    advance("source", None)
    advance("target", None)
    return {
        "version": 1, "source_inventory_id": inventory_id(source),
        "target_inventory_id": inventory_id(target), "jobs": jobs, "unmatched": pending,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--source-lang", default="ja")
    parser.add_argument("--target-lang", default="zh")
    parser.add_argument("--output", required=True, type=Path, help="New editable plan JSON")
    parser.add_argument("--granularity", choices=("paragraph", "sentence"), default="paragraph")
    parser.add_argument("--extract-dir", type=Path, help="Also save both extractions including text")
    parser.add_argument("--keep-unmatched", action="store_true",
                        help="Explicitly preserve unmatched chapters as unpaired instead of leaving them pending")
    args = parser.parse_args()
    outputs = [args.output]
    if args.extract_dir:
        outputs += [args.extract_dir / f"{side}_extraction.json" for side in ("source", "target")]
    if len(set(p.resolve() for p in outputs)) != len(outputs) or any(p.exists() for p in outputs):
        parser.error("Choose distinct new output files to protect existing plans and extracts")
    settings = dict(granularity=args.granularity,
                    include_sentences=args.granularity == "sentence" or args.extract_dir is not None)
    source = extract_book(args.source, language=args.source_lang, **settings)
    target = extract_book(args.target, language=args.target_lang, **settings)
    plan = propose_plan(source, target, granularity=args.granularity, keep_unmatched=args.keep_unmatched)
    coverage = inspect_slice_plan(source, target, plan) if plan["jobs"] else {"complete": False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.extract_dir:
        save_extraction_json(source, outputs[1])
        save_extraction_json(target, outputs[2])
    print(json.dumps({"jobs": len(plan["jobs"]), "unmatched": len(plan["unmatched"]),
                      "flagged": sum(bool(job.get("flags")) for job in plan["jobs"]),
                      "complete": coverage["complete"]}))


if __name__ == "__main__":
    main()
