"""Compatibility facade for the standalone Skill's original chapter suggestions."""

from chapters import ChapterMatch, ExtractedChapter, extract_sentence_chapters
from chapters import match_extracted_chapters as _match


def match_extracted_chapters(
    source_chapters: list[ExtractedChapter],
    target_chapters: list[ExtractedChapter],
    *,
    chapter_match_mode: str = "raw",
) -> list[ChapterMatch]:
    if chapter_match_mode != "raw":
        raise ValueError("Legacy suggestions only support raw mode. Use plan.py for structured matching.")
    return _match(source_chapters, target_chapters, chapter_match_mode="skill_legacy")


def _is_structured_paratext(chapter, *, chapter_idx, structural_paratext_indexes):
    return chapter_idx in structural_paratext_indexes


def _chapter_label(chapter):
    return (getattr(chapter.doc, "title", "") or "").strip() or chapter.doc.get_name()


def _structural_paratext_indexes(chapters):
    return set()
