"""High-level engineering APIs for EPUB extraction."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re

from ebooklib import epub

from bookalign.epub.reader import read_epub
from bookalign.epub.sentence_splitter import SentenceSplitter
from bookalign.extraction_json import load_extraction_result, save_extraction_result
from bookalign.models.types import BookExtraction, ChapterInfo, Segment, SegmentRecord
from bookalign.chapters import (
    ExtractedChapter,
    _extract_chapters,
    _chapter_label,
    _is_structured_paratext,
    _structural_paratext_indexes,
)

_NON_WORD_RE = re.compile(r'[^\w]+', re.UNICODE)


def load_epub(path: str | Path) -> epub.EpubBook:
    """Read an EPUB and return the parsed book object."""

    return read_epub(path)


def extract_book(
    source: str | Path | epub.EpubBook,
    *,
    language: str,
    granularity: str = 'sentence',
    extract_mode: str = 'filtered_preserve',
    include_sentences: bool = True,
) -> BookExtraction:
    """Extract both views by default. Paragraph runs can skip sentence splitting."""

    if granularity not in {'sentence', 'paragraph'}:
        raise ValueError(f'Unsupported granularity: {granularity}')

    source_path = ''
    if isinstance(source, (str, Path)):
        source_path = str(Path(source))
        book = load_epub(source)
    else:
        book = source

    inventory, _ = _extract_inventory(
        book, language=language, granularity=granularity, extract_mode=extract_mode,
        include_sentences=include_sentences,
    )
    inventory.source_path = source_path
    return inventory


def _extract_inventory(
    book: epub.EpubBook, *, language: str, granularity: str, extract_mode: str,
    include_sentences: bool,
) -> tuple[BookExtraction, list[ExtractedChapter]]:
    """Share the same units between chapter matching and coverage checks."""
    if not include_sentences and granularity != 'paragraph':
        raise ValueError('Skipping sentence extraction requires paragraph granularity')
    paragraphs: list[Segment] = []
    chapters = _extract_chapters(
        book, extract_mode=extract_mode,
        splitter=SentenceSplitter(language=language) if include_sentences else None,
        paragraphs_out=paragraphs if include_sentences else None,
    )
    if not include_sentences:
        paragraphs = [s for ch in chapters for s in ch.segments]
    infos = _build_chapter_infos(chapters, paragraphs, include_sentences)
    # Navigation and empty spine documents can create gaps in the dense chapter list.
    by_spine = {ch.spine_idx: ch for ch in infos}

    def record(segment: Segment, level: str) -> SegmentRecord:
        chapter = by_spine[segment.chapter_idx]
        return SegmentRecord(segment, chapter.chapter_id, chapter.title or chapter.label, level)

    return BookExtraction(
        language=language,
        extract_mode=extract_mode,
        default_granularity=granularity,
        chapters=infos,
        sentence_segments=[record(s, 'sentence') for ch in chapters for s in ch.segments]
        if include_sentences else [],
        paragraph_segments=[record(s, 'paragraph') for s in paragraphs],
    ), chapters


def save_extraction_json(extraction: BookExtraction, path: str | Path) -> Path:
    """Write single-book extraction JSON to disk."""

    return save_extraction_result(extraction, path)


def load_extraction_json(path: str | Path) -> BookExtraction:
    """Load single-book extraction JSON from disk."""

    return load_extraction_result(path)


def list_chapters(extraction: BookExtraction) -> list[ChapterInfo]:
    """Return inferred chapters in order."""

    return list(extraction.chapters)


def get_chapter_records(
    extraction: BookExtraction,
    chapter_ref: str | int,
    *,
    granularity: str | None = None,
    include_retained: bool = True,
    limit: int | None = None,
    offset: int = 0,
) -> list[SegmentRecord]:
    """Return ordered sentence or paragraph records for one chapter."""

    if offset < 0:
        raise ValueError('offset must be non-negative')
    if limit is not None and limit < 0:
        raise ValueError('limit must be non-negative')

    chapter = _resolve_chapter(extraction, chapter_ref)
    records = _records_for_granularity(extraction, granularity)
    items = [
        record
        for record in records
        if record.chapter_id == chapter.chapter_id
        and (include_retained or record.segment.alignment_role == 'align')
    ]
    items.sort(key=_segment_record_sort_key)
    if offset:
        items = items[offset:]
    if limit is not None:
        items = items[:limit]
    return items


def get_chapter_count(
    extraction: BookExtraction,
    chapter_ref: str | int,
    *,
    granularity: str | None = None,
    include_retained: bool = True,
) -> int:
    """Return record count for one chapter."""

    return len(
        get_chapter_records(
            extraction,
            chapter_ref,
            granularity=granularity,
            include_retained=include_retained,
        )
    )


def _build_chapter_infos(
    extracted: list[ExtractedChapter], paragraphs: list[Segment], include_sentences: bool,
) -> list[ChapterInfo]:
    structural_paratext = _structural_paratext_indexes(extracted)
    paragraph_counts = Counter(s.chapter_idx for s in paragraphs)
    paragraph_alignment_counts = Counter(s.chapter_idx for s in paragraphs if s.alignment_role == 'align')
    chapter_ids = _generate_chapter_ids(extracted)

    chapters: list[ChapterInfo] = []
    for chapter_idx, chapter in enumerate(extracted):
        label = _chapter_label(chapter)
        chapter_id = chapter_ids[chapter_idx]
        chapters.append(
            ChapterInfo(
                chapter_id=chapter_id,
                chapter_idx=chapter_idx,
                spine_idx=chapter.spine_idx,
                title=(getattr(chapter.doc, 'title', '') or label).strip(),
                document_title=(getattr(chapter.doc, 'title', '') or '').strip(),
                label=label,
                is_paratext=_is_structured_paratext(
                    chapter,
                    chapter_idx=chapter_idx,
                    structural_paratext_indexes=structural_paratext,
                ),
                sentence_count=len(chapter.segments) if include_sentences else 0,
                paragraph_count=paragraph_counts.get(chapter.spine_idx, 0),
                alignment_sentence_count=len(chapter.alignment_segments) if include_sentences else 0,
                alignment_paragraph_count=paragraph_alignment_counts.get(chapter.spine_idx, 0),
            )
        )
    return chapters


def _resolve_chapter(extraction: BookExtraction, chapter_ref: str | int) -> ChapterInfo:
    if isinstance(chapter_ref, str):
        for chapter in extraction.chapters:
            if chapter.chapter_id == chapter_ref:
                return chapter
        raise KeyError(f'Unknown chapter_id: {chapter_ref}')

    for chapter in extraction.chapters:
        if chapter.chapter_idx == chapter_ref:
            return chapter
    for chapter in extraction.chapters:
        if chapter.spine_idx == chapter_ref:
            return chapter
    raise KeyError(f'Unknown chapter reference: {chapter_ref}')


def _records_for_granularity(extraction: BookExtraction, granularity: str | None) -> list[SegmentRecord]:
    resolved = granularity or extraction.default_granularity
    if resolved == 'sentence':
        return extraction.sentence_segments
    if resolved == 'paragraph':
        return extraction.paragraph_segments
    raise ValueError(f'Unsupported granularity: {resolved}')


def _segment_record_sort_key(record: SegmentRecord) -> tuple[int, int, int]:
    return (
        record.segment.chapter_idx,
        record.segment.paragraph_idx,
        -1 if record.segment.sentence_idx is None else record.segment.sentence_idx,
    )


def _generate_chapter_ids(sentence_chapters) -> dict[int, str]:
    chapter_ids: dict[int, str] = {}
    seen: Counter[str] = Counter()
    used = set()
    for chapter_idx, chapter in enumerate(sentence_chapters):
        # The CLI may infer a display label from a short first sentence.
        # IDs must survive different splitter and heading-filter settings.
        label = (getattr(chapter.doc, 'title', '') or '').strip() or chapter.doc.get_name()
        slug = _slugify_chapter_label(label) or f'spine-{chapter.spine_idx:04d}'
        name = slug
        while name in used:
            seen[slug] += 1
            name = f'{slug}-{seen[slug] + 1}'
        used.add(name)
        chapter_ids[chapter_idx] = name
    return chapter_ids


def _slugify_chapter_label(label: str) -> str:
    normalized = _NON_WORD_RE.sub('-', label.strip().casefold()).strip('-')
    return normalized
