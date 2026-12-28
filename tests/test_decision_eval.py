"""Regression test for a recorded Gemini session on original, labelled text."""

import json
from pathlib import Path
import subprocess
import sys

from lxml import html
import pytest

from benchmarks.decision_eval import fixtures, score
from bookalign.alignment_json import save_alignment_result
from bookalign.decision_session import DecisionSession
from bookalign.gemini import GeminiBackend
from bookalign.review import write_review_artifacts

ROOT = Path(__file__).resolve().parents[1]
RECORDING = ROOT / "benchmarks/gemini_replay"


def test_recorded_decisions_replay_without_network_or_ground_truth(tmp_path, monkeypatch):
    monkeypatch.setattr("bookalign.gemini.build_opener", lambda *args: pytest.fail("unexpected network"))
    alignment, windows = fixtures()
    source = save_alignment_result(alignment, tmp_path / "test.json")
    before = source.read_bytes()
    report_file, page = tmp_path / "report.json", tmp_path / "review.html"
    _, report = write_review_artifacts(
        source, report_file, page, mode="cascade", followup_batch_size=4,
        session=DecisionSession(GeminiBackend(), RECORDING),
    )
    usage = report["usage"]
    assert usage["requests"] == usage["estimated_usd"] == 0
    assert usage["cache_hits"] == report["planned_requests"] == 6
    assert report["planned_questions"] == 65 and usage["replayed_input_tokens"] == 13434
    assert report["planned_followups"] == 3 and report["followup_windows"] == 9
    assert source.read_bytes() == before
    metrics = score(windows, report)
    assert round(metrics["agreement_brier"], 4) == 0.1412
    counts = metrics["counts"]
    assert counts["wrong"] == counts["correct"] == 6
    assert counts["below_half_wrong"] == 6 and counts["below_half_correct"] == 3
    assert counts["alternative"] == counts["alternative_exact"] == 6 and "suggested" not in counts
    assert counts["alternative_source_fixes"] == 14 and counts["alternative_source_regressions"] == 0
    payload = json.loads(html.fromstring(page.read_text(encoding="utf-8")).get_element_by_id("data").text)
    assert sum("alternative_path" in w for w in payload["windows"]) == 6
    assertion = subprocess.check_output(
        [sys.executable, "-m", "benchmarks.decision_eval", str(source), "--report", str(report_file)]
    )
    assert json.loads(assertion)["counts"] == counts
    script = ROOT / "skills/bookalign-labse/scripts/inspect_review.py"
    flags = json.loads(subprocess.check_output(
        [sys.executable, str(script), str(source), str(report_file), "--flags-only", "--max-chars", "0"],
        cwd=tmp_path,
    ))
    assert flags["total"] == 6
    assert "alternative_path" in flags["windows"][0] and "source" not in flags["windows"][0]
    low = json.loads(subprocess.check_output(
        [sys.executable, str(script), str(source), str(report_file),
         "--below-agreement", "0.5", "--limit", "3", "--max-chars", "0"],
        cwd=tmp_path,
    ))
    assert low["total"] == 9 and low["unscored"] == 0
    assert [w["agreement_probability"] for w in low["windows"]] == sorted(
        w["agreement_probability"] for w in report["windows"]
    )[:3]
    assert not any(case.name in report_file.read_text() for case, draft in windows.values())
    for changed in ([report["windows"][0]] * 2, report["windows"][:-1]):
        with pytest.raises(ValueError):
            score(windows, {**report, "windows": changed})
