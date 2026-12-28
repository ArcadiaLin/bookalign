"""An EPUB document boundary is not necessarily a new chapter."""

from copy import deepcopy
from zipfile import ZipFile

from ebooklib import epub
from lxml import etree, html
import pytest

from bookalign.align.length import LengthAligner
from bookalign.alignment_json import save_alignment_result
from bookalign.api import extract_book
from bookalign.editorial import draft_plan, load_edition, validate_plan
from bookalign.epub.publication import publish
from bookalign.models.types import AlignedPair, AlignmentResult
from bookalign.plan import propose_plan
from bookalign.slices import align_from_slice_plan
from tests.test_api import _book


def _volumes(tmp_path, source, target):
    paths, inventory = [], []
    for language, chapters in [("ja", source), ("zh-Hant", target)]:
        path = tmp_path / f"{language}.epub"
        book = _book("書", language, [(f"doc{i}", text) for i, text in enumerate(chapters)])
        epub.write_epub(str(path), book)
        paths.append(path)
        inventory.append(extract_book(path, language=language, granularity="paragraph", include_sentences=False))
    return paths, inventory


HEAD = "<p>第 一 章</p>"
FIRST = "<p>桃花。</p><p>蝴蝶。</p><p>清泉。</p>"
SECOND = "<p>星空。</p><p>白鷺。</p><p>茶舟。</p>"
NEXT = "<p>第二章</p><p>別離。</p><p>送行。</p><p>明朝。</p>"


@pytest.mark.parametrize("reverse", [False, True])
def test_propose_and_typeset_split_chapter_with_local_notes(tmp_path, reverse):
    # The same note IDs are reused in two separate files. Each note has two paragraphs.
    def with_note(text):
        return (text.replace("。</p>", '。<a href="#n" role="doc-noteref" id="r">1</a></p>', 1)
                + '<aside role="doc-footnote" id="n"><p>补记。</p><p>續文。<a href="#r" role="doc-backlink">↩</a></p></aside>')

    whole = [HEAD + FIRST + SECOND, NEXT]
    parts = [with_note(HEAD + FIRST), with_note(SECOND), NEXT]
    paths, (a, b) = _volumes(tmp_path, parts, whole) if reverse else _volumes(tmp_path, whole, parts)
    plan = propose_plan(a, b)
    assert not plan["unmatched"]
    part1, part2, last = plan["jobs"]
    one = "target" if reverse else "source"
    assert part1[one]["end_para"] == 3 and part2[one]["start_para"] == 4
    assert part1["flags"] == part2["flags"] == ["review_continuation"]
    assert last["body_paragraphs"] == (3, 3)
    aligned, _ = align_from_slice_plan(source_extraction=a, target_extraction=b, slice_plan=plan,
                                       aligner=LengthAligner(), require_complete=True)
    assert len(aligned.pairs) == 9
    aligned.pairs[3].locked = True
    edition = load_edition(*paths, save_alignment_result(aligned, tmp_path / "data.json"))
    draft = draft_plan(edition)
    assert draft["metadata"]["subtitle"] == "雙語對照"
    assert draft["chapters"][1]["continues_previous"] and draft["chapters"][1]["locked"]
    invalid = deepcopy(draft)
    invalid["chapters"][1].pop("continues_previous")
    with pytest.raises(ValueError, match="continuation"):
        validate_plan(edition, invalid)
    book, web = tmp_path / "book.epub", tmp_path / "reader.html"
    report = publish(edition, draft, book, html=web)
    assert report["counts"]["chapters"] == 2
    assert report["counts"]["groups"] == 9 and not report["counts"]["one_sided_groups"]
    with ZipFile(book) as z:
        first = etree.fromstring(z.read("EPUB/ch01.xhtml"))
        assert len(first.xpath('//*[starts-with(@id,"g-")]')) == 6
        assert len(first.xpath('//*[@role="doc-noteref"]')) == 2
        notes = etree.fromstring(z.read("EPUB/notes01.xhtml"))
        assert len(notes.xpath('//*[@role="doc-footnote"]')) == 2
        assert "".join(notes.itertext()).count("补记。續文。") == 2
        assert "明朝" in z.read("EPUB/ch02.xhtml").decode()
    doc = html.fromstring(web.read_text(encoding="utf-8"))
    all_ids = doc.xpath("//@id")
    assert len(all_ids) == len(set(all_ids))
    assert "目錄" in doc.text_content() and "開始閱讀" in doc.text_content()


def test_named_chapter_stays_paired_without_evidence_for_middle_file(tmp_path):
    _, (a, b) = _volumes(tmp_path, [HEAD + FIRST + SECOND, NEXT],
                          [HEAD + FIRST, "<p>無。</p>" * 3, NEXT])
    plan = propose_plan(a, b)
    assert [j["target"]["chapter_id"] for j in plan["jobs"]] == [
        b.chapters[0].chapter_id, b.chapters[2].chapter_id]
    assert [item["spine_idx"] for item in plan["unmatched"]] == [1]


def test_printed_note_gap_requires_opt_in_unique_word_and_reading(tmp_path):
    ruby = "<ruby>空<rt>そら</rt></ruby>"
    notes = f"<p>注解</p><p>＊一　鳥。</p><p>＊二　{ruby}　晴天。</p><p>＊三　雲。</p>"
    for token in (ruby, ruby * 2, ruby.replace("そら", "から")):
        source = f'<p>朝　<ruby>海<rt>うみ</rt></ruby>、鳥<sup>＊一</sup>と{token}、雲<sup>＊三</sup>。</p>'
        paths, (a, b) = _volumes(tmp_path, [source, notes], ["<p>飛鳥與雲。</p>"])
        pair = AlignedPair([a.paragraph_segments[0].segment], [b.paragraph_segments[0].segment], 1)
        path = save_alignment_result(AlignmentResult([pair], "ja", "zh-Hant", "paragraph"), tmp_path / "data.json")
        with pytest.raises(ValueError, match="Unmatched printed"):
            load_edition(*paths, path)
        if token != ruby:
            with pytest.raises(ValueError, match="Unmatched printed"):
                load_edition(*paths, path, restore_printed_notes=True)
            continue
        original = paths[0].read_bytes()
        edition = load_edition(*paths, path, restore_printed_notes=True)
        plan = draft_plan(edition)
        report = publish(edition, plan, tmp_path / "out.epub")
        restored, = report["restored_references"]
        assert restored["note"] == [1, 2] and restored["after_ruby_in"] == [0, 0]
        with ZipFile(tmp_path / "out.epub") as z:
            root = etree.fromstring(z.read("EPUB/ch01.xhtml"))
            markers = root.xpath('//*[@role="doc-noteref"]')
            assert [n.text for n in markers] == ["原1", "原2", "原3"]
            assert markers[1].tail == "、雲"
            assert root.xpath('//*[@id="b-s0-0"]')[0].text == "朝　"
        assert paths[0].read_bytes() == original
        plan["restored_references"].clear()
        with pytest.raises(ValueError, match="Restored note"):
            validate_plan(edition, plan)
