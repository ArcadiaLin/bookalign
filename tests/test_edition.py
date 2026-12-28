"""Small, synthetic originals exercise the complete reading-edition workflow."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from ebooklib import epub
from lxml import etree, html
import pytest

from bookalign.alignment_json import save_alignment_result
from bookalign.api import extract_book
from bookalign.edition_review import review_structure
from bookalign.editorial import draft_plan, load_edition, validate_plan
from bookalign.epub.publication import publish
from bookalign.models.types import AlignedPair, AlignmentResult
from tests.test_api import _book

SKILL = Path(__file__).parents[1] / "skills" / "bookalign-labse"


@pytest.fixture
def originals(tmp_path):
    paths = [tmp_path / f"test.{suffix}" for suffix in ("ja.epub", "zh.epub", "json")]
    source = _book("SAMPLE_TITLE", "ja", [
        ("第一章", '<h2>第一章</h2><p><ruby>花<rt>はな</rt></ruby>と風。<span class="super">＊一</span></p>'
         '<p>＊</p><p>山の朝。</p><p>白い川。</p>四月七日　<div>雪</div>'),
        ("注解", '<p>注解</p><p>＊一　一日。</p><p>注釈者</p>'),
        ("奥付", '<p>記録。</p>'),
    ])
    target = _book("译本", "zh", [
        ("第一章", '<h2>第一章</h2><p>花和风。<a id="fnref1" href="#fn1">①</a></p>'
         '<p>＊＊＊</p><p>山间清晨。</p><p>白色的河。</p><p>四月七日　雪</p>'
         '<ol><li id="fn1"><a href="#fnref1">↩</a>季节。</li></ol>'),
        ("译后记", "<h2>译后记</h2><p>短短的后记。</p>"),
    ])
    for file, book in zip(paths, (source, target)):
        epub.write_epub(str(file), book)
    left, right = [[r.segment for r in extract_book(file, language=lang, granularity="paragraph",
                                                    include_sentences=False).paragraph_segments
                    if r.segment.chapter_idx == 0] for file, lang in zip(paths, ("ja", "zh"))]
    result = AlignmentResult([
        AlignedPair([left[1]], [right[1]], 1, locked=True),
        AlignedPair([left[3]], [], 1),
        AlignedPair([left[4]], [right[4]], 1),
        AlignedPair([left[5]], [right[5]], 1),
    ], "ja", "zh", "paragraph", retained_target_segments=[right[3]])
    save_alignment_result(result, paths[2])
    return paths


class _Recorder:
    def ask(self, query):
        assert "SAMPLE_TITLE" not in str(query) and str(query).isascii()
        assert all(type(v) in (bool, int, list, dict, type(None))
                   for state in query.state.values() for v in state.values())
        choice = "pair" if query.mode == "edition_gap" else "reference"
        return {"origin": "cache", "key": "abc", "answers": {
            k: {"choice": choice, "probabilities": {choice: 0.89, "unclear": 0.11}} for k in query.questions}}

    def summary(self):
        return {"requests": 0}


def test_typesetting_preserves_reading_order_ruby_notes_and_confirmed_repairs(originals, tmp_path):
    edition = load_edition(*originals)
    plan = draft_plan(edition)
    plan["review"] = review_structure(edition, plan, _Recorder())
    gap, = [c for c in plan["review"]["cases"] if c["kind"] == "gap"]
    assert gap["proposal"]["after"] == [[[3], [3]]]
    gap["accept"] = True
    snapshot = deepcopy(plan)
    output, web = tmp_path / "edition.epub", tmp_path / "reading.html"
    report = publish(edition, plan, output, html=web)
    assert plan == snapshot and report["counts"]["groups"] == 4
    assert report["accepted_suggestions"][0]["choice"] == "pair"
    assert report["counts"]["notes"] == 2 and report["counts"]["restored_text_nodes"] == 1
    assert report["counts"]["scene_breaks"] == 1 and not report["links"]["issues"]
    with ZipFile(output) as z:
        assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == 0
        assert b"\r" not in z.read("EPUB/reading.css")
        chapter = etree.fromstring(z.read("EPUB/ch01.xhtml"))
        assert chapter.xpath('//*[local-name()="rt"]/text()') == ["はな"]
        assert "四月七日　雪" in "".join(chapter.itertext())
        assert len(chapter.xpath('//*[@role="doc-noteref"]')) == 2
        notes = etree.fromstring(z.read("EPUB/notes01.xhtml"))
        assert len(notes.xpath('//*[@role="doc-backlink"]')) == 2
        assert "一日。" in "".join(notes.itertext())
        assert "季节。" in "".join(notes.itertext())
        assert "译后记" in z.read("EPUB/nav.xhtml").decode()
    doc = html.fromstring(web.read_text("utf-8"))
    ids = doc.xpath("//@id")
    assert len(ids) == len(set(ids)) and all(h[1:] in ids for h in doc.xpath("//a/@href"))
    assert not doc.xpath("//script[@src] | //link[@href]")
    gap["proposal"]["after"] = [[[3], [4]]]
    with pytest.raises(ValueError, match="conflicting"):
        publish(edition, plan, output)


def test_plan_cannot_omit_reorder_archive_body_or_cross_protected_rows(originals):
    edition = load_edition(*originals)
    for invalid in ("stale", "page", "archive", "lock", "order"):
        plan = deepcopy(draft_plan(edition))
        rows = plan["chapters"][0]["rows"]
        if invalid == "stale":
            plan["inputs"]["target"] = "unrelated"
        elif invalid == "page":
            plan["pages"].pop()
        elif invalid == "archive":
            plan["archive"] = [["source", 0, 3]]
        elif invalid == "lock":
            rows[1:2] = [[[1], []], [[], [1]]]
        else:
            rows[-2:] = rows[-2:][::-1]
        with pytest.raises(ValueError):
            validate_plan(edition, plan)


def test_standalone_can_build_an_offline_plan_from_the_package(originals, tmp_path):
    plan = draft_plan(load_edition(*originals))
    config = tmp_path / "plan.json"
    config.write_text(json.dumps(plan), encoding="utf-8")
    report = tmp_path / "report.json"
    subprocess.run([sys.executable, str(SKILL / "edition.py"), "build", *originals,
                    "--plan", config, "--output", tmp_path / "book.epub", "--report", report,
                    "--html", tmp_path / "book.html"], cwd=tmp_path, check=True)
    assert json.loads(report.read_text("utf-8"))["counts"]["one_sided_groups"] == 2


def test_note_ids_are_scoped_to_document_and_asides_keep_their_paragraphs(tmp_path):
    inputs = []
    for language in ("ja", "zh"):
        path = tmp_path / f"{language}.epub"
        chapters = []
        for number in [1, 2]:
            body = f"<p>Test {number}.</p>"
            if language == "zh":
                body = (f'<p>正文{number}<a href="#same" id="marker" role="doc-noteref">生词</a>。</p>'
                        f'<aside id="same" role="doc-footnote"><p>注{number}。</p>'
                        '<p>续文。<a href="#marker">↩</a></p></aside>')
            chapters.append((str(number), body))
        epub.write_epub(str(path), _book(language, language, chapters))
        inputs.append(path)
    units = [[r.segment for r in extract_book(p, language=p.stem).paragraph_segments
              if r.segment.paragraph_idx == 0] for p in inputs]
    pairs = [AlignedPair([s], [t], 1.0) for s, t in zip(*units)]
    path = save_alignment_result(AlignmentResult(pairs, "ja", "zh", "paragraph"), tmp_path / "draft.json")
    edition = load_edition(*inputs, path)
    out = tmp_path / "edition.epub"
    result = publish(edition, draft_plan(edition), out)
    assert result["counts"]["continued_note_blocks"] == 2
    with ZipFile(out) as z:
        for number in [1, 2]:
            assert "生词" in z.read(f"EPUB/ch{number:02}.xhtml").decode()
            root = etree.fromstring(z.read(f"EPUB/notes{number:02}.xhtml"))
            note, = root.xpath('//*[@role="doc-footnote"]')
            assert f"注{number}。续文。" in "".join(note.itertext())
            assert note.xpath('.//*/@href') == [f"ch{number:02}.xhtml#r-n-t{number}-1"]
