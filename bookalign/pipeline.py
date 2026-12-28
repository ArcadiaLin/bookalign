"""Pipeline helpers for extraction, alignment, and EPUB building."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

from ebooklib import epub

from bookalign.alignment_json import load_alignment_result, save_alignment_result
from bookalign.api import _extract_inventory, extract_book
from bookalign.align.aligner import align_segments
from bookalign.align.base import BaseAligner
from bookalign.align.bertalign_adapter import BertalignAdapter
from bookalign.epub.builder import (
    build_bilingual_epub,
    build_bilingual_epub_on_source_layout,
)
from bookalign.epub.reader import read_epub
from bookalign.models.types import AlignmentResult, Segment
from bookalign.slices import align_from_slice_plan, inspect_alignment

from bookalign.chapters import (
    ChapterMatch, ExtractedChapter, _chapter_label,
    _is_structured_paratext, _structural_paratext_indexes,
    extract_sentence_chapters, match_extracted_chapters,
)


def align_extracted_chapters(
    source_chapters: list[ExtractedChapter],
    target_chapters: list[ExtractedChapter],
    *,
    source_lang: str,
    target_lang: str,
    chapter_match_mode: str = 'structured',
    aligner: BaseAligner | None = None,
    enable_local_realign: bool = False,
) -> AlignmentResult:
    """Align extracted chapters in spine order."""

    engine = aligner or BertalignAdapter(
        src_lang=source_lang,
        tgt_lang=target_lang,
    )
    granularity = getattr(engine, 'granularity', 'sentence')
    if granularity != 'sentence' and enable_local_realign:
        raise ValueError('Local sentence realignment is incompatible with paragraph alignment')

    pairs = []
    chapter_matches = match_extracted_chapters(
        source_chapters,
        target_chapters,
        chapter_match_mode=chapter_match_mode,
    )
    matched_target_spine_idxs = {match.target_chapter.spine_idx for match in chapter_matches}
    matched_source_spine_idxs = {match.source_chapter.spine_idx for match in chapter_matches}
    for chapter_match in chapter_matches:
        chapter_result = align_segments(
            chapter_match.source_chapter.alignment_segments,
            chapter_match.target_chapter.alignment_segments,
            source_lang=source_lang,
            target_lang=target_lang,
            granularity=granularity,
            aligner=engine,
        )
        if enable_local_realign:
            chapter_result = _realign_suspect_windows(
                chapter_result,
                src_segments=chapter_match.source_chapter.alignment_segments,
                tgt_segments=chapter_match.target_chapter.alignment_segments,
                source_lang=source_lang,
                target_lang=target_lang,
                aligner=engine,
            )
        # Automatic matches need the same boundary protection as explicit
        # slices, including a leading translation-only step in a new chapter.
        job_id = f'auto-{chapter_match.source_chapter.spine_idx}-{chapter_match.target_chapter.spine_idx}'
        pairs.extend(replace(pair, job_id=job_id) for pair in chapter_result.pairs)

    return AlignmentResult(
        pairs=pairs,
        source_lang=source_lang,
        target_lang=target_lang,
        granularity=granularity,
        score_kind=getattr(engine, 'score_kind', 'unknown'),
        aligner_name=getattr(engine, 'name', ''),
        retained_source_segments=_collect_retained(source_chapters, matched_source_spine_idxs, 'source'),
        retained_target_segments=_collect_retained(target_chapters, matched_target_spine_idxs, 'target'),
    )


def _realign_suspect_windows(
    alignment: AlignmentResult,
    *,
    src_segments: list[Segment],
    tgt_segments: list[Segment],
    source_lang: str,
    target_lang: str,
    aligner: BaseAligner,
) -> AlignmentResult:
    if len(alignment.pairs) < 6:
        return alignment

    src_lookup = {id(segment): idx for idx, segment in enumerate(src_segments)}
    tgt_lookup = {id(segment): idx for idx, segment in enumerate(tgt_segments)}
    local_aligner = _build_local_realign_aligner(
        aligner,
        source_lang=source_lang,
        target_lang=target_lang,
    )
    pairs = list(alignment.pairs)
    for _ in range(4):
        pair_ranges = _merge_pair_ranges(_detect_suspect_pair_ranges(pairs))
        if not pair_ranges:
            break
        suspect_start, suspect_end = pair_ranges[0]
        segment_window = _expand_pair_range_to_segment_window(
            pairs,
            suspect_start=suspect_start,
            suspect_end=suspect_end,
            src_lookup=src_lookup,
            tgt_lookup=tgt_lookup,
            src_total=len(src_segments),
            tgt_total=len(tgt_segments),
        )
        if segment_window is None:
            continue
        src_start, src_end, tgt_start, tgt_end = segment_window
        replace_start, replace_end = _pair_index_span_for_segment_window(
            pairs,
            src_lookup=src_lookup,
            tgt_lookup=tgt_lookup,
            src_start=src_start,
            src_end=src_end,
            tgt_start=tgt_start,
            tgt_end=tgt_end,
        )
        if replace_start is None or replace_end is None:
            continue

        original_window = pairs[replace_start : replace_end + 1]
        # A boundary may intersect a multi-segment step. Re-align every
        # segment being removed, including the outer part of a split/merge.
        candidate = align_segments(
            [s for pair in original_window for s in pair.source],
            [s for pair in original_window for s in pair.target],
            source_lang=source_lang,
            target_lang=target_lang,
            granularity='sentence',
            aligner=local_aligner,
        ).pairs
        if not candidate:
            continue
        if not _should_accept_realign_candidate(original_window, candidate):
            break
        pairs[replace_start : replace_end + 1] = candidate
        pairs = _rerun_suffix_after_window(
            pairs,
            replace_end=replace_start + len(candidate) - 1,
            src_segments=src_segments,
            tgt_segments=tgt_segments,
            src_lookup=src_lookup,
            tgt_lookup=tgt_lookup,
            source_lang=source_lang,
            target_lang=target_lang,
            aligner=aligner,
        )

    return AlignmentResult(
        pairs=pairs,
        source_lang=alignment.source_lang,
        target_lang=alignment.target_lang,
        granularity=alignment.granularity,
        score_kind=alignment.score_kind,
        extract_mode=alignment.extract_mode,
        retained_source_segments=alignment.retained_source_segments,
        retained_target_segments=alignment.retained_target_segments,
    )


def _build_local_realign_aligner(
    aligner: BaseAligner,
    *,
    source_lang: str,
    target_lang: str,
) -> BaseAligner:
    if isinstance(aligner, BertalignAdapter):
        return BertalignAdapter(
            model_name=aligner.model_name,
            device=aligner.device,
            max_align=min(2, aligner.max_align),
            top_k=min(2, aligner.top_k),
            win=max(2, min(aligner.win, 3)),
            skip=min(aligner.skip, -0.8),
            margin=aligner.margin,
            len_penalty=aligner.len_penalty,
            src_lang=source_lang,
            tgt_lang=target_lang,
            default_score=aligner.default_score,
        )
    return aligner


def _rerun_suffix_after_window(
    pairs: list,
    *,
    replace_end: int,
    src_segments: list[Segment],
    tgt_segments: list[Segment],
    src_lookup: dict[int, int],
    tgt_lookup: dict[int, int],
    source_lang: str,
    target_lang: str,
    aligner: BaseAligner,
) -> list:
    consumed_src = [
        src_lookup[id(segment)]
        for pair in pairs[: replace_end + 1]
        for segment in pair.source
        if id(segment) in src_lookup
    ]
    consumed_tgt = [
        tgt_lookup[id(segment)]
        for pair in pairs[: replace_end + 1]
        for segment in pair.target
        if id(segment) in tgt_lookup
    ]
    if not consumed_src or not consumed_tgt:
        return pairs

    next_src = max(consumed_src) + 1
    next_tgt = max(consumed_tgt) + 1
    if next_src >= len(src_segments) or next_tgt >= len(tgt_segments):
        return pairs

    original_suffix = pairs[replace_end + 1 :]
    candidate_suffix = align_segments(
        src_segments[next_src:],
        tgt_segments[next_tgt:],
        source_lang=source_lang,
        target_lang=target_lang,
        granularity='sentence',
        aligner=aligner,
    ).pairs
    if not candidate_suffix:
        return pairs
    if original_suffix:
        original_prefix = original_suffix[:12]
        candidate_prefix = candidate_suffix[:12]
        if candidate_prefix and not _should_accept_realign_candidate(original_prefix, candidate_prefix):
            return pairs
    if original_suffix and not _should_accept_realign_candidate(original_suffix, candidate_suffix):
        return pairs
    return [*pairs[: replace_end + 1], *candidate_suffix]


def _detect_suspect_pair_ranges(pairs: list) -> list[tuple[int, int]]:
    total = len(pairs)
    if total < 6:
        return []

    window_size = min(8, max(6, total))
    lookback_size = min(6, max(3, total // 8))
    boundary = 60 if total > 160 else max(0, total // 8)
    flagged: list[tuple[int, int]] = []

    for start in range(0, total - window_size + 1):
        end = start + window_size - 1
        if boundary and (end < boundary or start >= total - boundary):
            continue
        window = pairs[start : end + 1]
        lookback_start = max(0, start - lookback_size)
        lookback = pairs[lookback_start:start]
        if lookback and _one_to_one_ratio(lookback) < 0.6:
            continue
        big = sum(1 for pair in window if _is_big_bead(pair))
        skip = sum(1 for pair in window if _is_skip_pair(pair))
        extreme = sum(1 for pair in window if _has_extreme_length_ratio(pair))
        if (
            (big >= 3 and skip >= 1)
            or big >= 4
            or ((big + skip) >= 3 and extreme >= 2)
        ):
            flagged.append((start, end))
    return flagged


def _merge_pair_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if not merged or start > merged[-1][1] + 1:
            merged.append((start, end))
            continue
        merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def _expand_pair_range_to_segment_window(
    pairs: list,
    *,
    suspect_start: int,
    suspect_end: int,
    src_lookup: dict[int, int],
    tgt_lookup: dict[int, int],
    src_total: int,
    tgt_total: int,
) -> tuple[int, int, int, int] | None:
    src_indices = [
        src_lookup[id(segment)]
        for pair in pairs[suspect_start : suspect_end + 1]
        for segment in pair.source
        if id(segment) in src_lookup
    ]
    tgt_indices = [
        tgt_lookup[id(segment)]
        for pair in pairs[suspect_start : suspect_end + 1]
        for segment in pair.target
        if id(segment) in tgt_lookup
    ]
    if not src_indices or not tgt_indices:
        return None
    context = 10
    return (
        max(0, min(src_indices) - context),
        min(src_total - 1, max(src_indices) + context),
        max(0, min(tgt_indices) - context),
        min(tgt_total - 1, max(tgt_indices) + context),
    )


def _pair_index_span_for_segment_window(
    pairs: list,
    *,
    src_lookup: dict[int, int],
    tgt_lookup: dict[int, int],
    src_start: int,
    src_end: int,
    tgt_start: int,
    tgt_end: int,
) -> tuple[int | None, int | None]:
    matching_indices = [
        idx
        for idx, pair in enumerate(pairs)
        if _pair_overlaps_segment_window(
            pair,
            src_lookup=src_lookup,
            tgt_lookup=tgt_lookup,
            src_start=src_start,
            src_end=src_end,
            tgt_start=tgt_start,
            tgt_end=tgt_end,
        )
    ]
    if not matching_indices:
        return None, None
    return matching_indices[0], matching_indices[-1]


def _pair_overlaps_segment_window(
    pair,
    *,
    src_lookup: dict[int, int],
    tgt_lookup: dict[int, int],
    src_start: int,
    src_end: int,
    tgt_start: int,
    tgt_end: int,
) -> bool:
    for segment in pair.source:
        idx = src_lookup.get(id(segment))
        if idx is not None and src_start <= idx <= src_end:
            return True
    for segment in pair.target:
        idx = tgt_lookup.get(id(segment))
        if idx is not None and tgt_start <= idx <= tgt_end:
            return True
    return False


def _should_accept_realign_candidate(original_pairs: list, candidate_pairs: list) -> bool:
    original = _window_metrics(original_pairs)
    candidate = _window_metrics(candidate_pairs)
    if candidate['score'] <= original['score']:
        return False
    if candidate['skip'] > original['skip']:
        return False
    if candidate['big'] > original['big']:
        return False
    return candidate['one_to_one'] >= original['one_to_one']


def _window_metrics(pairs: list) -> dict[str, float]:
    one_to_one = sum(1 for pair in pairs if len(pair.source) == 1 and len(pair.target) == 1)
    skip = sum(1 for pair in pairs if _is_skip_pair(pair))
    big = sum(1 for pair in pairs if _is_big_bead(pair))
    extreme = sum(1 for pair in pairs if _has_extreme_length_ratio(pair))
    score = one_to_one * 3.0 - skip * 2.5 - big * 2.0 - extreme * 1.0
    return {
        'one_to_one': one_to_one,
        'skip': skip,
        'big': big,
        'extreme': extreme,
        'score': score,
    }


def _one_to_one_ratio(pairs: list) -> float:
    if not pairs:
        return 0.0
    one_to_one = sum(1 for pair in pairs if len(pair.source) == 1 and len(pair.target) == 1)
    return one_to_one / len(pairs)


def _is_skip_pair(pair) -> bool:
    return not pair.source or not pair.target


def _is_big_bead(pair) -> bool:
    src_count = len(pair.source)
    tgt_count = len(pair.target)
    if src_count == 0 or tgt_count == 0:
        return False
    if (src_count, tgt_count) in {(1, 1), (1, 2), (2, 1), (2, 2)}:
        return False
    return src_count >= 3 or tgt_count >= 3


def _has_extreme_length_ratio(pair) -> bool:
    if not pair.source or not pair.target:
        return False
    src_len = max(1, sum(len(segment.text.strip()) for segment in pair.source))
    tgt_len = max(1, sum(len(segment.text.strip()) for segment in pair.target))
    ratio = max(src_len / tgt_len, tgt_len / src_len)
    return ratio >= 3.5


def align_books(
    source_book: epub.EpubBook,
    target_book: epub.EpubBook,
    *,
    source_lang: str,
    target_lang: str,
    chapter_match_mode: str | None = None,
    extract_mode: str = 'filtered_preserve',
    aligner: BaseAligner | None = None,
    enable_local_realign: bool = False,
) -> AlignmentResult:
    """Extract and align two books chapter by chapter."""

    result, _ = _align_and_inspect_books(
        source_book, target_book, source_lang=source_lang, target_lang=target_lang,
        chapter_match_mode=chapter_match_mode, extract_mode=extract_mode,
        aligner=aligner, enable_local_realign=enable_local_realign,
    )
    return result


def _align_and_inspect_books(
    source_book: epub.EpubBook, target_book: epub.EpubBook, *,
    source_lang: str, target_lang: str, chapter_match_mode: str | None, extract_mode: str,
    aligner: BaseAligner | None, enable_local_realign: bool,
) -> tuple[AlignmentResult, dict]:
    resolved_match_mode = _resolve_chapter_match_mode(chapter_match_mode, extract_mode=extract_mode)
    level = getattr(aligner, 'granularity', 'sentence')

    def read(book, language):
        return _extract_inventory(book, language=language, granularity=level, extract_mode=extract_mode,
                                  include_sentences=level != 'paragraph')

    source, source_chapters = read(source_book, source_lang)
    target, target_chapters = read(target_book, target_lang)
    source_alignment_chapters = [chapter for chapter in source_chapters if chapter.alignment_segments]
    target_alignment_chapters = [chapter for chapter in target_chapters if chapter.alignment_segments]
    result = align_extracted_chapters(
        source_alignment_chapters,
        target_alignment_chapters,
        source_lang=source_lang,
        target_lang=target_lang,
        chapter_match_mode=resolved_match_mode,
        aligner=aligner,
        enable_local_realign=enable_local_realign,
    )
    result.extract_mode = extract_mode
    result.retained_source_segments = _merge_retained_segments(
        [segment for chapter in source_chapters for segment in chapter.retained_segments],
        result.retained_source_segments,
    )
    result.retained_target_segments = _merge_retained_segments(
        [
            segment
            for chapter in target_chapters
            for segment in chapter.retained_segments
        ],
        result.retained_target_segments,
    )
    return result, inspect_alignment(source, target, result)


def _collect_retained(
    chapters: list[ExtractedChapter],
    matched: set[int],
    side: str,
) -> list[Segment]:
    retained: list[Segment] = []
    for chapter in chapters:
        retained.extend(chapter.retained_segments)
        if chapter.spine_idx in matched:
            continue
        for segment in chapter.alignment_segments:
            retained.append(
                replace(
                    segment,
                    alignment_role='retain',
                    filter_reason=segment.filter_reason or f'unmatched_{side}_chapter',
                )
            )
    return retained


def _merge_retained_segments(*groups: list[Segment]) -> list[Segment]:
    merged: list[Segment] = []
    seen: set[tuple[int, int, int | None, str, str]] = set()
    for group in groups:
        for segment in group:
            key = (
                segment.chapter_idx,
                segment.paragraph_idx,
                segment.sentence_idx,
                segment.paragraph_cfi or segment.cfi,
                segment.raw_html or segment.text,
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(segment)
    return merged


def _resolve_chapter_match_mode(chapter_match_mode: str | None, *, extract_mode: str) -> str:
    if extract_mode != 'filtered_preserve':
        raise ValueError(f'Unsupported extract_mode: {extract_mode}')
    if chapter_match_mode is not None:
        return chapter_match_mode
    return 'structured'


def run_bilingual_epub_pipeline(
    *,
    source_epub_path: str | Path,
    target_epub_path: str | Path,
    output_path: str | Path,
    source_lang: str = 'ja',
    target_lang: str = 'zh',
    builder_mode: str = 'simple',
    chapter_match_mode: str | None = None,
    extract_mode: str = 'filtered_preserve',
    alignment_json_input_path: str | Path | None = None,
    alignment_json_output_path: str | Path | None = None,
    slice_plan: dict | None = None,
    report_path: str | Path | None = None,
    allow_partial: bool = False,
    writeback_mode: str = 'paragraph',
    layout_direction: str = 'horizontal',
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    aligner: BaseAligner | None = None,
    enable_local_realign: bool = False,
) -> AlignmentResult:
    """Run the end-to-end pipeline and write a bilingual EPUB."""

    if layout_direction not in {'horizontal', 'source'}:
        raise ValueError(f'Unsupported layout_direction: {layout_direction}')
    if writeback_mode not in {'paragraph', 'inline'}:
        raise ValueError(f'Unsupported writeback_mode: {writeback_mode}')

    if alignment_json_input_path is not None and (slice_plan is not None or alignment_json_output_path is not None):
        raise ValueError('Use either an existing alignment or a new alignment run')
    if slice_plan is not None and (enable_local_realign or chapter_match_mode is not None):
        raise ValueError('Explicit slices cannot be combined with automatic chapter matching or local realignment')
    inputs = {Path(p).resolve() for p in (source_epub_path, target_epub_path, alignment_json_input_path) if p}
    outputs = [Path(p).resolve() for p in (output_path, alignment_json_output_path, report_path) if p]
    if len(set(outputs)) != len(outputs) or inputs.intersection(outputs):
        raise ValueError('All output files must be distinct and must not overwrite inputs')
    source_book = read_epub(source_epub_path)
    target_book = read_epub(target_epub_path)

    def inventories(src_lang, tgt_lang, mode, level):
        settings = dict(extract_mode=mode, granularity=level, include_sentences=level != 'paragraph')
        return (extract_book(source_book, language=src_lang, **settings),
                extract_book(target_book, language=tgt_lang, **settings))

    if alignment_json_input_path is not None:
        alignment = load_alignment_result(alignment_json_input_path)
        extract_mode = alignment.extract_mode
        level = 'paragraph' if alignment.granularity == 'paragraph' else 'sentence'
        left, right = inventories(alignment.source_lang, alignment.target_lang, extract_mode, level)
        coverage = inspect_alignment(left, right, alignment)
    elif slice_plan is not None:
        level = getattr(aligner, 'granularity', 'sentence')
        left, right = inventories(source_lang, target_lang, extract_mode, level)
        alignment, manifest = align_from_slice_plan(
            source_extraction=left, target_extraction=right, slice_plan=slice_plan,
            aligner=aligner, require_complete=not allow_partial,
        )
        coverage = manifest['coverage']
    else:
        alignment, coverage = _align_and_inspect_books(
            source_book,
            target_book,
            source_lang=source_lang,
            target_lang=target_lang,
            chapter_match_mode=chapter_match_mode,
            extract_mode=extract_mode,
            aligner=aligner,
            enable_local_realign=enable_local_realign,
        )

    if not coverage['complete'] and not allow_partial:
        raise ValueError(f'Incomplete alignment: {coverage}. Use --allow-partial for a preview.')
    if writeback_mode == 'inline' and alignment.granularity != 'sentence':
        raise ValueError('Inline writeback requires sentence granularity')
    if alignment_json_output_path is not None:
        save_alignment_result(alignment, alignment_json_output_path)

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    build_bilingual_epub_from_alignment(
        alignment=alignment,
        source_book=source_book,
        target_book=target_book,
        output_path=output_path,
        builder_mode=builder_mode,
        writeback_mode=writeback_mode,
        layout_direction=layout_direction,
        emit_translation_metadata=emit_translation_metadata,
        normalize_vertical_punctuation=normalize_vertical_punctuation,
        extract_mode=extract_mode,
    )
    if report_path is not None:
        from bookalign.epub.audit import audit_epub

        audit = audit_epub(output_path)
        report = {
            'pair_count': len(alignment.pairs), 'locked_pairs': sum(p.locked for p in alignment.pairs),
            'score_kind': alignment.score_kind, 'aligner_name': alignment.aligner_name,
            'granularity': alignment.granularity, 'coverage': coverage,
            'epub': {k: v for k, v in audit.items() if k != 'issues'},
        }
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return alignment


def build_bilingual_epub_from_alignment(
    *,
    alignment: AlignmentResult,
    source_book: epub.EpubBook,
    target_book: epub.EpubBook,
    output_path: str | Path,
    builder_mode: str = 'simple',
    writeback_mode: str = 'paragraph',
    layout_direction: str = 'horizontal',
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    extract_mode: str = 'filtered_preserve',
) -> None:
    if builder_mode == 'simple':
        build_bilingual_epub(
            alignment=alignment,
            source_book=source_book,
            target_book=target_book,
            output_path=Path(output_path),
        )
        return
    if builder_mode == 'source_layout':
        build_bilingual_epub_on_source_layout(
            alignment=alignment,
            source_book=source_book,
            target_book=target_book,
            output_path=Path(output_path),
            writeback_mode=writeback_mode,
            layout_direction=layout_direction,
            emit_translation_metadata=emit_translation_metadata,
            normalize_vertical_punctuation=normalize_vertical_punctuation,
            extract_mode=extract_mode,
        )
        return
    raise ValueError(f'Unsupported builder_mode: {builder_mode}')


def build_bilingual_epub_from_alignment_json(
    *,
    source_epub_path: str | Path,
    target_epub_path: str | Path,
    alignment_json_path: str | Path,
    output_path: str | Path,
    builder_mode: str = 'simple',
    writeback_mode: str = 'paragraph',
    layout_direction: str = 'horizontal',
    emit_translation_metadata: bool = False,
    normalize_vertical_punctuation: bool = True,
    extract_mode: str = 'filtered_preserve',
    allow_partial: bool = False,
) -> AlignmentResult:
    """Validate a saved alignment against both editions before rebuilding."""
    return run_bilingual_epub_pipeline(
        source_epub_path=source_epub_path,
        target_epub_path=target_epub_path,
        alignment_json_input_path=alignment_json_path,
        output_path=output_path,
        builder_mode=builder_mode,
        writeback_mode=writeback_mode,
        layout_direction=layout_direction,
        emit_translation_metadata=emit_translation_metadata,
        normalize_vertical_punctuation=normalize_vertical_punctuation,
        extract_mode=extract_mode,
        allow_partial=allow_partial,
    )
