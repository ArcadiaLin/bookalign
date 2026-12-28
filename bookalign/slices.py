"""Validate explicit chapter slices against both complete extraction inventories."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from bookalign.align.aligner import align_segments
from bookalign.models.types import AlignmentResult, BookExtraction, Segment, SegmentRecord


@dataclass
class _Selection:
    spec: dict
    body: list[Segment]
    retained: list[Segment]

    def summary(self) -> dict:
        return {
            **self.spec,
            "alignable_count": len(self.body),
            "retained_count": len(self.retained),
            "text_preview": " ".join(s.text for s in self.body[:3])[:240],
        }


def _position(segment: Segment) -> tuple[int, int]:
    return segment.chapter_idx, segment.paragraph_idx


def inventory_id(extraction: BookExtraction) -> str:
    """Bind new plans to the ordered paragraph content and spine coordinates."""
    digest = sha256(extraction.language.encode("utf-8"))
    for record in extraction.paragraph_segments:
        seg = record.segment
        identity = [record.chapter_id, *_position(seg), seg.text]
        digest.update(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return digest.hexdigest()


def _ranges(records: list[SegmentRecord]) -> list[dict]:
    ranges = []
    for record in records:
        para = record.segment.paragraph_idx
        if (ranges and ranges[-1]["chapter_id"] == record.chapter_id
                and ranges[-1]["end_para"] + 1 == para):
            ranges[-1]["end_para"] = para
        else:
            ranges.append({"chapter_id": record.chapter_id, "start_para": para, "end_para": para})
    return ranges


class _Inventory:
    def __init__(self, extraction: BookExtraction, side: str):
        self.side = side
        self.paragraphs = {}
        self.records = defaultdict(list)
        self.selected = {}
        self.last = (-1, -1)
        for record in extraction.paragraph_segments:
            key = _position(record.segment)
            if key in self.paragraphs:
                raise ValueError(f"Duplicate {side} paragraph {key} in extraction")
            self.paragraphs[key] = record
            self.records["paragraph", record.chapter_id].append(record)
        for record in extraction.sentence_segments:
            key = _position(record.segment)
            other = self.paragraphs.setdefault(key, record)
            if other.chapter_id != record.chapter_id:
                raise ValueError(f"Inconsistent {side} chapter_id at {key}. Re-extract the book")
            self.records["sentence", record.chapter_id].append(record)

    def select(self, spec: dict, level: str, job_id: str) -> _Selection:
        if not isinstance(spec, dict) or not isinstance(spec.get("chapter_id"), str):
            raise ValueError(f"Expected a {self.side} chapter_id for {job_id}")
        chapter = spec["chapter_id"]
        start, end = spec.get("start_para"), spec.get("end_para")
        label = f"{job_id} {self.side} {chapter}"
        if type(spec.get("include_headings", False)) is not bool:
            raise ValueError(f"Expected a boolean include_headings for {label}")
        if (any(v is not None and (type(v) is not int or v < 0) for v in (start, end))
                or (start is not None and end is not None and start > end)):
            raise ValueError(f"Invalid paragraph bounds for {label}")
        records = self.records[level, chapter]
        if not records:
            raise ValueError(f"Unknown or empty {level} chapter for {label}")

        selection = _Selection(spec, [], [])
        found = False
        for record in records:
            seg = record.segment
            if start is not None and seg.paragraph_idx < start:
                continue
            if end is not None and seg.paragraph_idx > end:
                continue
            found = True
            key = _position(seg)
            owner = self.selected.get(key)
            if owner is not None and owner != job_id:
                raise ValueError(f"Overlapping slices at {label} paragraph {key[1]} with {owner}")
            if key < self.last:
                raise ValueError(f"Out-of-order slice at {label} paragraph {key[1]}")
            self.last = key
            self.selected[key] = job_id
            if spec.get("exclude_note_like", False) and seg.is_note_like:
                selection.retained.append(seg)
            elif seg.alignment_role == "align" or (
                    spec.get("include_headings") is True and seg.paratext_kind == "chapter_heading"):
                selection.body.append(seg)
            elif spec.get("include_retained", True):
                selection.retained.append(seg)
        if not found:
            raise ValueError(f"No paragraphs in slice for {label}")
        return selection

    def summary(self) -> dict:
        body = [r for r in self.paragraphs.values() if r.segment.alignment_role == "align"]
        missing = [r for r in body if _position(r.segment) not in self.selected]
        return {
            "body_paragraphs": len(body),
            "unselected_body_count": len(missing),
            "unselected_body": _ranges(missing),
            "unselected_paratext_count": len(self.paragraphs) - len(self.selected) - len(missing),
        }


def inspect_alignment_side(extraction: BookExtraction, result: AlignmentResult, side: str) -> dict:
    """Check the output itself, including JSON imported without a slice plan."""
    if side not in ("source", "target") or extraction.language != getattr(result, f"{side}_lang"):
        raise ValueError("Alignment side or language differs from the extraction")
    inventory = _Inventory(extraction, side)
    expected = defaultdict(dict)
    for record in extraction.paragraph_segments + extraction.sentence_segments:
        seg = record.segment
        units = expected[_position(seg)]
        if seg.sentence_idx in units:
            raise ValueError(f"Duplicate {side} extraction unit at {_position(seg)}")
        units[seg.sentence_idx] = seg

    seen = defaultdict(set)
    counts = Counter()
    previous = None

    def observe(seg: Segment, kind: str) -> None:
        nonlocal previous
        key = _position(seg)
        index = seg.sentence_idx
        unit = expected.get(key, {}).get(index)
        if unit is None or unit.text != seg.text:
            raise ValueError(f"Unknown or changed {side} unit at {key}, sentence {index}")
        if ((unit.cfi and seg.cfi and unit.cfi != seg.cfi)
                or (unit.paragraph_cfi and seg.paragraph_cfi and unit.paragraph_cfi != seg.paragraph_cfi)):
            raise ValueError(f"Changed {side} anchor at {key}, sentence {index}. Re-extract this edition.")
        if seen[key] and (None in seen[key] or index is None or index in seen[key]):
            raise ValueError(f"Duplicate {side} coverage at {key}, sentence {index}")
        if kind != "retained":
            order = (*key, -1 if index is None else index)
            if previous is not None and order <= previous:
                raise ValueError(f"Out-of-order {side} alignment at {key}, sentence {index}")
            previous = order
        seen[key].add(index)
        counts[kind] += 1

    for pair in result.pairs:
        if not pair.source and not pair.target:
            raise ValueError("Empty alignment step")
        for seg in getattr(pair, side):
            observe(seg, "paired" if pair.source and pair.target else "single_sided")
    for seg in getattr(result, f"retained_{side}_segments"):
        observe(seg, "retained")

    missing = []
    partial = []
    for key, record in inventory.paragraphs.items():
        if record.segment.alignment_role != "align":
            continue
        indices = seen.get(key)
        if not indices:
            missing.append(record)
        elif None not in indices:
            gaps = expected[key].keys() - indices - {None}
            if gaps:
                missing.append(record)
                partial.append({"chapter_id": record.chapter_id, "paragraph": key[1],
                                "missing_sentences": sorted(gaps)})
    return {
        "paired_units": counts["paired"], "single_sided_units": counts["single_sided"],
        "retained_units": counts["retained"], "incomplete_body_count": len(missing),
        "incomplete_body": _ranges(missing), "partial_paragraphs": partial,
    }


def inspect_saved_books(
    alignment: AlignmentResult, books, *, retain_unmatched: bool = False,
) -> tuple[AlignmentResult, dict]:
    """Check a saved draft against each edition locally. Never fill holes inside an aligned document."""
    from zipfile import BadZipFile

    from ebooklib.epub import EpubException
    from lxml.etree import XMLSyntaxError

    from bookalign.api import extract_book

    if len(books) != 2:
        raise ValueError("Supply both original EPUBs in source, target order")
    if not alignment.pairs or alignment.aligner_name == "external":
        raise ValueError("Checking EPUB inventories requires a native draft with original locations")
    result = {}
    grain = "paragraph" if alignment.granularity == "paragraph" else "sentence"
    for side, path in zip(("source", "target"), books):
        try:
            view = extract_book(
                path, language=getattr(alignment, f"{side}_lang"), granularity=grain,
                extract_mode=alignment.extract_mode, include_sentences=grain == "sentence",
            )
        except (EpubException, XMLSyntaxError, BadZipFile) as error:
            raise ValueError(f"Cannot read the {side} EPUB for the local coverage check") from error
        summary = inspect_alignment_side(view, alignment, side)
        # Chapter IDs may include titles. Expose only numeric locations.
        spine = {c.chapter_id: c.spine_idx for c in view.chapters}
        used = {s.chapter_idx for p in alignment.pairs for s in getattr(p, side)}
        for key in ("incomplete_body", "partial_paragraphs"):
            for row in summary[key]:
                row["spine"] = spine[row.pop("chapter_id")]
        summary["inside_aligned_spines"] = sum(
            r["end_para"] - r["start_para"] + 1 for r in summary["incomplete_body"] if r["spine"] in used
        )
        if retain_unmatched and summary["incomplete_body_count"]:
            if summary["inside_aligned_spines"] or summary["partial_paragraphs"]:
                raise ValueError(f"Check missing {side} text inside an aligned document or partial paragraph first")
            missing = {(r["spine"], i) for r in summary["incomplete_body"]
                       for i in range(r["start_para"], r["end_para"] + 1)}
            additional = [replace(record.segment, alignment_role="retain", filter_reason=f"unmatched_{side}_chapter")
                          for record in view.paragraph_segments if _position(record.segment) in missing]
            field = f"retained_{side}_segments"
            alignment = replace(alignment, **{field: [*getattr(alignment, field), *additional]})
            summary = inspect_alignment_side(view, alignment, side)
            if summary["incomplete_body_count"]:
                raise ValueError(f"Incomplete {side} coverage after retaining unmatched documents")
            summary["inside_aligned_spines"] = 0
            summary["added_paragraphs"] = len(additional)
        result[side] = summary
        del view
    result["complete"] = all(not result[side]["incomplete_body_count"] for side in ("source", "target"))
    return alignment, result


def inspect_alignment(source: BookExtraction, target: BookExtraction, result: AlignmentResult) -> dict:
    """Require unique ordered units from the two supplied editions, and report gaps."""
    if (source.language, target.language) != (result.source_lang, result.target_lang):
        raise ValueError("Alignment languages differ from the two extractions")
    coverage = {"source": inspect_alignment_side(source, result, "source"),
                "target": inspect_alignment_side(target, result, "target")}
    coverage["complete"] = not any(s["incomplete_body_count"] for s in coverage.values())
    return coverage


def _prepare(source: BookExtraction, target: BookExtraction, plan: dict | None,
             default_level: str = "sentence", *, allow_empty: bool = False):
    if not isinstance(plan, dict) or not plan:
        raise ValueError("slice_plan is required for production alignment")
    for side, extraction in (("source", source), ("target", target)):
        key = f"{side}_inventory_id"
        if key in plan and plan[key] != inventory_id(extraction):
            raise ValueError(f"Changed {side} inventory. Regenerate the chapter plan for this edition.")
    key = "jobs" if "jobs" in plan else "pairs"
    jobs = plan.get(key)
    if not isinstance(jobs, list) or (not jobs and not allow_empty):
        raise ValueError("slice_plan must contain non-empty jobs or pairs")
    src, tgt = _Inventory(source, "source"), _Inventory(target, "target")
    ids = set()
    selections = []
    for index, job in enumerate(jobs, start=1):
        if not isinstance(job, dict):
            raise ValueError(f"Expected a slice job at position {index}")
        job_id = job.get("job_id", f"{key[:-1]}-{index:03d}")
        if not isinstance(job_id, str) or not job_id.strip() or job_id in ids:
            raise ValueError(f"Invalid or duplicate job_id {job_id!r}")
        ids.add(job_id)
        level = job.get("granularity", default_level)
        if level not in ("sentence", "paragraph"):
            raise ValueError(f"Unsupported granularity for {job_id}: {level}")
        reason = job.get("retain_reason")
        sides = [side for side in ("source", "target") if job.get(side) is not None]
        if len(sides) == 1:
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(f"Single-sided job {job_id} requires a retain_reason")
        elif len(sides) != 2 or reason is not None:
            raise ValueError(f"Expected a pair or one side with retain_reason for {job_id}")
        left = src.select(job["source"], level, job_id) if "source" in sides else None
        right = tgt.select(job["target"], level, job_id) if "target" in sides else None
        selections.append((job_id, level, left, right, reason))
    coverage = {"source": src.summary(), "target": tgt.summary()}
    coverage["complete"] = not any(s["unselected_body_count"] for s in coverage.values())
    return selections, coverage


def inspect_slice_plan(source: BookExtraction, target: BookExtraction, plan: dict) -> dict:
    """Check both sides without invoking an aligner. All paragraph bounds are inclusive."""
    return _prepare(source, target, plan)[1]


def align_from_slice_plan(
    *,
    source_extraction: BookExtraction,
    target_extraction: BookExtraction,
    slice_plan: dict | None,
    aligner,
    require_complete: bool = False,
) -> tuple[AlignmentResult, dict]:
    """Allow partial inspection, but require explicit opt-in for a partial production build."""
    selections, coverage = _prepare(
        source_extraction, target_extraction, slice_plan, getattr(aligner, "granularity", "sentence"),
    )
    if require_complete and not coverage["complete"]:
        raise ValueError(
            f"Unselected body paragraphs in slice plan: {coverage}. "
            "Inspect the ranges or explicitly allow a partial preview."
        )
    levels = {level for _, level, *_ in selections}
    if getattr(aligner, "granularity", None) and levels != {aligner.granularity}:
        raise ValueError(f"This aligner requires {aligner.granularity} granularity for all jobs")
    combined = AlignmentResult(
        pairs=[],
        source_lang=source_extraction.language,
        target_lang=target_extraction.language,
        granularity=levels.pop() if len(levels) == 1 else "mixed",
        extract_mode=source_extraction.extract_mode,
    )
    jobs = []
    for job_id, level, src, tgt, reason in selections:
        if reason is not None:
            selection = src or tgt
            retained = combined.retained_source_segments if src else combined.retained_target_segments
            retained.extend(replace(seg, alignment_role="retain", filter_reason=reason)
                            for seg in selection.body)
            retained.extend(selection.retained)
            jobs.append({"job_id": job_id, "granularity": level, "retain_reason": reason,
                         "source" if src else "target": selection.summary(), "pair_count": 0})
            continue
        result = align_segments(
            src.body, tgt.body,
            source_lang=combined.source_lang,
            target_lang=combined.target_lang,
            granularity=level,
            aligner=aligner,
        )
        combined.pairs.extend(replace(pair, job_id=job_id) for pair in result.pairs)
        combined.score_kind = result.score_kind
        combined.aligner_name = result.aligner_name
        combined.retained_source_segments.extend(src.retained)
        combined.retained_target_segments.extend(tgt.retained)
        jobs.append({
            "job_id": job_id, "granularity": level,
            "source": src.summary(), "target": tgt.summary(), "pair_count": len(result.pairs),
        })
    actual = inspect_alignment(source_extraction, target_extraction, combined)
    for side in ("source", "target"):
        coverage[side].update(actual[side])
    coverage["complete"] = coverage["complete"] and actual["complete"]
    if require_complete and not coverage["complete"]:
        raise ValueError(f"Incomplete alignment: {actual}")
    return combined, {"mode": "slice_plan", "jobs": jobs, "coverage": coverage}
