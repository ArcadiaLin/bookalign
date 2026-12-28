"""builder tests."""

from pathlib import Path
from zipfile import ZipFile

from ebooklib import epub

from bookalign.epub.builder import (
    build_bilingual_epub,
    build_bilingual_epub_on_source_layout,
)
from bookalign.epub.extractor import extract_segments
from bookalign.epub.reader import get_spine_documents, read_epub
from bookalign.epub.sentence_splitter import SentenceSplitter
from bookalign.models.types import AlignedPair, AlignmentResult, JumpFragment, Segment


def _book(title: str, language: str, chapter_title: str, body: str) -> epub.EpubBook:
    book = epub.EpubBook()
    book.set_identifier(title)
    book.set_title(title)
    book.set_language(language)

    chapter = epub.EpubHtml(
        title=chapter_title,
        file_name='chapter1.xhtml',
        lang=language,
    )
    chapter.set_content(body)
    book.add_item(chapter)
    book.spine = [chapter]
    book.toc = (chapter,)
    return book


def _segment(text: str, *, chapter_idx: int = 0, paragraph_idx: int = 0, sentence_idx: int = 0) -> Segment:
    return Segment(
        text=text,
        cfi='epubcfi(/6/2)',
        chapter_idx=chapter_idx,
        paragraph_idx=paragraph_idx,
        sentence_idx=sentence_idx,
        paragraph_cfi='epubcfi(/6/2)',
    )


def _segment_with_jump(
    text: str,
    *,
    href: str = '',
    anchor_id: str = '',
    raw_html: str = '',
    is_note_like: bool = False,
    chapter_idx: int = 0,
    paragraph_idx: int = 0,
    sentence_idx: int = 0,
) -> Segment:
    fragments = []
    if href:
        fragments.append(JumpFragment(kind='href', text='1', start=max(0, len(text) - 1), end=len(text), href=href))
    if anchor_id:
        fragments.append(JumpFragment(kind='id', anchor_id=anchor_id))
    return Segment(
        text=text,
        cfi='epubcfi(/6/2)',
        chapter_idx=chapter_idx,
        paragraph_idx=paragraph_idx,
        sentence_idx=sentence_idx,
        paragraph_cfi='epubcfi(/6/2)',
        raw_html=raw_html,
        has_jump_markup=bool(fragments),
        is_note_like=is_note_like,
        jump_fragments=fragments,
    )


