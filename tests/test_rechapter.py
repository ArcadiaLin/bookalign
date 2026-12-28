"""Offline integration tests. Use only tiny synthetic books."""
import base64
from copy import deepcopy
import json
from zipfile import ZipFile

from ebooklib import epub
from lxml import etree, html
import pytest

from bookalign.alignment_json import save_alignment_result
from bookalign.api import extract_book
from bookalign.editorial import draft_plan, load_edition, validate_plan
from bookalign.epub.audit import audit_epub
from bookalign.epub.builder import build_bilingual_epub_on_source_layout
from bookalign.epub.publication import publish
from bookalign.epub.reader import read_epub
from bookalign.rechapter import prepare_books
from bookalign.slices import align_from_slice_plan, inspect_slice_plan
from tests.test_api import _book


def _view(path, language):
    return extract_book(path, language=language, granularity="paragraph", include_sentences=False)


def _pair(number, note):
    return (f'<a id="w{number}"></a><a href="#m{number}"><sup>[{number}]</sup></a>',
            f'<p class="note"><a id="m{number}"></a><a href="#w{number}">[{number}]</a> {note}</p>')


def _books(folder, first="Capítulo I. El camino", two="Capítulo II. La lluvia", final="第二章"):
    source = _book("S", "es", [
        ("A", f"<p>Prólogo.</p><p>{first}</p><p>Al llegar al</p>"),
        ("B", f"<div><span>valle.</span><p>El sol sale.</p><p>Segunda parte</p>"
              f"<p>{two}</p><p>Llueve.</p><p>Finis</p><p>Otra portada.</p>"
              "<p>Capítulo I. El mar</p><p>Una ola.</p><p>Capítulo II. El río</p>"
              "<p>Un puente.</p><p>Fin</p><p>Créditos.</p></div>"),
    ])
    call, note = _pair(1, "青城（城名）。")
    call2, note2 = _pair(2, "其他说明。")
    target = _book("T", "zh", [
        ("T", f'<p>序文{call}。<img alt="字" src="plate.png"/></p>'
              f'<ol><li><a href="chapter2.xhtml#start">第一章</a></li></ol>{note}'),
        ("A", f'<h1 id="start">第一章</h1><p>到了青城、白河、红山{call}。</p>'
              '<p><img src="plate.png" alt="图"/></p><p class="img">山谷图</p>'
              f'<p>日出{call2}。</p>{note}<p>白河（河名）。</p><p>红山（山名）。</p>{note2}'),
        ("B", f"<h1>第二章</h1><p>下雨了{call}。</p>{note}"),
        ("C", "<p>新卷序。</p>"),
        ("D", "<h1>第一章</h1><p>浪花。</p>"),
        ("E", f"<h1>{final}</h1><p>小桥。</p>"),
    ])
    target.add_item(epub.EpubItem(uid="plate", file_name="plate.png", media_type="image/png",
                                  content=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                                                           "AAAADUlEQVQIHWP4z8DwHwAFgAI/ScL2WQAAAABJRU5ErkJggg==")))
    paths = folder / "a.epub", folder / "b.epub"
    for path, book in zip(paths, (source, target)):
        epub.write_epub(str(path), book)
    return paths


class _Body:
    granularity = "paragraph"

    def align(self, source, target):
        assert source[0].startswith("Capítulo") and target[0].endswith("章")
        assert "山谷图" not in target and not any("河名" in s for s in target)
        return [([0], [0], 1), (list(range(1, len(source))), list(range(1, len(target))), 1)]


