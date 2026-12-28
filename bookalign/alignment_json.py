"""Serialize and load alignment results for repeatable builder tests."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from bookalign.models.types import AlignmentResult, AlignedPair, JumpFragment, Segment, TextSpan


def save_alignment_result(alignment: AlignmentResult, path: str | Path, *, overwrite: bool = True) -> Path:
    payload = {
        'source_lang': alignment.source_lang,
        'target_lang': alignment.target_lang,
        'granularity': alignment.granularity,
        'extract_mode': alignment.extract_mode,
        'score_kind': alignment.score_kind,
        'aligner_name': alignment.aligner_name,
        'pairs': [_pair_to_dict(pair) for pair in alignment.pairs],
        'retained_source_segments': [_segment_to_dict(segment) for segment in alignment.retained_source_segments],
        'retained_target_segments': [_segment_to_dict(segment) for segment in alignment.retained_target_segments],
    }
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    with output_path.open('w' if overwrite else 'x', encoding='utf-8') as stream:
        stream.write(text)
    return output_path


def load_alignment_result(path: str | Path) -> AlignmentResult:
    return _from_payload(json.loads(Path(path).read_text(encoding='utf-8')))


def load_alignment_snapshot(path: str | Path) -> tuple[AlignmentResult, str]:
    """Bind a review or edit to the exact bytes that were parsed."""
    data = Path(path).read_bytes()
    identity = sha256(data).hexdigest()
    payload = json.loads(data.decode('utf-8'))
    del data
    return _from_payload(payload), identity


def _from_payload(payload: dict) -> AlignmentResult:
    return AlignmentResult(
        pairs=[_pair_from_dict(item) for item in payload.get('pairs', [])],
        source_lang=payload.get('source_lang', ''),
        target_lang=payload.get('target_lang', ''),
        granularity=payload.get('granularity', ''),
        extract_mode=payload.get('extract_mode', 'filtered_preserve'),
        score_kind=payload.get('score_kind', 'unknown'),
        aligner_name=payload.get('aligner_name', ''),
        retained_source_segments=[_segment_from_dict(item) for item in payload.get('retained_source_segments', [])],
        retained_target_segments=[_segment_from_dict(item) for item in payload.get('retained_target_segments', [])],
    )


def _pair_to_dict(pair: AlignedPair) -> dict:
    return {
        'source': [_segment_to_dict(segment) for segment in pair.source],
        'target': [_segment_to_dict(segment) for segment in pair.target],
        'score': pair.score,
        **({'job_id': pair.job_id} if pair.job_id else {}),
        **({'locked': True} if pair.locked else {}),
    }


def _pair_from_dict(payload: dict) -> AlignedPair:
    if not isinstance(payload.get('job_id', ''), str) or not isinstance(payload.get('locked', False), bool):
        raise ValueError('Invalid pair metadata')
    return AlignedPair(
        source=[_segment_from_dict(item) for item in payload.get('source', [])],
        target=[_segment_from_dict(item) for item in payload.get('target', [])],
        score=float(payload.get('score', 0.0)),
        job_id=payload.get('job_id', ''),
        locked=payload.get('locked', False),
    )


def _segment_to_dict(segment: Segment) -> dict:
    return {
        'text': segment.text,
        'cfi': segment.cfi,
        'chapter_idx': segment.chapter_idx,
        'paragraph_idx': segment.paragraph_idx,
        'sentence_idx': segment.sentence_idx,
        'paragraph_cfi': segment.paragraph_cfi,
        'text_start': segment.text_start,
        'text_end': segment.text_end,
        'raw_html': segment.raw_html,
        'element_xpath': segment.element_xpath,
        'has_jump_markup': segment.has_jump_markup,
        'is_note_like': segment.is_note_like,
        'alignment_role': segment.alignment_role,
        'paratext_kind': segment.paratext_kind,
        'filter_reason': segment.filter_reason,
        'jump_fragments': [_jump_fragment_to_dict(fragment) for fragment in segment.jump_fragments],
        'spans': [_span_to_dict(span) for span in segment.spans],
    }


def _segment_from_dict(payload: dict) -> Segment:
    return Segment(
        text=payload.get('text', ''),
        cfi=payload.get('cfi', ''),
        chapter_idx=int(payload.get('chapter_idx', 0)),
        paragraph_idx=int(payload.get('paragraph_idx', 0)),
        sentence_idx=payload.get('sentence_idx'),
        paragraph_cfi=payload.get('paragraph_cfi', ''),
        text_start=payload.get('text_start'),
        text_end=payload.get('text_end'),
        raw_html=payload.get('raw_html', ''),
        element_xpath=payload.get('element_xpath', ''),
        has_jump_markup=bool(payload.get('has_jump_markup', False)),
        is_note_like=bool(payload.get('is_note_like', False)),
        alignment_role=payload.get('alignment_role', 'align'),
        paratext_kind=payload.get('paratext_kind', 'body'),
        filter_reason=payload.get('filter_reason', ''),
        jump_fragments=[_jump_fragment_from_dict(item) for item in payload.get('jump_fragments', [])],
        spans=[_span_from_dict(item) for item in payload.get('spans', [])],
    )


def _jump_fragment_to_dict(fragment: JumpFragment) -> dict:
    return {
        'kind': fragment.kind,
        'text': fragment.text,
        'start': fragment.start,
        'end': fragment.end,
        'href': fragment.href,
        'anchor_id': fragment.anchor_id,
    }


def _jump_fragment_from_dict(payload: dict) -> JumpFragment:
    return JumpFragment(
        kind=payload.get('kind', ''),
        text=payload.get('text', ''),
        start=payload.get('start'),
        end=payload.get('end'),
        href=payload.get('href', ''),
        anchor_id=payload.get('anchor_id', ''),
    )


def _span_to_dict(span: TextSpan) -> dict:
    return {
        'text': span.text,
        'xpath': span.xpath,
        'text_node_index': span.text_node_index,
        'char_offset': span.char_offset,
        'source_kind': span.source_kind,
        'cfi_text_node_index': span.cfi_text_node_index,
        'cfi_exact': span.cfi_exact,
    }


def _span_from_dict(payload: dict) -> TextSpan:
    return TextSpan(
        text=payload.get('text', ''),
        xpath=payload.get('xpath', ''),
        text_node_index=int(payload.get('text_node_index', 0)),
        char_offset=int(payload.get('char_offset', 0)),
        source_kind=payload.get('source_kind', 'text'),
        cfi_text_node_index=payload.get('cfi_text_node_index'),
        cfi_exact=bool(payload.get('cfi_exact', False)),
    )
