import json

import pytest

from benchmarks.review_budget import curve
from bookalign.benchmark import load_suite
from bookalign.decision_session import DecisionSession, JevBackend
from bookalign.decisions import make_query
from bookalign.review import plan_reviews
from tests.test_benchmark import SUITE
from tests.test_decisions import _alignment, _answers, _case


def test_curve_uses_production_order_and_reports_an_upper_bound_instead_of_model_quality():
    cases = load_suite(SUITE)
    report = curve(cases, caps=[0, 1, 2, 20])
    rows = report["rows"]
    assert report["evaluation"] == "oracle_reachable"
    assert report["live_requests"] == 0
    assert all(row["windows_selected"] <= row["request_cap"] for row in rows)
    assert rows[0]["source_errors"] == rows[-1]["source_fixes"] == 11
    assert rows[-1]["source_regressions"] == rows[-1]["source_errors"] == 0
    assert rows[-1]["source_errors"] < curve(cases, caps=[20], mode="paths")["rows"][0]["source_errors"]
    assert _case().source[0] not in json.dumps(report, ensure_ascii=False)
    assert curve(cases, shuffle_seed=42) == curve(cases, shuffle_seed=42)


@pytest.mark.parametrize("right", [True, False])
def test_replay_measures_both_correct_and_harmful_proposals_without_network(monkeypatch, tmp_path, right):
    case = _case()
    task, = plan_reviews(_alignment())
    query = make_query(task.window, case.source, case.target)
    # Supply offline fixtures covering one beneficial and one harmful intervention.
    def fixture(self, q):
        links = None if right else ["omitted", "t2", "t3", "t4", "t5", "t6", "t7", "t8"]
        return {"model": self.model, "usage": {"input_tokens": 456}, "answers": _answers(q, links)}

    monkeypatch.setattr(JevBackend, "decide", fixture)
    DecisionSession(JevBackend(), tmp_path, live=True).ask(query)
    monkeypatch.setattr(JevBackend, "decide", lambda *args: pytest.fail("Network forbidden"))
    result = curve([case], cache_dir=tmp_path, caps=[0, 1])
    assert result["evaluation"] == "cache_replay"
    assert result["rows"][0]["cache_hits"] == 0
    row = result["rows"][1]
    assert row["cache_hits"] == 1 and row["cached_input_tokens"] == 456
    assert row["source_fixes"] == (6 if right else 0)
    assert row["source_regressions"] == (0 if right else 1)
    assert result["live_requests"] == 0


def test_cache_miss_does_not_use_the_reference_as_a_fallback(tmp_path):
    stats = curve([_case()], caps=[1], cache_dir=tmp_path)["rows"][0]
    assert stats["cache_hits"] == stats["source_fixes"] == 0
    assert stats["source_errors"] == 6
    blocked = curve([_case()], caps=[1], max_bytes=100)["rows"][0]
    assert blocked["request_bytes"] == 0
    assert blocked["source_errors"] == 6
