"""An editable plan must survive hand-off between core and standalone Skill."""

import json
from pathlib import Path
import subprocess
import sys

from ebooklib import epub
import pytest

from benchmarks.demo import write_book
from bookalign.align.length import LengthAligner
from bookalign.alignment_json import load_alignment_result, save_alignment_result
from bookalign.api import extract_book, load_extraction_json
from bookalign.pipeline import run_bilingual_epub_pipeline
from bookalign.plan import propose_plan
from bookalign.slices import align_from_slice_plan, inspect_slice_plan
from tests.test_api import _book


SKILL = Path(__file__).resolve().parents[1] / "skills/bookalign-labse"


def _make(titles):
    return extract_book(_book("book", "zh", [(title, "<p>这是小说段落。</p>" * 4) for title in titles]),
                        language="zh")


def test_unmatched_chapters_require_an_explicit_decision_before_full_build():
    source = _make(["第一章", "第二章"])
    target = _make(["前言", "第一章", "第二章", "附录"])
    plan = propose_plan(source, target)
    assert [job["target"]["chapter_id"] for job in plan["jobs"]] == ["第一章", "第二章"]
    assert [u["chapter_id"] for u in plan["unmatched"]] == ["前言", "附录"]
    assert not inspect_slice_plan(source, target, plan)["complete"]
    with pytest.raises(ValueError, match="Unselected body"):
        align_from_slice_plan(source_extraction=source, target_extraction=target, slice_plan=plan,
                              aligner=LengthAligner(), require_complete=True)
    keep = propose_plan(source, target, keep_unmatched=True)
    result, report = align_from_slice_plan(source_extraction=source, target_extraction=target, slice_plan=keep,
                                           aligner=LengthAligner(), require_complete=True)
    assert not keep["unmatched"]
    assert report["coverage"]["complete"]
    assert len(result.retained_target_segments) == 8
    assert {s.filter_reason for s in result.retained_target_segments} == {"unmatched_target_chapter"}


def test_plan_rejects_a_different_edition_at_the_same_coordinates():
    source = _make(["第一章"])
    target = _make(["第一章"])
    plan = propose_plan(source, target)
    target.paragraph_segments[1].segment.text = "换了另一个版本。"
    with pytest.raises(ValueError, match="Changed target inventory"):
        inspect_slice_plan(source, target, plan)


def test_cli_and_skill_can_exchange_plans_and_rebuild_a_partial_preview(tmp_path):
    source, target = tmp_path / "source.epub", tmp_path / "target.epub"
    write_book(source, "en", [["There were 42 steps.", "It was getting dark."], ["Go now.", "Go!"]])
    write_book(target, "zh", [["楼梯有 42 级。", "天色渐暗。"], ["快走。", "快！"]])

    def run(*arguments, ok=True):
        completed = subprocess.run([sys.executable, *map(str, arguments)], text=True,
                                   capture_output=True, encoding="utf-8", errors="replace")
        assert (completed.returncode == 0) == ok, completed.stderr
        return completed

    cli_plan, standalone_plan = tmp_path / "plan.json", tmp_path / "standalone.json"
    run("-m", "bookalign.plan", source, target, "--source-lang", "en", "--output", cli_plan,
        "--extract-dir", tmp_path / "extracts")
    run(SKILL / "plan.py", source, target, "--source-lang", "en", "--output", standalone_plan)
    parsed = json.loads(cli_plan.read_text(encoding="utf-8"))
    assert parsed == json.loads(standalone_plan.read_text(encoding="utf-8"))
    left, right = [load_extraction_json(tmp_path / "extracts" / f"{s}_extraction.json")
                   for s in ("source", "target")]
    assert inspect_slice_plan(left, right, parsed)["complete"]
    assert "There were" not in cli_plan.read_text(encoding="utf-8")
    assert "Choose distinct" in run("-m", "bookalign.plan", source, target,
                                     "--output", cli_plan, ok=False).stderr

    artifact, report = tmp_path / "data.json", tmp_path / "report.json"
    run("-m", "bookalign.cli", source, target, tmp_path / "book.epub", "--source-lang", "en",
        "--slice-plan-json", standalone_plan, "--aligner", "length-rules",
        "--alignment-json-output", artifact, "--report-json", report)
    assert json.loads(report.read_text(encoding="utf-8"))["coverage"]["complete"]
    run(SKILL / "scripts/build_bilingual_epub.py", "--source-epub", source, "--target-epub", target,
        "--source-lang", "en", "--artifacts-dir", tmp_path / "skill", "--aligner", "length-rules",
        "--slice-plan-json", cli_plan)
    assert load_alignment_result(artifact) == load_alignment_result(tmp_path / "skill/alignment.json")
    partial = load_alignment_result(artifact)
    partial.pairs.pop()
    changed = save_alignment_result(partial, tmp_path / "missing.json")
    preview = tmp_path / "preview.epub"
    rebuild = ("-m", "bookalign.cli", source, target, preview, "--alignment-json-input", changed)
    assert "Incomplete alignment" in run(*rebuild, ok=False).stderr
    assert not preview.exists()
    run(*rebuild, "--allow-partial", "--report-json", report)
    assert preview.exists()
    assert not json.loads(report.read_text(encoding="utf-8"))["coverage"]["complete"]