def test_build_bilingual_epub_writes_sentence_level_output(tmp_path: Path):
    source_book = _book('Chinese Source', 'zh', '第一章', '<p>甲。乙。</p>')
    target_book = _book('Japanese Target', 'ja', '第一章', '<p>あ。い。</p>')
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[_segment('甲。', paragraph_idx=0, sentence_idx=0)],
                target=[_segment('あ。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
            AlignedPair(
                source=[_segment('乙。', paragraph_idx=0, sentence_idx=1)],
                target=[_segment('い。', paragraph_idx=0, sentence_idx=1)],
                score=1.0,
            ),
        ],
        source_lang='zh',
        target_lang='ja',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned.epub'
    build_bilingual_epub(alignment, source_book, target_book, output_path)

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    assert len(docs) == 1

    content = docs[0][1].get_content().decode('utf-8')
    assert 'source-sentence' in content
    assert 'target-sentence' in content
    assert '甲。' in content
    assert 'あ。' in content
    assert '乙。' in content
    assert 'い。' in content


def test_build_bilingual_epub_keeps_target_only_pairs(tmp_path: Path):
    source_book = _book('Chinese Source', 'zh', '第一章', '<p>甲。</p>')
    target_book = _book('Japanese Target', 'ja', '第一章', '<p>あ。</p><p>補句。</p>')
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[_segment('甲。', paragraph_idx=0, sentence_idx=0)],
                target=[_segment('あ。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
            AlignedPair(
                source=[],
                target=[_segment('補句。', paragraph_idx=1, sentence_idx=0)],
                score=0.6,
            ),
        ],
        source_lang='zh',
        target_lang='ja',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-target-only.epub'
    build_bilingual_epub(alignment, source_book, target_book, output_path)

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    assert len(docs) == 1

    content = docs[0][1].get_content().decode('utf-8')
    assert '補句。' in content
    assert '[原文缺失]' in content


def test_build_bilingual_epub_uses_stable_fallback_chapter_titles(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '', '<p>甲。</p>')
    target_book = _book('Chinese Target', 'zh', '', '<p>乙。</p>')
    source_doc = source_book.spine[0]
    target_doc = target_book.spine[0]
    source_doc.file_name = 'xhtml/0004.xhtml'
    target_doc.file_name = 'Text/chapter01.xhtml'

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[_segment('甲。', paragraph_idx=0, sentence_idx=0)],
                target=[_segment('乙。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-fallback-title.epub'
    build_bilingual_epub(alignment, source_book, target_book, output_path)

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    content = docs[0][1].get_content().decode('utf-8')
    assert '<h1>Chapter 1</h1>' in content


def test_build_bilingual_epub_on_source_layout_injects_translation_blocks(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<div class="chapter"><p><strong>甲。</strong>乙。</p></div>',
    )
    target_book = _book('English Target', 'en', 'Chapter 1', '<p>A. B.</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('A.', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
            AlignedPair(
                source=[source_segments[1]],
                target=[_segment('B.', paragraph_idx=0, sentence_idx=1)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='en',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-source-layout.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    assert docs[0][1].get_name() == 'chapter1.xhtml'

    content = docs[0][1].get_content().decode('utf-8')
    assert '<strong>甲。</strong>乙。' in content
    assert 'bookalign-translation-block' not in content
    assert 'data-bookalign-anchor-cfi' not in content
    assert 'A. B.' in content
    assert '<p>A. B.</p>' in content
    assert '<p><br/></p>' in content


def test_inline_writeback_keeps_neighboring_plain_text_dialogue_paragraphs(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<div><p>「甲」</p><p>「乙」</p><p>「丙」</p><p>「丁」</p></div>',
    )
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>甲译。乙译。丙译。丁译。</p>')
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(source=[source_segments[0]], target=[_segment('甲译。', paragraph_idx=0, sentence_idx=0)], score=1.0),
            AlignedPair(source=[source_segments[1]], target=[_segment('乙译。', paragraph_idx=1, sentence_idx=0)], score=1.0),
            AlignedPair(source=[source_segments[2]], target=[_segment('丙译。', paragraph_idx=2, sentence_idx=0)], score=1.0),
            AlignedPair(source=[source_segments[3]], target=[_segment('丁译。', paragraph_idx=3, sentence_idx=0)], score=1.0),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-inline-dialogue.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        writeback_mode='inline',
    )

    built = read_epub(output_path)
    content = get_spine_documents(built)[0][1].get_content().decode('utf-8')
    assert '「甲」<br/>甲译。' in content
    assert '「乙」<br/>乙译。' in content
    assert '「丙」<br/>丙译。' in content
    assert '「丁」<br/>丁译。' in content


def test_build_bilingual_epub_on_source_layout_preserves_toc_titles_and_horizontal_css(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '',
        '<div class="main"><p>甲。</p></div>',
    )
    chapter = source_book.spine[0]
    chapter.title = ''
    chapter.file_name = 'xhtml/0004.xhtml'
    chapter.set_content(
        """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <head>
            <meta charset="UTF-8"/>
            <title>原始标题</title>
            <link rel="stylesheet" type="text/css" href="../style/book-style.css"/>
          </head>
          <body><div class="main"><p>甲。</p></div></body>
        </html>""".encode('utf-8')
    )
    source_book.toc = [epub.Link('xhtml/0004.xhtml', '第　一　章', 'toc1')]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    target_book = _book('Chinese Target', 'zh', '第一章', '<p>乙。</p>')
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('译文。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-source-layout-nav.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
    )

    built = read_epub(output_path)
    assert built.toc
    assert built.direction == 'ltr'
    first_entry = built.toc[0]
    assert getattr(first_entry, 'title', '') == '第　一　章'

    content = get_spine_documents(built)[0][1].get_content().decode('utf-8')
    assert '<p>译文。</p>' in content

    css_items = [
        item for item in built.get_items()
        if getattr(item, 'file_name', '') == 'styles/bookalign-source-layout.css'
    ]
    assert css_items
    css = css_items[0].get_content().decode('utf-8')
    assert 'writing-mode: horizontal-tb' in css
    assert 'text-align: left' in css

    with ZipFile(output_path) as archive:
        raw = archive.read('EPUB/xhtml/0004.xhtml').decode('utf-8')
    assert '../style/book-style.css' in raw
    assert '../styles/bookalign-source-layout.css' in raw
    assert '<p>译文。</p>\n' in raw


def test_build_bilingual_epub_on_source_layout_can_emit_translation_metadata(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<div class="chapter"><p>甲。</p></div>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>译文。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('译文。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-source-layout-metadata.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        emit_translation_metadata=True,
    )

    content = get_spine_documents(read_epub(output_path))[0][1].get_content().decode('utf-8')
    assert 'bookalign-translation-block' in content
    assert 'data-bookalign-anchor-cfi' in content


def test_build_bilingual_epub_on_source_layout_inline_rewrites_source_block(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<p><ruby>甲<rt>こう</rt></ruby>乙。</p><p><strong>丙。</strong></p>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>译一。译二。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('译一。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
            AlignedPair(
                source=[source_segments[1]],
                target=[_segment('译二。', paragraph_idx=0, sentence_idx=1)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-source-layout-inline.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        writeback_mode='inline',
    )

    built = read_epub(output_path)
    assert built.direction == 'ltr'
    content = get_spine_documents(built)[0][1].get_content().decode('utf-8')
    assert 'bookalign-translation-block' not in content
    assert '<ruby>甲<rt>こう</rt></ruby>乙。' in content
    assert '<strong>丙。</strong>' in content
    assert '译一。' in content
    assert '译二。' in content
    assert content.count('<p><br/></p>') == 2

    with ZipFile(output_path) as archive:
        raw = archive.read('EPUB/chapter1.xhtml').decode('utf-8')
    assert '<br/>' in raw
    assert '译一。' in raw
    assert '译二。' in raw


def test_inline_writeback_reuses_trimmed_runtime_coordinates(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<p>　甲。乙。</p>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>译一。译二。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('译一。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
            AlignedPair(
                source=[source_segments[1]],
                target=[_segment('译二。', paragraph_idx=0, sentence_idx=1)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-inline-trimmed.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        writeback_mode='inline',
    )

    with ZipFile(output_path) as archive:
        raw = archive.read('EPUB/chapter1.xhtml').decode('utf-8').replace('\n', '')
    assert '甲。<br/>译一。<br/>乙。<br/>译二。' in raw


def test_source_layout_normalizes_vertical_punctuation_for_horizontal_chinese_output(tmp_path: Path):
    def make_fixture() -> tuple[epub.EpubBook, epub.EpubBook, AlignmentResult]:
        source_book = _book(
            'Japanese Source',
            'ja',
            '第一章',
            '<p>甲。</p>',
        )
        target_book = _book('Chinese Target', 'zh', '第一章', '<p>︽告白︾﹁真的嗎﹂︿上卷﹀</p>')
        chapter = get_spine_documents(source_book)[0][1]
        source_segments = extract_segments(
            source_book,
            chapter,
            chapter_idx=0,
            splitter=SentenceSplitter(language='ja'),
        )
        alignment = AlignmentResult(
            pairs=[
                AlignedPair(
                    source=[source_segments[0]],
                    target=[_segment('︽告白︾﹁真的嗎﹂︿上卷﹀', paragraph_idx=0, sentence_idx=0)],
                    score=1.0,
                ),
            ],
            source_lang='ja',
            target_lang='zh',
            granularity='sentence',
        )
        return source_book, target_book, alignment

    source_book, target_book, alignment = make_fixture()
    paragraph_output = tmp_path / 'aligned-vertical-punct-paragraph.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        paragraph_output,
        writeback_mode='paragraph',
    )
    paragraph_content = get_spine_documents(read_epub(paragraph_output))[0][1].get_content().decode('utf-8')
    assert '《告白》「真的嗎」〈上卷〉' in paragraph_content

    source_book, target_book, alignment = make_fixture()
    inline_output = tmp_path / 'aligned-vertical-punct-inline.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        inline_output,
        writeback_mode='inline',
    )
    inline_content = get_spine_documents(read_epub(inline_output))[0][1].get_content().decode('utf-8')
    assert '《告白》「真的嗎」〈上卷〉' in inline_content


def test_source_layout_can_disable_vertical_punctuation_normalization(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<p>甲。</p>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>︽告白︾</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('︽告白︾', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-vertical-punct-disabled.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        normalize_vertical_punctuation=False,
    )

    content = get_spine_documents(read_epub(output_path))[0][1].get_content().decode('utf-8')
    assert '︽告白︾' in content


def test_filtered_preserve_creates_retained_appendix_and_rewrites_note_links(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book(
        'Chinese Target',
        'zh',
        '第一章',
        '<p><span id="note-1-backlink"><a href="#note-1">1</a></span>正文。</p>'
        '<aside epub:type="footnote"><p id="note-1"><a href="#note-1-backlink">1</a>注释︵一︶。</p></aside>',
    )
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment_with_jump('正文1', href='#note-1', anchor_id='note-1-backlink', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
        extract_mode='filtered_preserve',
        retained_target_segments=[
            Segment(
                text='注释︵一︶。',
                cfi='epubcfi(/6/4)',
                chapter_idx=0,
                paragraph_idx=1,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/4)',
                raw_html='<p id="note-1"><a href="#note-1-backlink">1</a>注释︵一︶。</p>',
                has_jump_markup=True,
                is_note_like=True,
                alignment_role='retain',
                paratext_kind='note_body',
                filter_reason='note_block',
                jump_fragments=[
                    JumpFragment(kind='href', text='1', start=0, end=1, href='#note-1-backlink'),
                    JumpFragment(kind='id', anchor_id='note-1'),
                ],
            )
        ],
    )

    output_path = tmp_path / 'aligned-filtered-preserve.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        extract_mode='filtered_preserve',
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    assert len(docs) == 2

    chapter_content = docs[0][1].get_content().decode('utf-8')
    appendix_content = docs[1][1].get_content().decode('utf-8')
    assert 'xhtml/bookalign-note-target.xhtml#bookalign-note-0001' in chapter_content
    assert 'id="bookalign-note-ref-0001"' in chapter_content
    assert 'href="xhtml/bookalign-note-target.xhtml#bookalign-note-0001"' in chapter_content
    assert '译注附录' in appendix_content
    assert 'id="bookalign-note-0001"' in appendix_content
    assert 'href="../chapter1.xhtml#bookalign-note-ref-0001"' in appendix_content
    assert '注释（一）。' in appendix_content


def test_filtered_preserve_splits_note_and_extra_retained_documents(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book(
        'Chinese Target',
        'zh',
        '第一章',
        '<p><a class="duokan-footnote" href="#fn1" id="fnref1">1</a>正文。</p>'
        '<aside epub:type="footnote"><p id="fn1"><a href="#fnref1">1</a>注释正文。</p></aside>',
    )
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[
                    _segment_with_jump(
                        '正文。',
                        href='#fn1',
                        anchor_id='fnref1',
                        raw_html=(
                            '<p>正文'
                            '<a class="duokan-footnote" style="text-decoration: none!important" '
                            'href="../Text/chapter01.xhtml#fn1" id="fnref1">'
                            '<img alt="" src="../Images/note.png"/></a>。</p>'
                        ),
                        paragraph_idx=0,
                        sentence_idx=0,
                    )
                ],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
        extract_mode='filtered_preserve',
        retained_target_segments=[
            Segment(
                text='1注释正文。',
                cfi='epubcfi(/6/4)',
                chapter_idx=0,
                paragraph_idx=1,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/4)',
                raw_html='<p id="fn1"><a href="../Text/chapter01.xhtml#fnref1">1</a>注释正文。</p>',
                has_jump_markup=True,
                is_note_like=True,
                alignment_role='retain',
                paratext_kind='note_body',
                filter_reason='note_block',
                jump_fragments=[
                    JumpFragment(kind='href', text='1', start=0, end=1, href='#fnref1'),
                    JumpFragment(kind='id', anchor_id='fn1'),
                ],
            ),
            Segment(
                text='这是译后记。',
                cfi='epubcfi(/6/6)',
                chapter_idx=99,
                paragraph_idx=0,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/6)',
                raw_html='<p>这是译后记。</p>',
                alignment_role='retain',
                paratext_kind='backmatter',
                filter_reason='unmatched_target_chapter',
            ),
        ],
    )

    output_path = tmp_path / 'aligned-filtered-preserve-split.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        extract_mode='filtered_preserve',
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    assert len(docs) == 3

    chapter_content = docs[0][1].get_content().decode('utf-8')
    note_appendix_content = docs[1][1].get_content().decode('utf-8')
    extra_appendix_content = docs[2][1].get_content().decode('utf-8')
    assert 'id="bookalign-note-ref-0001"' in chapter_content
    assert 'duokan-footnote' in chapter_content
    assert 'href="xhtml/bookalign-note-target.xhtml#bookalign-note-0001"' in chapter_content
    assert 'bookalign-note-ref-marker' in chapter_content
    assert '>注</a>' in chapter_content
    assert 'note.png' not in chapter_content
    assert '译注附录' in note_appendix_content
    assert '注释正文。' in note_appendix_content
    assert 'href="../chapter1.xhtml#bookalign-note-ref-0001"' in note_appendix_content
    assert '未对齐译文附录' in extra_appendix_content
    assert '这是译后记。' in extra_appendix_content
    assert '这是译后记。' not in note_appendix_content


def test_filtered_preserve_recovers_span_wrapped_note_reference(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book(
        'Chinese Target',
        'zh',
        '第一章',
        '<p>正文<span id="footnote-007-backlink"><a class="_idFootnoteLink" href="notes.xhtml#footnote-007">1</a></span>续文。</p>'
        '<aside epub:type="footnote"><p id="footnote-007"><a href="#footnote-007-backlink">1</a>注释正文。</p></aside>',
    )
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[
                    Segment(
                        text='正文。',
                        cfi='epubcfi(/6/2)',
                        chapter_idx=0,
                        paragraph_idx=0,
                        sentence_idx=0,
                        paragraph_cfi='epubcfi(/6/2)',
                        raw_html=(
                            '<p>正文'
                            '<span id="footnote-007-backlink">'
                            '<a class="_idFootnoteLink" href="notes.xhtml#footnote-007">1</a>'
                            '</span>续文。</p>'
                        ),
                        has_jump_markup=True,
                        jump_fragments=[
                            JumpFragment(kind='id', anchor_id='footnote-007-backlink'),
                        ],
                    )
                ],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
        extract_mode='filtered_preserve',
        retained_target_segments=[
            Segment(
                text='1注释正文。',
                cfi='epubcfi(/6/4)',
                chapter_idx=0,
                paragraph_idx=1,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/4)',
                raw_html='<p id="footnote-007"><a href="#footnote-007-backlink">1</a>注释正文。</p>',
                has_jump_markup=True,
                is_note_like=True,
                alignment_role='retain',
                paratext_kind='note_body',
                filter_reason='note_block',
                jump_fragments=[
                    JumpFragment(kind='href', text='1', start=0, end=1, href='#footnote-007-backlink'),
                    JumpFragment(kind='id', anchor_id='footnote-007'),
                ],
            )
        ],
    )

    output_path = tmp_path / 'aligned-filtered-preserve-span-ref.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        extract_mode='filtered_preserve',
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    chapter_content = docs[0][1].get_content().decode('utf-8')
    note_appendix_content = docs[1][1].get_content().decode('utf-8')
    assert '<a id="bookalign-note-ref-0001"/>' not in chapter_content
    assert 'id="bookalign-note-ref-0001"' in chapter_content
    assert 'href="xhtml/bookalign-note-target.xhtml#bookalign-note-0001"' in chapter_content
    assert 'class="_idFootnoteLink"' in chapter_content
    assert 'bookalign-note-ref-marker' not in chapter_content
    assert 'href="../chapter1.xhtml#bookalign-note-ref-0001"' in note_appendix_content


def test_filtered_preserve_infers_note_anchor_from_backlink_only_segment(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book(
        'Chinese Target',
        'zh',
        '第一章',
        '<p>正文<span id="footnote-006-backlink"><a class="_idFootnoteLink" href="notes.xhtml#footnote-006">2</a></span>续文。</p>'
        '<div id="footnote-006" epub:type="footnote"><p><a class="_idFootnoteAnchor" href="notes.xhtml#footnote-006-backlink">2</a>国民服注释。</p></div>',
    )
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[
                    Segment(
                        text='正文。',
                        cfi='epubcfi(/6/2)',
                        chapter_idx=0,
                        paragraph_idx=0,
                        sentence_idx=0,
                        paragraph_cfi='epubcfi(/6/2)',
                        raw_html=(
                            '<p>正文'
                            '<span id="footnote-006-backlink">'
                            '<a class="_idFootnoteLink" href="notes.xhtml#footnote-006">2</a>'
                            '</span>续文。</p>'
                        ),
                        has_jump_markup=True,
                        jump_fragments=[
                            JumpFragment(kind='href', text='2', start=2, end=3, href='notes.xhtml#footnote-006'),
                            JumpFragment(kind='id', anchor_id='footnote-006-backlink'),
                        ],
                    )
                ],
                score=1.0,
            ),
            AlignedPair(
                source=[],
                target=[
                    Segment(
                        text='国民服注释。',
                        cfi='epubcfi(/6/4)',
                        chapter_idx=0,
                        paragraph_idx=1,
                        sentence_idx=0,
                        paragraph_cfi='epubcfi(/6/4)',
                        raw_html='<p><a class="_idFootnoteAnchor" href="notes.xhtml#footnote-006-backlink">2</a>国民服注释。</p>',
                        has_jump_markup=True,
                        is_note_like=True,
                        jump_fragments=[
                            JumpFragment(kind='href', text='2', start=0, end=1, href='notes.xhtml#footnote-006-backlink'),
                        ],
                    )
                ],
                score=0.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
        extract_mode='filtered_preserve',
    )

    output_path = tmp_path / 'aligned-filtered-preserve-infer-note-anchor.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        extract_mode='filtered_preserve',
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    chapter_content = docs[0][1].get_content().decode('utf-8')
    note_appendix_content = docs[1][1].get_content().decode('utf-8')
    assert 'href="xhtml/bookalign-note-target.xhtml#bookalign-note-0001"' in chapter_content
    assert 'id="bookalign-note-ref-0001"' in chapter_content
    assert 'id="bookalign-note-0001"' in note_appendix_content
    assert '国民服注释。' in note_appendix_content
    assert 'href="../chapter1.xhtml#bookalign-note-ref-0001"' in note_appendix_content


def test_filtered_preserve_rewrites_full_path_note_links_inside_retained_blocks(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>乙。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('乙。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
        extract_mode='filtered_preserve',
        retained_target_segments=[
            Segment(
                text='目录内脚注引用。',
                cfi='epubcfi(/6/4)',
                chapter_idx=0,
                paragraph_idx=1,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/4)',
                raw_html=(
                    '<p>目录内脚注'
                    '<a class="duokan-footnote" style="text-decoration: none!important" '
                    'href="../Text/chapter01.xhtml#fn4" id="fnref4"><img alt="" src="../Images/note.png"/></a>'
                    '引用。</p>'
                ),
                has_jump_markup=True,
                is_note_like=True,
                alignment_role='retain',
                paratext_kind='toc',
                filter_reason='navigation_block',
                jump_fragments=[JumpFragment(kind='id', anchor_id='fnref4')],
            ),
            Segment(
                text='✑ 注释正文。',
                cfi='epubcfi(/6/6)',
                chapter_idx=0,
                paragraph_idx=2,
                sentence_idx=0,
                paragraph_cfi='epubcfi(/6/6)',
                raw_html='<li id="fn4"><a href="../Text/chapter01.xhtml#fnref4">✑</a> 注释正文。</li>',
                has_jump_markup=True,
                is_note_like=True,
                alignment_role='retain',
                paratext_kind='note_body',
                filter_reason='note_block',
                jump_fragments=[
                    JumpFragment(kind='href', text='✑', start=0, end=1, href='../Text/chapter01.xhtml#fnref4'),
                    JumpFragment(kind='id', anchor_id='fn4'),
                ],
            ),
        ],
    )

    output_path = tmp_path / 'aligned-filtered-preserve-retained-full-path.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
        extract_mode='filtered_preserve',
    )

    built = read_epub(output_path)
    docs = get_spine_documents(built)
    note_appendix_content = docs[1][1].get_content().decode('utf-8')
    assert 'note.png' not in note_appendix_content
    assert 'bookalign-note-ref-' in note_appendix_content
    assert 'href="#bookalign-note-' in note_appendix_content
    assert '../Text/chapter01.xhtml#fn4' not in note_appendix_content
    assert '../Text/chapter01.xhtml#fnref4' not in note_appendix_content


def test_vertical_punctuation_normalization_includes_parentheses(tmp_path: Path):
    source_book = _book('Japanese Source', 'ja', '第一章', '<p>甲。</p>')
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>乙。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0]],
                target=[_segment('︵注︶', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    output_path = tmp_path / 'aligned-parentheses.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        output_path,
    )

    content = get_spine_documents(read_epub(output_path))[0][1].get_content().decode('utf-8')
    assert '（注）' in content


def test_source_layout_anchors_cross_paragraph_pair_to_last_source_sentence(tmp_path: Path):
    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<p>前句。</p><p>后句。</p>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>合并译文。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )

    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0], source_segments[1]],
                target=[_segment('合并译文。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    paragraph_output = tmp_path / 'cross-paragraph-anchor-paragraph.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        paragraph_output,
        writeback_mode='paragraph',
    )
    paragraph_content = get_spine_documents(read_epub(paragraph_output))[0][1].get_content().decode('utf-8')
    assert '<p>前句。</p>' in paragraph_content
    assert '<p>后句。</p>' in paragraph_content
    assert paragraph_content.index('<p>后句。</p>') < paragraph_content.index('<p>合并译文。</p>')

    source_book = _book(
        'Japanese Source',
        'ja',
        '第一章',
        '<p>前句。</p><p>后句。</p>',
    )
    target_book = _book('Chinese Target', 'zh', '第一章', '<p>合并译文。</p>')
    chapter = get_spine_documents(source_book)[0][1]
    source_segments = extract_segments(
        source_book,
        chapter,
        chapter_idx=0,
        splitter=SentenceSplitter(language='ja'),
    )
    alignment = AlignmentResult(
        pairs=[
            AlignedPair(
                source=[source_segments[0], source_segments[1]],
                target=[_segment('合并译文。', paragraph_idx=0, sentence_idx=0)],
                score=1.0,
            ),
        ],
        source_lang='ja',
        target_lang='zh',
        granularity='sentence',
    )

    inline_output = tmp_path / 'cross-paragraph-anchor-inline.epub'
    build_bilingual_epub_on_source_layout(
        alignment,
        source_book,
        target_book,
        inline_output,
        writeback_mode='inline',
    )
    inline_content = get_spine_documents(read_epub(inline_output))[0][1].get_content().decode('utf-8')
    assert '<p>前句。</p>' in inline_content
    assert '后句。<br/>合并译文。' in inline_content


def test_retained_contents_resolve_forward_links_and_only_copy_referenced_local_images(tmp_path):
    from base64 import b64decode
    from urllib.parse import urljoin

    from lxml import etree

    from bookalign.epub.audit import audit_epub

    source = _book("Source", "en", "Chapter", "<p>Page one.</p>")
    # Reserve the first generated path in the source to make collisions visible.
    pixel = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    source.add_item(epub.EpubImage(uid="existing", file_name="images/bookalign-linked-image-1.png",
                                  media_type="image/png", content=pixel))
    toc = ('<p><a href="text/part.xhtml#heading">第一章</a> <a href="text/part.xhtml#map">地图</a> '
           '<a href="text/part.xhtml#map">地图</a> <a href="https://example.org/#heading">外部</a></p>')
    heading = '<p id="heading">第一章</p>'
    target = _book("Translation", "zh", "目录", toc)
    part = epub.EpubHtml(title="第一章", file_name="text/part.xhtml")
    part.set_content(heading + '<p><img id="map" src="../assets/map.png" alt="地图"/></p>'
                     '<p><img id="other" src="../assets/unused.png"/></p>')
    target.add_item(part)
    target.spine.append(part)
    for name in ("map", "unused"):
        target.add_item(epub.EpubImage(uid=name, file_name=f"assets/{name}.png", media_type="image/png", content=pixel))
    a = AlignmentResult(
        pairs=[], source_lang="en", target_lang="zh", granularity="paragraph",
        retained_target_segments=[
            _segment_with_jump("目录", raw_html=toc),
            _segment_with_jump("第一章", chapter_idx=1, raw_html=heading),
        ],
    )
    path = tmp_path / "contents.epub"
    build_bilingual_epub_on_source_layout(a, source, target, path)
    assert a.retained_target_segments[0].raw_html == toc
    assert not audit_epub(path)["issues"]
    with ZipFile(path) as archive:
        doc = "EPUB/xhtml/bookalign-retained-extra.xhtml"
        root = etree.fromstring(archive.read(doc))
        first, second, third, external = root.xpath('//*[local-name()="a"]/@href')
        assert first.startswith("#") and root.xpath('string(//*[@id=$id])', id=first[1:]) == "第一章"
        assert second == third == "#bookalign-linked-image-2"
        assert external == "https://example.org/#heading"
        image, = root.xpath('//*[local-name()="img" and @id=$id]', id=second[1:])
        assert image.get("alt") == "地图"
        assert archive.read(urljoin(doc, image.get("src"))) == pixel
        assert len([f for f in archive.namelist() if f.endswith(".png")]) == 2
