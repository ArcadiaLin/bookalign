"""Alignment orchestration helpers."""

from __future__ import annotations

from numbers import Integral

from bookalign.align.base import BaseAligner
from bookalign.align.bertalign_adapter import BertalignAdapter
from bookalign.models.types import AlignedPair, AlignmentResult, Segment


def build_aligned_pairs(
    src_segments: list[Segment],
    tgt_segments: list[Segment],
    beads: list[tuple[list[int], list[int], float]],
) -> list[AlignedPair]:
    """Preserve path order and expose unreported gaps as single-sided pairs.

    The two books have unrelated spine/paragraph coordinates. Only positions
    in the original input lists define order within a slice.
    """
    pairs: list[AlignedPair] = []
    src_next = tgt_next = 0

    def fill_gaps(src_stop: int, tgt_stop: int) -> None:
        pairs.extend(AlignedPair([s], [], 0.0) for s in src_segments[src_next:src_stop])
        pairs.extend(AlignedPair([], [t], 0.0) for t in tgt_segments[tgt_next:tgt_stop])

    for src_ids, tgt_ids, score in beads:
        if not src_ids and not tgt_ids:
            raise ValueError('Empty alignment step')
        src_start = _step_start(src_ids, src_next, len(src_segments), 'source')
        tgt_start = _step_start(tgt_ids, tgt_next, len(tgt_segments), 'target')
        fill_gaps(src_start, tgt_start)
        src_next, tgt_next = src_start + len(src_ids), tgt_start + len(tgt_ids)
        pairs.append(AlignedPair(src_segments[src_start:src_next], tgt_segments[tgt_start:tgt_next], score))
    fill_gaps(len(src_segments), len(tgt_segments))
    return pairs


def _step_start(indices: list[int], cursor: int, size: int, side: str) -> int:
    if not indices:
        return cursor
    start = indices[0]
    if (any(isinstance(i, bool) or not isinstance(i, Integral) for i in indices)
            or start < cursor or start + len(indices) > size
            or list(indices) != list(range(start, start + len(indices)))):
        raise ValueError(f'Invalid {side} alignment step {indices!r} at index {cursor} of {size}')
    return start


def align_segments(
    src_segments: list[Segment],
    tgt_segments: list[Segment],
    *,
    source_lang: str,
    target_lang: str,
    granularity: str,
    aligner: BaseAligner | None = None,
) -> AlignmentResult:
    """Align project segments and return the project-level result model."""
    engine = aligner or BertalignAdapter(
        src_lang=source_lang,
        tgt_lang=target_lang,
    )
    if getattr(engine, 'granularity', granularity) != granularity:
        raise ValueError(f'This aligner requires {engine.granularity} granularity, got {granularity}')
    beads = engine.align(
        [segment.text for segment in src_segments],
        [segment.text for segment in tgt_segments],
    )
    return AlignmentResult(
        pairs=build_aligned_pairs(src_segments, tgt_segments, beads),
        source_lang=source_lang,
        target_lang=target_lang,
        granularity=granularity,
        score_kind=getattr(engine, 'score_kind', 'unknown'),
        aligner_name=getattr(engine, 'name', ''),
    )


def align_segments_with_bertalign(
    src_segments: list[Segment],
    tgt_segments: list[Segment],
    *,
    source_lang: str,
    target_lang: str,
    granularity: str,
    **kwargs,
) -> AlignmentResult:
    """Convenience entry point for the current default aligner."""
    return align_segments(
        src_segments,
        tgt_segments,
        source_lang=source_lang,
        target_lang=target_lang,
        granularity=granularity,
        aligner=BertalignAdapter(
            src_lang=source_lang,
            tgt_lang=target_lang,
            **kwargs,
        ),
    )