def test_automatic_plan_and_rebuild_do_not_split_paragraphs_to_check_coverage(tmp_path, monkeypatch):
    from bookalign.epub.sentence_splitter import SentenceSplitter

    source, target = tmp_path / "source.epub", tmp_path / "target.epub"
    write_book(source, "en", [["I left. It snowed.", "The bridge collapsed."]])
    write_book(target, "zh", [["我离开了。下雪了。", "桥塌了。"]])
    left, right = extract_book(source, language="en"), extract_book(target, language="zh")
    plan = propose_plan(left, right)
    monkeypatch.setattr(SentenceSplitter, "split", lambda *_: pytest.fail("Unexpected sentence splitting"))
    args = dict(source_epub_path=source, target_epub_path=target, source_lang="en", target_lang="zh",
                output_path=tmp_path / "book.epub", builder_mode="source_layout", report_path=tmp_path / "report.json")
    for mapping in (None, plan):
        path = tmp_path / "alignment.json"
        result = run_bilingual_epub_pipeline(**args, slice_plan=mapping, aligner=LengthAligner(rules=True),
                                             alignment_json_output_path=path)
        assert json.loads(args["report_path"].read_text(encoding="utf-8"))["coverage"]["complete"]
        assert result == run_bilingual_epub_pipeline(**args, alignment_json_input_path=path)


def test_skill_and_cli_preserve_the_same_headings_and_metadata_across_a_plan_handoff(tmp_path):
    def book(lang):
        doc = _book("Example", lang, [("第一章", (
            "<h1>第一章</h1><p>Chapter I</p><p>Copyright 2002</p>"
            "<p>本文一。</p><p>本文二。</p>"
            '<aside epub:type="footnote"><p id="fn1">注释正文。</p></aside>'
        ))])
        path = tmp_path / f"{lang}.epub"
        epub.write_epub(str(path), doc)
        return path

    source, target = book("ja"), book("zh")
    local = propose_plan(extract_book(source, language="ja"), extract_book(target, language="zh"))
    plan_path = tmp_path / "plan.json"
    subprocess.run([sys.executable, str(SKILL / "plan.py"), str(source), str(target),
                    "--output", str(plan_path)], cwd=tmp_path, check=True)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert plan == json.loads(json.dumps(local))
    assert len(plan["jobs"]) == 1 and plan["jobs"][0]["body_paragraphs"] == [2, 2]
    result = run_bilingual_epub_pipeline(source_epub_path=source, target_epub_path=target,
                                          output_path=tmp_path / "output.epub", aligner=LengthAligner(),
                                          slice_plan=plan)
    assert [s.text for p in result.pairs for s in p.target] == ["本文一。", "本文二。"]
    assert [s.text for s in result.retained_target_segments] == ["第一章", "Chapter I", "Copyright 2002", "注释正文。"]


def test_protect_epub_inputs_even_with_aliased_output_paths(tmp_path):
    source, target = tmp_path / "source.epub", tmp_path / "target.epub"
    write_book(source, "ja", [["青い空。"]])
    write_book(target, "zh", [["蓝天。"]])
    before = source.read_bytes()
    with pytest.raises(ValueError, match="distinct"):
        run_bilingual_epub_pipeline(source_epub_path=source, target_epub_path=target,
                                    output_path=source, aligner=LengthAligner())
    assert source.read_bytes() == before
