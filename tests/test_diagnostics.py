"""Structural evidence must survive edits, independent of the original planner's hints."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from lxml import html
import pytest

from benchmarks.structure_demo import write_example
from bookalign.decision_session import DecisionSession
from bookalign.diagnostic_html import render_diagnostics
from bookalign.diagnostics import diagnose_plan
from bookalign.epub.structure import extract_with_notes
from bookalign.gemini import GeminiBackend
from bookalign.plan import propose_plan
from tests.test_chapter_parts import FIRST, HEAD, NEXT, SECOND, _volumes


ROOT = Path(__file__).resolve().parents[1]


def _inspect(paths):
    (left, a), (right, b) = (extract_with_notes(p, language=lang) for p, lang in zip(paths, ("ja", "zh-Hant")))
    return left, right, {"source": a, "target": b}


def test_replay_chapter_drift_then_recheck_retained_notes_without_touching_input(tmp_path):
    ruby = "<ruby>空<rt>そら</rt></ruby>"
    notes = f"<p>注解</p><p>＊一　鳥。</p><p>＊二　{ruby}　晴天。</p><p>＊三　雲。</p>"
    callouts = f'<p>鳥<sup>＊一</sup>と{ruby}、雲<sup>＊三</sup>。</p>'
    target = '<p>敘述。<a href="#n" role="doc-noteref">1</a></p>'
    appendix = '<aside role="doc-footnote" id="n"><p>甲。</p><p>乙。</p></aside>'
    paths, _ = _volumes(tmp_path, [HEAD + FIRST + SECOND, NEXT + callouts, notes],
                        [HEAD + FIRST, SECOND, NEXT + target + appendix])
    originals = [p.read_bytes() for p in paths]
    a, b, scans = _inspect(paths)
    plan = propose_plan(a, b, keep_unmatched=True)
    old = {**plan, "unmatched": [], "jobs": [
        {"source": {"chapter_id": x.chapter_id}, "target": {"chapter_id": y.chapter_id},
         "job_id": "private" + str(i), "flags": ["approved"], "body_paragraphs": [1, 1]}
        for i, (x, y) in enumerate(zip(a.chapters, b.chapters))
    ]}
    assert len(old["jobs"]) == 3
    before = diagnose_plan(a, b, old, scans=scans)
    assert before["coverage"]["complete"]
    assert {f["code"] for f in before["findings"] if f["priority"] == "high"} == {
        "split_conflict", "chapter_conflict", "notes_as_body",
    }
    assert before["planned_questions"] == 0
    plan["unmatched"] = [{"chapter_id": "stale"}]
    saved = deepcopy(plan)
    after = diagnose_plan(a, b, plan, scans=scans)
    assert plan == saved and after["coverage"]["complete"]
    assert after["counts"] == {"info": 1, "review": 1}
    gap, seam = after["findings"]
    assert gap["code"] == "printed_gap" and gap["source"] == [[2, 2], [1, 4]]
    assert seam["code"] == "split_applied" and seam["evidence"]["boundary"] == 4
    assert after["notes"]["target"]["explicit"] == after["notes"]["target"]["explicit_links"] == 1
    text = json.dumps([before, after], ensure_ascii=False)
    assert all(s not in text for s in ("private", "stale", "chapter_id", "そら", "晴天", "桃花"))
    page = html.fromstring(render_diagnostics(a, b, after))
    assert page.xpath("//mark/ruby/rt/text()") == ["そら", "そら"]
    assert [p.read_bytes() for p in paths] == originals


def test_recheck_real_selection_and_reject_stale_or_overlapping_plans(tmp_path):
    paths, (a, b) = _volumes(tmp_path, [HEAD + FIRST + NEXT], [HEAD + FIRST, NEXT])
    sides = [{"chapter_id": c.chapter_id} for c in b.chapters]
    whole = {"chapter_id": a.chapters[0].chapter_id}
    plan = {"jobs": [{"source": whole, "target": sides[0]}]}
    r = diagnose_plan(a, b, plan)
    assert any(f["code"] == "multiple_chapters" and f["priority"] == "high" for f in r["findings"])
    plan["jobs"] = [{"source": {**whole, "end_para": 2}, "target": sides[0]},
                    {"source": {**whole, "start_para": 4}, "target": sides[1]}]
    r = diagnose_plan(a, b, plan)
    assert r["coverage"]["source"]["unselected_body"] == [{"spine": 0, "start_para": 3, "end_para": 3}]
    assert any(f["code"] == "partial_slice" for f in r["findings"])
    plan["jobs"][0]["source"]["end_para"] = 3
    assert diagnose_plan(a, b, plan)["coverage"]["complete"]
    plan["jobs"][0]["source"]["end_para"] = 4
    with pytest.raises(ValueError, match="Overlapping"):
        diagnose_plan(a, b, plan)
    with pytest.raises(ValueError, match="Changed source inventory"):
        diagnose_plan(a, b, {**plan, "source_inventory_id": "stale"})
    empty = diagnose_plan(a, b, {"jobs": []})
    assert empty["findings"][0]["code"] == "no_pairs" and not empty["coverage"]["complete"]


def test_markup_findings_group_broken_callouts_and_keep_prose(tmp_path):
    body = ('<p>早上。<!-- comment --><a role="doc-noteref" href="#fn1">1</a></p>'
            '<p>晚上。<a role="doc-noteref" href="#missing">2</a></p>'
            '<p>風。<a role="doc-noteref" href="#missing">2</a></p>'
            '<aside role="doc-footnote" id="fn1"><p>解释。</p></aside>'
            '<aside role="doc-footnote" id="unused"><p>无引用。</p></aside>')
    paths, _ = _volumes(tmp_path, [HEAD + body], [HEAD + FIRST])
    a, b, scans = _inspect(paths)
    plan = propose_plan(a, b)
    r = diagnose_plan(a, b, plan, scans=scans)
    problems = {f["code"]: f for f in r["findings"]}
    assert problems["note_broken_link"]["source"] == [[0, 2], [0, 3]]
    assert problems["note_orphan"]["source"] == [[0, 5]]
    assert r["jobs"][0]["source"]["body"] == 3 and "notes_as_body" not in problems
    plan["jobs"][0]["source"]["include_retained"] = False
    r = diagnose_plan(a, b, plan, scans=scans)
    assert next(f for f in r["findings"] if f["code"] == "notes_omitted")["source"] == [[0, 4], [0, 5]]
    plan["jobs"][0]["source"]["exclude_note_like"] = True
    r = diagnose_plan(a, b, plan, scans=scans)
    flagged = next(f for f in r["findings"] if f["code"] == "prose_as_notes")
    assert flagged["evidence"]["source_excluded"] == [1]


def test_cli_skill_replay_and_budget_do_not_change_proposed_or_existing_plan(tmp_path):
    paths = write_example(tmp_path)
    options = [*map(str, paths), "--source-lang", "en", "--target-lang", "zh"]
    plan = tmp_path / "slices.json"
    replay = ROOT / "benchmarks/structure_replay"

    def run(script, *args):
        return subprocess.run([sys.executable, *script, *options, *map(str, args)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    create = run(["-m", "bookalign.plan"], "--output", plan, "--diagnostics", tmp_path / "local.json")
    assert create.returncode == 0, create.stderr
    saved = plan.read_bytes()
    args = ["--check-plan", plan, "--dm", "gemini-replay", "--cache-dir", replay]
    report = tmp_path / "review.json"
    checked = run([str(ROOT / "skills/bookalign-labse/plan.py")], *args,
                  "--diagnostics", report, "--html", tmp_path / "review.html")
    assert checked.returncode == 0, checked.stderr
    r = json.loads(report.read_text(encoding="utf-8"))
    assert r["planned_questions"] == 2 and r["planned_requests"] == 1
    assert r["usage"]["requests"] == 0 and r["usage"]["cache_hits"] == 1
    assert [f["decision"]["choice"] for f in r["findings"] if "decision" in f] == ["consistent", "conflict"]
    assert "white owl" not in report.read_text(encoding="utf-8")
    assert "white owl" in (tmp_path / "review.html").read_text(encoding="utf-8")
    assert run(["-m", "bookalign.plan"], *args, "--diagnostics", plan).returncode != 0
    assert plan.read_bytes() == saved
    a, b = (extract_with_notes(p, language=l)[0] for p, l in zip(paths, ("en", "zh")))
    session = DecisionSession(GeminiBackend(), tmp_path / "empty", live=True, max_requests=0)
    declined = diagnose_plan(a, b, json.loads(saved), session=session)
    assert {f["decision"]["reason"] for f in declined["findings"] if "decision" in f} == {"budget"}
    assert declined["usage"]["requests"] == 0
    reviewed = json.loads((ROOT / "benchmarks/structure_reviewed.json").read_text(encoding="utf-8"))
    rechecked = diagnose_plan(a, b, reviewed, session=session)
    assert rechecked["coverage"]["complete"] and rechecked["planned_questions"] == 0
    assert [f["code"] for f in rechecked["findings"]] == ["split_manual", "middle_retained"]
