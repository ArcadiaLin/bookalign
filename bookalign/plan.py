"""Create or inspect an editable chapter plan. Offline unless live review is requested."""

from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import InvalidOperation
import json
from pathlib import Path
from types import SimpleNamespace

from bookalign.api import extract_book, save_extraction_json
from bookalign.models.types import BookExtraction
from bookalign.chapters import ExtractedChapter, _looks_like_paratext, chapter_number, match_extracted_chapters
from bookalign.output_paths import check_outputs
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
        return {"status": "counts"}
    left = [s.text for s in single]
    right = [s.text for s in first + second]
    try:
        analysis = LengthAligner(rules=True).analyze(left, right)
    except ValueError:
        # A chapter exceeding the local search budget must stay pending.
        return {"status": "search_limit"}
    rows = {j: i for i, k, j, l in spans(analysis.steps) if k - i == l - j == 1}
    cut = rows.get(a)
    if not cut or rows.get(a - 1) != cut - 1:
        return {"status": "closed"}
    witnesses = {j for i, (j, _) in lexical_anchors(left, right).items() if rows.get(j) == i}
    before = sum(a - 8 <= j < a for j in witnesses)
    after = sum(a <= j < a + 8 for j in witnesses)
    return {"status": "supported" if before and after else "weak",
            "boundary": single[cut].paragraph_idx, "cut": cut, "before": before, "after": after,
            "previous": single[cut-1].paragraph_idx,
            "first_end": first[-1].paragraph_idx, "second_start": second[0].paragraph_idx}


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
    return {"split_side": ("source", "target")[split], "whole": current[1-split].spine_idx,
            "first": current[split].spine_idx, "second": middle.spine_idx,
            "second_body": len(middle.alignment_segments),
            **_seam(single, current[split].alignment_segments, middle.alignment_segments)}


def propose_plan(
    source: BookExtraction, target: BookExtraction, *, granularity: str = "paragraph",
    keep_unmatched: bool = False,
) -> dict:
    """Use the entry point's chapter matcher and make every skipped chapter visible."""
    return _proposal(source, target, granularity=granularity, keep_unmatched=keep_unmatched)[0]


def _proposal(source, target, *, granularity="paragraph", keep_unmatched=False):
    """Keep evidence, including rejected cuts, separate from the editable plan."""
    if granularity not in ("paragraph", "sentence"):
        raise ValueError("Choose sentence or paragraph granularity")
    left, right = _chapters(source, granularity), _chapters(target, granularity)
    matches = match_extracted_chapters(left, right)
    authored = {"source": source.chapters, "target": target.chapters}
    cursors = {"source": 0, "target": 0}
    jobs = []
    pending = []
    seams = []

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
        if split:
            seams.append(split)
        if not split or split["status"] != "supported":
            append(source={"chapter_id": src.chapter_id}, target={"chapter_id": tgt.chapter_id},
                   heuristic_score=round(match.score, 4), body_paragraphs=counts, flags=flags)
            continue
        side = 0 if split["split_side"] == "source" else 1
        spine, boundary, cut = split["second"], split["boundary"], split["cut"]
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
    }, seams


def _run(args):
    from bookalign.epub.structure import extract_with_notes

    diagnose = args.diagnostics or args.html
    plan = json.loads(args.check_plan.read_text(encoding="utf-8-sig")) if args.check_plan else None
    if args.check_plan and not isinstance(plan, dict):
        raise ValueError("Expected a slice plan object")
    jobs = (plan.get("jobs", plan.get("pairs", [])) if plan else [])
    if not isinstance(jobs, list):
        raise ValueError("Expected a list of slice jobs")
    sentences = (args.granularity == "sentence" or args.extract_dir is not None or
                 any(isinstance(job, dict) and job.get("granularity") == "sentence" for job in jobs))
    scans = {}
    views = []
    for side in ("source", "target"):
        path = getattr(args, side)
        settings = dict(language=getattr(args, f"{side}_lang"), granularity=args.granularity,
                        include_sentences=sentences)
        if diagnose:
            view, scans[side] = extract_with_notes(path, **settings)
        else:
            view = extract_book(path, **settings)
        views.append(view)
    seams = None
    if plan is None:
        plan, seams = _proposal(*views, granularity=args.granularity, keep_unmatched=args.keep_unmatched)
        jobs = plan["jobs"]
    summary = {"jobs": len(jobs)}
    if args.output:
        summary.update(unmatched=len(plan["unmatched"]), flagged=sum(bool(j.get("flags")) for j in jobs))
    if diagnose:
        from bookalign.diagnostics import diagnose_plan

        report = diagnose_plan(*views, plan, scans=scans, seams=seams if args.granularity == "paragraph" else None,
                               granularity=args.granularity, session=args.session)
        coverage = report["coverage"]
        summary.update({k: report[k] for k in ("counts", "planned_questions", "planned_requests", "usage")})
        if args.html:
            from bookalign.diagnostic_html import render_diagnostics

            _write(args.html, render_diagnostics(*views, report))
        if args.diagnostics:
            _write(args.diagnostics, json.dumps(report, ensure_ascii=False, indent=2))
    else:
        coverage = inspect_slice_plan(*views, plan) if jobs else {"complete": False}
    if args.output:
        _write(args.output, json.dumps(plan, ensure_ascii=False, indent=2))
    if args.extract_dir:
        for side, view in zip(("source", "target"), views):
            save_extraction_json(view, args.extract_dir / f"{side}_extraction.json")
    return {**summary, "complete": coverage["complete"]}


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)


def main():
    from bookalign.review import add_decision_options, decision_session

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--source-lang", default="ja")
    parser.add_argument("--target-lang", default="zh")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="New editable plan JSON")
    mode.add_argument("--check-plan", type=Path, help="Recheck an existing plan without rewriting it")
    parser.add_argument("--diagnostics", type=Path, help="New structural report JSON without book text")
    parser.add_argument("--html", type=Path, help="New offline structural report containing local excerpts")
    parser.add_argument("--granularity", choices=("paragraph", "sentence"), default="paragraph")
    parser.add_argument("--extract-dir", type=Path, help="Also save both extractions including text")
    parser.add_argument("--keep-unmatched", action="store_true",
                        help="Explicitly preserve unmatched chapters as unpaired instead of leaving them pending")
    add_decision_options(parser, payload="short excerpts at uncertain chapter boundaries")
    args = parser.parse_args()
    if args.check_plan and (args.keep_unmatched or not (args.diagnostics or args.html)):
        parser.error("--check-plan requires --diagnostics or --html and cannot use --keep-unmatched")
    if args.dm != "off" and not args.diagnostics:
        parser.error("Use --diagnostics to record decision results and usage")
    outputs = [p for p in (args.output, args.diagnostics, args.html) if p]
    if args.extract_dir:
        outputs += [args.extract_dir / f"{side}_extraction.json" for side in ("source", "target")]
    if any(p.exists() or p.is_symlink() for p in outputs):
        parser.error("Choose distinct new output files to protect existing plans, reports and extracts")
    try:
        cache = args.cache_dir or (args.diagnostics.parent / "decision-cache" if args.diagnostics else None)
        check_outputs([args.source, args.target, args.check_plan, args.env_file], outputs,
                      directories=[cache] if args.dm != "off" else [])
        options = argparse.Namespace(**{**vars(args), "alignment": args.check_plan, "output": args.diagnostics})
        args.session = decision_session(parser, options)
        print(json.dumps(_run(args)))
    except (OSError, ValueError, InvalidOperation) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
