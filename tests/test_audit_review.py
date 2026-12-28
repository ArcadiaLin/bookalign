"""Audit mode groups independent yes/no questions. These tests never contact a provider."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from benchmarks.review_budget import curve
from bookalign.alignment_json import save_alignment_result
from bookalign.decision_session import DecisionSession, JevBackend
from bookalign.review import review, write_review_artifacts
from tests.test_decisions import _alignment, _case


class AuditBackend(JevBackend):
    def __init__(self):
        self.queries = []

    def decide(self, query):
        assert query.mode == "audit"
        assert not query.original
        assert set(query.state) == set(query.questions)
        assert all(q["type"] == "noul" for q in query.questions.values())
        self.queries.append(query)
        return {"model": self.model, "usage": {"input_tokens": 500}, "answers": {
            name: {"type": "noul", "noul": [0.03, 0.52, 0.98][i % 3], "debug": "do not store"}
            for i, name in enumerate(query.questions)
        }}


def _many(n):
    alignment = _alignment()
    alignment.pairs = [
        replace(p, job_id=f"job-{k}", target=[replace(p.target[0])],
                source=[replace(p.source[0], text=f"original-{k} " + p.source[0].text)])
        for k in range(n) for p in alignment.pairs
    ]
    return alignment


def test_audit_groups_prioritized_windows_and_never_proposes_a_correction(tmp_path):
    alignment = _many(9)
    before = deepcopy(alignment)
    backend = AuditBackend()
    report = review(alignment, mode="audit", session=DecisionSession(backend, tmp_path, live=True))
    assert report["planned_requests"] == report["usage"]["requests"] == len(backend.queries) == 3
    assert report["planned_questions"] == report["usage"]["questions"] == 9
    assert [len(q.questions) for q in backend.queries] == [4, 4, 1]
    assert report["planned_request_bytes"] == sum(backend.request_bytes(q) for q in backend.queries)
    assert report["usage"]["input_tokens"] == 1500
    assert report["counts"] == {"flag": 5, "agree": 2, "review": 2}
    assert alignment == before
    for w in report["windows"]:
        assert "suggested_path" not in w and "input_tokens" not in w
        assert w["rank"] == 4 * (w["request"] - 1) + int(w["question"][1:])
        actual = backend.queries[w["request"] - 1].state[w["question"]]
        assert actual[0]["source"] == [alignment.pairs[w["pairs"][0]].source[0].text]
    stored = json.dumps(report, ensure_ascii=False) + "".join(f.read_text() for f in tmp_path.glob("*.json"))
    assert "original-" not in stored and "do not store" not in stored
    again = review(alignment, mode="audit", threshold=0.99, session=DecisionSession(backend, tmp_path))
    assert again["counts"] == {"review": 9}
    assert again["usage"]["cache_hits"] == 3 and again["usage"]["requests"] == 0
    assert again["usage"]["replayed_input_tokens"] == 1500
    assert len(backend.queries) == 3
    different = review(alignment, mode="links", session=DecisionSession(backend, tmp_path))
    assert different["usage"]["cache_hits"] == 0


def test_budget_and_failure_leave_entire_batches_unresolved(tmp_path):
    backend = AuditBackend()
    report = review(_many(7), mode="audit", audit_batch_size=3,
                    session=DecisionSession(backend, tmp_path, live=True, max_requests=1))
    assert report["usage"]["requests"] == 1 and report["usage"]["questions"] == 3
    assert sum(w.get("reason") == "budget" for w in report["windows"]) == 4

    class Broken(AuditBackend):
        def decide(self, query):
            response = super().decide(query)
            del response["answers"]["w1"]
            return response

    broken = Broken()
    failed = review(_many(5), mode="audit", session=DecisionSession(broken, tmp_path, live=True))
    assert len(broken.queries) == 1 and failed["counts"] == {"review": 5}
    assert sum(w.get("reason") == "backend_error" for w in failed["windows"]) == 4
    assert sum(w.get("reason") == "backend_stopped" for w in failed["windows"]) == 1


def test_packing_skips_a_single_oversized_window_but_keeps_shorter_neighbors(tmp_path):
    alignment = _many(4)
    for index, count in enumerate([5000, 10000, 5000, 5000]):
        alignment.pairs[index*8].target[0].text = "山" * count
    backend = AuditBackend()
    report = review(alignment, mode="audit", session=DecisionSession(backend, tmp_path, live=True))
    assert report["planned_requests"] == 4
    assert report["usage"]["requests"] == 3
    assert report["windows"][1]["reason"] == "oversized_window"
    assert all(backend.accepts(q) for q in backend.queries)
    assert all("山" * 10000 not in json.dumps(q.state, ensure_ascii=False) for q in backend.queries)


def test_only_flagged_windows_reach_agent_excerpts(tmp_path):
    source = save_alignment_result(_many(3), tmp_path / "alignment.json")
    output, page = tmp_path / "audit.json", tmp_path / "audit.html"
    backend = AuditBackend()
    _, report = write_review_artifacts(source, output, page, mode="audit",
                                       session=DecisionSession(backend, tmp_path / "cache", live=True))
    only = next(w for w in report["windows"] if w["status"] == "flag")
    script = Path(__file__).resolve().parents[1] / "skills/bookalign-labse/scripts/inspect_review.py"
    excerpt = json.loads(subprocess.check_output(
        [sys.executable, str(script), str(source), str(output), "--flags-only", "--max-chars", "0"],
        cwd=tmp_path,
    ))
    assert excerpt["total"] == 1 and excerpt["windows"][0]["id"] == only["id"]
    assert excerpt["windows"][0]["agreement_probability"] == 0.03
    assert "original-" not in json.dumps(excerpt)
    assert '"agreement_probability":0.03' in page.read_text(encoding="utf-8")


@pytest.mark.parametrize("size", [0, 9, True, 2.5])
def test_bad_audit_size(size):
    with pytest.raises(ValueError, match="batch size"):
        review(_alignment(), mode="audit", audit_batch_size=size)


def test_budget_curve_reports_audit_scope_and_replayed_errors_separately(tmp_path):
    cases = [replace(_case(), name=str(k)) for k in range(3)]
    planning = curve(cases, mode="audit", caps=[0, 1])
    assert planning["evaluation"] == "audit_coverage"
    zero, row = planning["rows"]
    assert zero["windows_selected"] == 0
    assert row["windows_selected"] == row["unanswered_windows"] == 3
    assert row["source_errors_seen"] == planning["original_source_errors"] == 18
    assert row["requests_selected"] == 1 and row["questions"] == 3
    assert "source_fixes" not in row and row["audit_counts"] == {}

    aligned = _alignment()
    aligned.pairs = [replace(p, job_id=str(i)) for i in range(3) for p in aligned.pairs]
    review(aligned, mode="audit", session=DecisionSession(AuditBackend(), tmp_path, live=True))
    replay = curve(cases, mode="audit", caps=[1], cache_dir=tmp_path)["rows"][0]
    assert replay["unanswered_windows"] == 0 and replay["cache_hits"] == 1
    assert replay["audit_counts"] == {"flag_wrong": 1, "review_wrong": 1, "agree_wrong": 1}