def test_cross_file_rebuild_preserves_both_books_and_local_notes(tmp_path):
    inputs = _books(tmp_path)
    before = [path.read_bytes() for path in inputs]
    work = tmp_path / "work"
    result = prepare_books(*inputs, work, source_lang="es", target_lang="zh")
    assert result["volumes"] == [2, 2] and result["complete"]
    assert result["source"]["cross_file_chapters"] == 1
    assert result["source"]["reflowed"] and not result["target"]["reflowed"]
    assert before == [path.read_bytes() for path in inputs]
    a, b = work / "source.epub", work / "target.epub"
    assert before[1] == b.read_bytes()
    trace = json.loads((work / "chapters.json").read_text())
    jobs = [r for r in trace["sections"] if r["volume"]]
    assert jobs[0]["source"]["original_ranges"] == [[0, 1, 2], [1, 0, 1]]
    assert [(r["volume"], r["number"]) for r in jobs] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    plan = json.loads((work / "slices.json").read_text())
    source, target = _view(a, "es"), _view(b, "zh")
    assert inspect_slice_plan(source, target, plan)["complete"]
    with pytest.raises(ValueError, match="inventory|changed|mismatch|stale"):
        inspect_slice_plan(_view(inputs[0], "es"), target, plan)
    aligned, report = align_from_slice_plan(source_extraction=source, target_extraction=target,
                                             slice_plan=plan, require_complete=True, aligner=_Body())
    assert report["coverage"]["complete"]
    assert [s.text for s in aligned.pairs[1].source] == ["Al llegar al", "valle.", "El sol sale."]
    assert [f.text for s in aligned.pairs[1].target for f in s.jump_fragments] == ["[1]", "[2]"]
    path = work / "pairs.json"
    save_alignment_result(aligned, path)
    standard = work / "standard.epub"
    build_bilingual_epub_on_source_layout(aligned, read_epub(a), read_epub(b), standard)
    assert audit_epub(standard)["issues"] == []
    with ZipFile(standard) as book:
        pages = [etree.fromstring(book.read(n)) for n in book.namelist() if n.endswith(".xhtml")]
        assert sum(len(page.xpath('//*[local-name()="ul"]/*[local-name()="li"]')) for page in pages) == 1
        assert any(page.xpath('//*[local-name()="img" and @alt="字"]') for page in pages)
        assert sum(len(root.xpath('//*[starts-with(@href, "xhtml/bookalign-note-target.xhtml#")]'))
                   for root in pages) == 3

    edition = load_edition(a, b, path)
    draft = draft_plan(edition)
    ch = draft["chapters"][0]
    assert ch["rows"][1] == [[1, 2, 3], [1, 2, 3]]  # The plate interrupts a two-paragraph translation.
    ch["layout"] = [{"row": ch["rows"][0], "style": "title"},
                    {"row": ch["rows"][1], "note": "对照 <示例>", "join": {"source": [2]}}]
    bad = deepcopy(draft)
    bad["chapters"][0]["layout"][1]["join"] = {"source": [1]}
    with pytest.raises(ValueError, match="Run-in"):
        validate_plan(edition, bad)
    out, page = work / "reading.epub", work / "reading.html"
    exported = publish(edition, draft, out, html=page)
    assert exported["blocks_accounted"] == len(source.paragraph_segments) + len(target.paragraph_segments)
    counts = exported["counts"]
    assert counts["notes"] == counts["references"] == 4
    assert counts["continued_note_blocks"] == 2
    assert counts["inline_images"] == 1
    assert counts["plates"] == counts["captions"] == counts["heading_links"] == 1
    assert not exported["links"]["issues"]
    doc = html.fromstring(page.read_text(encoding="utf8"))
    assert doc.xpath('//figure[img]/figcaption/text()') == ["山谷图"]
    assert doc.xpath('//p[@class="editorial-note"]/text()') == ["编校记　对照 <示例>"]
    assert "Al llegar al valle." in doc.text_content()
    for marker in doc.xpath('//a[@role="doc-noteref"]'):
        note = doc.get_element_by_id(marker.get("href")[1:])
        assert note.xpath('.//a[@role="doc-backlink"]/@href') == ["#" + marker.get("id")]
    with pytest.raises(ValueError, match="new output"):
        prepare_books(*inputs, work, source_lang="es", target_lang="zh")


@pytest.mark.parametrize(("changes", "message"), [
    ({"two": "Capítulo III. No sigue"}, "numbering"),
    ({"first": "Capítulo IIII. Bad numeral"}, "numbering"),
    ({"final": "后记"}, "Different volume or chapter sequences"),
    ({"first": 'Capítulo I. <a href="chapter2.xhtml">Otro lugar</a>'}, "reflow"),
])
def test_unsafe_rebuild_does_not_publish_partial_copies(tmp_path, changes, message):
    target = tmp_path / "work"
    with pytest.raises(ValueError, match=message):
        prepare_books(*_books(tmp_path, **changes), target, source_lang="es", target_lang="zh")
    assert not target.exists()
