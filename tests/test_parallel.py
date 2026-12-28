"""Text-only interchange tests, including the paired EPUB layout and old unmarked cells."""

import json
from pathlib import Path
import subprocess
import sys

from ebooklib import epub
import pytest

from bookalign.alignment_json import load_alignment_result
from bookalign.epub.reader import get_spine_documents, read_epub
from bookalign.models.types import Segment
from bookalign.parallel import export_pairs, import_pairs
from bookalign.proofread import proofread


def content(book):
    return [([s.text for s in p.source], [s.text for s in p.target], p.locked) for p in book.pairs]


def imported(tmp_path):
    path = tmp_path / "data.jsonl"
    rows = [
        {"chapter": "prologue", "source": None, "target": "序"},
        {"chapter": "garden", "source": ["Red & blue.", "<script>Hello.</script>"], "target": "你好。", "locked": True},
        {"chapter": "garden", "source": "Tea?", "target": ["茶？", "喝吗？"]},
        {"chapter": "garden", "source": "", "target": "译注"},
        {"chapter": "second", "source": "No.", "target": []},
        {"chapter": "second", "source": "Done.", "target": "完。"},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8-sig")
    return import_pairs(path, source_lang="en", target_lang="zh")


def test_import_and_export_jsonl_and_epub_keep_both_queues_gaps_and_locks(tmp_path):
    book = imported(tmp_path)
    assert book.aligner_name == "external" and book.score_kind == "unknown"
    assert book.pairs[2].source[0].paragraph_idx == 2
    assert book.pairs[2].target[0].paragraph_idx == 1
    assert [c["pairs"] for c in proofread(book)["chapters"]] == [[0, 1], [2, 4], [4, 6]]
    for suffix in (".jsonl", ".epub"):
        path = tmp_path / ("again" + suffix)
        export_pairs(book, path)
        again = import_pairs(path, source_lang="en", target_lang="zh")
        assert content(again) == content(book)
        assert proofread(again)["coverage"] == proofread(book)["coverage"]
        with pytest.raises(FileExistsError):
            export_pairs(book, path)
    docs = get_spine_documents(read_epub(path))
    assert len(docs) == 3 and b"<script>" not in docs[1][1].content
    assert b"bookalign-unit" in docs[1][1].content
    book.retained_source_segments.append(Segment("Outside", "", 5, 1, None))
    with pytest.raises(ValueError, match="appendices"):
        export_pairs(book, tmp_path / "loss.jsonl")
    assert not (tmp_path / "loss.jsonl").exists()
    path = tmp_path / "appendix.epub"
    export_pairs(book, path)
    assert b"Outside" in get_spine_documents(read_epub(path))[-1][1].content
    with pytest.raises(ValueError, match="original alignment JSON"):
        import_pairs(path)


def test_tsv_quotes_newlines_gaps_and_empty_lines_do_not_confuse_chapter_boundaries(tmp_path):
    input_path, output_path = tmp_path / "quoted.tsv", tmp_path / "copy.tsv"
    input_path.write_text('"A\tword."\t"一句\n话。"\n\t补译\n\nMissing\t\n', encoding="utf-8-sig", newline="")
    book = import_pairs(input_path)
    assert content(book) == [(["A\tword."], ["一句\n话。"], False), ([], ["补译"], False), (["Missing"], [], False)]
    assert [c["pairs"] for c in proofread(book)["chapters"]] == [[0, 2], [2, 3]]
    export_pairs(book, output_path)
    assert content(import_pairs(output_path)) == content(book)


def write_book(path: Path, body: str):
    book = epub.EpubBook()
    book.set_identifier("parallel")
    book.set_title("Parallel")
    book.set_language("en")
    doc = epub.EpubHtml(title="First", file_name="one.xhtml", lang="en")
    doc.set_content(body)
    book.add_item(doc)
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    book.spine = ["nav", doc]
    book.toc = (doc,)
    epub.write_epub(str(path), book)


def test_alternating_is_explicit_and_does_not_silently_drop_unpaired_work(tmp_path):
    path = tmp_path / "other.epub"
    body = "<p>One <em>more</em></p><p>再来</p><p><br/></p><p>Tick</p><p>滴答</p>"
    write_book(path, body)
    with pytest.raises(ValueError, match="simple"):
        import_pairs(path)
    book = import_pairs(path, epub_layout="alternating")
    assert content(book) == [(["One more"], ["再来"], False), (["Tick"], ["滴答"], False)]
    for extra in ("<p>odd</p>", "<div>note</div>", "<p>left</p><p><img src='x'/></p>"):
        write_book(path, body + extra)
        with pytest.raises(ValueError, match="alternating"):
            import_pairs(path, epub_layout="alternating")


def test_old_simple_layout_reads_gaps_from_classes_only(tmp_path):
    path = tmp_path / "old.epub"
    write_book(path, """
<section class="paragraph-block">
<div class="sentence-pair"><p class="source-sentence">First Second</p><p class="target-sentence">[未对齐]</p></div>
<div class="sentence-pair"><p class="source-sentence">Next</p><p class="target-sentence empty-target">[未对齐]</p></div>
</section>""")
    assert content(import_pairs(path)) == [(["First Second"], ["[未对齐]"], False), (["Next"], [], False)]


@pytest.mark.parametrize("name,text", [
    ("data.tsv", "a\tb\tc"), ("data.tsv", "\t\n"), ("data.tsv", "\n"),
    ("data.jsonl", "null"), ("data.jsonl", "{"), ("data.jsonl", '{"source":"a"}'),
    ("data.jsonl", '{"source":[1],"target":"x"}'), ("data.jsonl", '{"source":"a","target":"x","locked":"false"}'),
    ("data.jsonl", '{"source":"a","target":"x","chapter":true}'), ("data.json", "{}"),
])
def test_malformed_records_are_rejected_before_proofreading(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        import_pairs(path)


def test_external_cli_and_the_standalone_skill_share_one_contract(tmp_path):
    src, out = tmp_path / "a.tsv", tmp_path / "imported.json"
    src.write_text("A\t甲\nB\t乙\n", encoding="utf-8")
    cli = [sys.executable, "-m", "bookalign.parallel", "import", str(src), "--output", str(out), "--source-lang", "en"]
    assert json.loads(subprocess.check_output(cli))["source_units"] == 2
    assert load_alignment_result(out).source_lang == "en"
    assert subprocess.run(cli, capture_output=True).returncode != 0
    skill = Path(__file__).resolve().parents[1] / "skills/bookalign-labse"
    target = tmp_path / "exported.epub"
    subprocess.run([sys.executable, str(skill / "parallel.py"), "export", str(out), "--output", str(target)],
                   cwd=tmp_path, capture_output=True, check=True)
    assert content(import_pairs(target)) == content(import_pairs(src))
