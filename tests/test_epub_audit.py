from zipfile import ZipFile

from ebooklib import epub
from lxml import etree
import pytest

from bookalign import AlignedPair, AlignmentResult, extract_book
from bookalign.epub.audit import audit_epub
from bookalign.epub.builder import build_bilingual_epub, build_bilingual_epub_on_source_layout
from bookalign.epub.reader import get_spine_documents, read_epub
from tests.test_builder import _book


def test_audit_distinguishes_local_ambiguous_and_broken_links(tmp_path):
    path = tmp_path / "test.epub"
    with ZipFile(path, "w") as archive:
        archive.writestr("src/ch.xhtml", """<html><body>
            <a href="../notes.xhtml#%E6%B3%A8">valid</a>
            <a href="../notes.xhtml#a">ambiguous</a>
            <a href="../notes.xhtml#b">missing</a>
            <a href="no.xhtml">broken</a>
            <a href="https://example.org/elsewhere#book">external</a>
        </body></html>""")
        archive.writestr("notes.xhtml", '<html><p id="注"/><p id="a"/><p id="a"/></html>')
    report = audit_epub(path)
    assert report["local_links"] == 4
    assert report["counts"] == {
        "ambiguous_anchor": 1, "duplicate_id": 1, "missing_anchor": 1, "missing_document": 1,
    }


@pytest.mark.parametrize("mode", ["paragraph", "inline", "simple"])
def test_leading_middle_and_trailing_additions_appear_once_in_order(mode, tmp_path):
    source = _book("Source", "ja", "甲", "<p>猫。</p><p>犬。</p>")
    target = _book("Target", "zh", "乙", "<p>前补。</p><p>译甲。</p><p>中补。</p><p>译乙。</p><p>末补。</p>")
    left = [r.segment for r in extract_book(source, language="ja").sentence_segments]
    right = [r.segment for r in extract_book(target, language="zh").sentence_segments]
    for seg in right:
        seg.chapter_idx += 2
    result = AlignmentResult([
        AlignedPair([], right[:1], 0), AlignedPair(left[:1], right[1:2], 1),
        AlignedPair([], right[2:3], 0), AlignedPair(left[1:], right[3:4], 1),
        AlignedPair([], right[4:], 0),
    ], "ja", "zh", "sentence")
    path = tmp_path / "out.epub"
    if mode == "simple":
        build_bilingual_epub(result, source, target, path)
    else:
        build_bilingual_epub_on_source_layout(result, source, target, path, writeback_mode=mode)
    docs = get_spine_documents(read_epub(path))
    assert len(docs) == 1
    text = "".join(etree.fromstring(docs[0][1].get_content()).itertext())
    assert all(text.count(seg.text) == 1 for seg in left + right)
    positions = [text.index(seg.text) for seg in right]
    assert positions == sorted(positions)
    assert text.index("中补。") < text.index("犬。")
    assert audit_epub(path)["issues"] == []


@pytest.mark.parametrize("mode", ["paragraph", "inline"])
def test_split_paragraph_image_note_occurs_once_and_returns_to_correct_doc(mode, tmp_path):
    src = _book("S", "ja", "S", "<p>春です。</p><p>青空。</p><p>静かです。</p>")
    tgt = _book("T", "zh", "T", '<p>春分到了。天空<a href="#fn1" class="duokan-footnote" '
                'id="fnref1"><img src="missing.png" /></a>真蓝。海很静。</p>'
                '<aside epub:type="footnote"><p id="fn1"><a href="#fnref1">1</a>脚注。</p></aside>')
    s = extract_book(src, language="ja").sentence_segments
    t = extract_book(tgt, language="zh").sentence_segments
    result = AlignmentResult(
        [AlignedPair([a.segment], [b.segment], 1) for a, b in zip(s, t)],
        "ja", "zh", "sentence", retained_target_segments=[t[-1].segment],
    )
    out = tmp_path / "test.epub"
    build_bilingual_epub_on_source_layout(result, src, tgt, out, writeback_mode=mode)
    assert audit_epub(out)["issues"] == []
    html = get_spine_documents(read_epub(out))[0][1].get_content().decode()
    assert html.count('id="bookalign-note-ref-0001"') == 1
    assert html.index("天空") < html.index('id="bookalign-note-ref-0001"') < html.index("真蓝")


def test_local_footnote_ids_can_repeat_across_target_documents(tmp_path):
    src = _book("S", "ja", "S", "<p>一つ。</p><p>二つ。</p>")
    markup = ('<p>这是第{}条<a href="#fn1" id="fnref1">注</a>。</p>'
              '<aside epub:type="footnote"><p id="fn1"><a href="#fnref1">1</a>脚注{}。</p></aside>')
    tgt = _book("T", "zh", "T", markup.format(1, 1))
    other = epub.EpubHtml(title="Other", file_name="other.xhtml", lang="zh")
    other.set_content(markup.format(2, 2))
    tgt.add_item(other)
    tgt.spine.append(other)
    source = extract_book(src, language="ja").paragraph_segments
    target = extract_book(tgt, language="zh").paragraph_segments
    result = AlignmentResult(
        [AlignedPair([a.segment], [b.segment], 1) for a, b in zip(source, target[::2])],
        "ja", "zh", "paragraph", retained_target_segments=[r.segment for r in target[1::2]],
    )
    out = tmp_path / "test.epub"
    build_bilingual_epub_on_source_layout(result, src, tgt, out)
    assert audit_epub(out)["issues"] == []
    docs = get_spine_documents(read_epub(out))
    assert len(docs) == 2
    for index in ("0001", "0002"):
        assert f'#bookalign-note-{index}"' in docs[0][1].get_content().decode()
        assert f'#bookalign-note-ref-{index}"' in docs[1][1].get_content().decode()
