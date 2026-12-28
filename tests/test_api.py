"""Engineering API tests."""

from pathlib import Path

from ebooklib import epub
import pytest

from bookalign import (
    extract_book,
    get_chapter_count,
    get_chapter_records,
    list_chapters,
    load_epub,
    load_extraction_json,
    save_extraction_json,
)


def _book(title: str, language: str, chapters: list[tuple[str, str]]) -> epub.EpubBook:
    book = epub.EpubBook()
    book.set_identifier(title)
    book.set_title(title)
    book.set_language(language)

    docs = []
    for idx, (chapter_title, body) in enumerate(chapters, start=1):
        chapter = epub.EpubHtml(
            title=chapter_title,
            file_name=f'chapter{idx}.xhtml',
            lang=language,
        )
        chapter.set_content(body)
        book.add_item(chapter)
        docs.append(chapter)

    book.spine = docs
    book.toc = tuple(docs)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    return book


def test_extract_book_exposes_chapter_metadata_and_dual_granularity():
    book = _book(
        'Target',
        'zh',
        [
            (
                '目录',
                '<nav class="toc"><ol><li><a href="#c1">第一章</a></li></ol></nav>'
                '<p>正文<a class="noteref" href="#note-1">1</a>。</p>'
                '<div class="annotation" id="footnote-1"><p id="note-1">注释正文。</p></div>',
            ),
            ('第一章', '<p>甲。</p><p>乙。</p>'),
        ],
    )

    extraction = extract_book(book, language='zh')
    chapters = list_chapters(extraction)

    assert [chapter.chapter_id for chapter in chapters] == ['目录', '第一章']
    assert chapters[0].is_paratext is True
    assert chapters[0].sentence_count == 3
    assert chapters[0].paragraph_count == 3
    assert chapters[0].alignment_sentence_count == 1
    assert chapters[0].alignment_paragraph_count == 1
    assert extraction.default_granularity == 'sentence'
    assert extraction.sentence_segments[0].granularity == 'sentence'
    assert extraction.paragraph_segments[0].granularity == 'paragraph'
    assert extraction.paragraph_segments[0].segment.sentence_idx is None


def test_dual_view_parses_each_spine_document_once_and_can_omit_sentence_work(monkeypatch):
    from bookalign.epub import extractor
    from bookalign.epub.sentence_splitter import SentenceSplitter
    from bookalign.slices import inventory_id

    book = _book("S", "ja", [("上", "<p>猫。<i>犬。</i></p>"), ("下", "<p>空。</p>")])
    parse = extractor.parse_item_xml
    calls = []

    def counted(doc):
        calls.append(doc.get_name())
        return parse(doc)

    monkeypatch.setattr(extractor, "parse_item_xml", counted)
    both = extract_book(book, language="ja", granularity="paragraph")
    assert calls == ["chapter1.xhtml", "chapter2.xhtml"]
    assert [r.segment.text for r in both.sentence_segments] == ["猫。", "犬。", "空。"]
    monkeypatch.setattr(SentenceSplitter, "split", lambda *_: pytest.fail("Unexpected sentence splitting"))
    fast = extract_book(book, language="ja", granularity="paragraph", include_sentences=False)
    assert not fast.sentence_segments and not any(c.sentence_count for c in fast.chapters)
    assert inventory_id(fast) == inventory_id(both)
    assert fast.paragraph_segments == both.paragraph_segments
    with pytest.raises(ValueError, match="requires paragraph"):
        extract_book(book, language="ja", include_sentences=False)


def test_extract_book_assigns_unique_chapter_ids_for_duplicate_titles():
    book = _book(
        'Dup',
        'zh',
        [
            ('第一章', '<p>甲。</p>'),
            ('第一章', '<p>乙。</p>'),
        ],
    )

    extraction = extract_book(book, language='zh')

    assert [chapter.chapter_id for chapter in extraction.chapters] == ['第一章', '第一章-2']


def test_nav_spine_gap_keeps_paragraphs_and_sentences_in_same_chapter():
    book = _book('Gap', 'zh', [('甲', '<p>甲。</p>'), ('乙', '<p>乙。</p>')])
    book.spine.insert(0, book.get_item_with_id('nav'))
    extraction = extract_book(book, language='zh')
    assert [ch.spine_idx for ch in extraction.chapters] == [1, 2]
    for records in (extraction.paragraph_segments, extraction.sentence_segments):
        assert [(r.chapter_id, r.segment.chapter_idx) for r in records] == [('甲', 1), ('乙', 2)]


def test_chapter_ids_do_not_depend_on_opening_sentence_or_collide_with_suffixes():
    book = _book('Labels', 'zh', [('', '<p>甲。</p>'), ('A', '<p>乙。</p>'),
                                  ('A', '<p>丙。</p>'), ('A-2', '<p>丁。</p>')])
    ids = [c.chapter_id for c in extract_book(book, language='zh').chapters]
    assert ids == ['chapter1-xhtml', 'a', 'a-2', 'a-2-2']


def test_get_chapter_records_defaults_to_all_segments_and_supports_filters():
    book = _book(
        'Target',
        'zh',
        [
            (
                '目录',
                '<nav class="toc"><ol><li><a href="#c1">第一章</a></li></ol></nav>'
                '<p>正文<a class="noteref" href="#note-1">1</a>。</p>'
                '<div class="annotation" id="footnote-1"><p id="note-1">注释正文。</p></div>',
            ),
        ],
    )

    extraction = extract_book(book, language='zh')

    all_sentence_records = get_chapter_records(extraction, '目录')
    align_sentence_records = get_chapter_records(extraction, '目录', include_retained=False)
    paragraph_records = get_chapter_records(extraction, '目录', granularity='paragraph', limit=2, offset=1)

    assert [record.segment.text for record in all_sentence_records] == ['第一章', '正文1。', '注释正文。']
    assert [record.segment.text for record in align_sentence_records] == ['正文1。']
    assert [record.segment.text for record in paragraph_records] == ['正文1。', '注释正文。']
    assert get_chapter_count(extraction, '目录') == 3
    assert get_chapter_count(extraction, '目录', include_retained=False) == 1
    assert get_chapter_count(extraction, '目录', granularity='paragraph') == 3


def test_extraction_json_round_trip_preserves_records(tmp_path: Path):
    book = _book(
        'Target',
        'zh',
        [
            ('第一章', '<p>甲。</p><p>乙。</p>'),
            ('第二章', '<p>丙。</p>'),
        ],
    )
    extraction = extract_book(book, language='zh', granularity='paragraph')

    path = tmp_path / 'extraction.json'
    save_extraction_json(extraction, path)
    restored = load_extraction_json(path)

    assert restored == extraction


def test_extract_book_reads_epub_path(tmp_path: Path):
    book = _book(
        'PathBook',
        'zh',
        [('第一章', '<p>甲。</p>')],
    )
    path = tmp_path / 'path-book.epub'
    epub.write_epub(str(path), book)

    loaded = load_epub(path)
    extraction = extract_book(path, language='zh')

    assert loaded.get_metadata('DC', 'title')[0][0] == 'PathBook'
    assert extraction.source_path == str(path)
    assert [record.segment.text for record in get_chapter_records(extraction, 0)] == ['甲。']
