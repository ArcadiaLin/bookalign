"""A cascade can use more context for suspects, never mutate the book or bypass a cap."""

from copy import deepcopy
import json

import pytest

from bookalign.decision_session import DecisionSession
from bookalign.decisions import interpret_followup, make_followup_query
from bookalign.gemini import GeminiBackend
from bookalign.review import plan_reviews, review
from tests.test_audit_review import _many
from tests.test_decisions import _alignment, _answers, FakeBackend, FIX


class CascadeBackend(FakeBackend):
    def decide(self, query):
        if query.mode == "audit":
            self.queries.append(query)
            return {"model": self.model, "usage": {"input_tokens": 60}, "answers": {
                k: {"type": "noul", "noul": (0.32, 0.5, 0.03, 0.96)[i]}
                for i, k in enumerate(query.questions)
            }}
        return super().decide(query)


def test_screen_before_followups_and_share_spend_and_cache(tmp_path):
    alignment = _many(4)
    original = deepcopy(alignment)
    backend = CascadeBackend()
    session = DecisionSession(backend, tmp_path, live=True, max_requests=2)
    report = review(alignment, mode="cascade", session=session)
    assert report["planned_requests"] == 3 and report["planned_followups"] == 2
    assert report["followup_windows"] == 2
    assert report["usage"]["requests"] == 2 and report["usage"]["input_tokens"] == 120
    assert report["usage"]["questions"] == 13 and report["planned_questions"] == 22
    assert [q.mode for q in backend.queries] == ["audit", "links"]
    rows = {w["agreement_probability"]: w for w in report["windows"]}
    assert rows[0.03]["status"] == "suggest" and "reason" not in rows[0.03]
    assert rows[0.32]["followup"]["reason"] == "budget"
    assert rows[0.32]["status"] == "review" and "suggested_path" not in rows[0.32]
    assert rows[0.96]["status"] == "agree" and rows[0.5]["status"] == "review"
    assert "followup" not in rows[0.5] and "followup" not in rows[0.96]
    assert alignment == original
    replay = review(alignment, mode="cascade", session=DecisionSession(backend, tmp_path))
    assert replay["usage"]["cache_hits"] == 2 and replay["usage"]["requests"] == 0
    assert sum(w.get("followup", {}).get("reason") == "cache_miss" for w in replay["windows"]) == 1
    assert "original-" not in json.dumps(replay, ensure_ascii=False)
    assert all("original-" not in p.read_text() for p in tmp_path.glob("*.json"))


def test_no_audit_answers_no_charges_for_followups(tmp_path):
    for session in (None, DecisionSession(GeminiBackend(), tmp_path)):
        result = review(_many(4), session=session, mode="cascade")
        assert result["planned_requests"] == 1 and result["planned_followups"] == 0
        assert result["usage"]["requests"] == 0 and result["counts"] == {"review": 4}


def test_size_limit_splits_groups_and_uses_short_labels_before_calling(tmp_path):
    class Small(CascadeBackend):
        def accepts(self, query):
            return query.mode == "audit" or (
                query.mode == "links" and query.questions["s1"]["criteria"]["t1"] == "T1"
            )

    backend = Small()
    session = DecisionSession(backend, tmp_path, live=True)
    result = review(_many(4), mode="cascade", followup_batch_size=4, session=session)
    assert result["planned_followups"] == result["followup_windows"] == 2
    assert all(backend.accepts(q) for q in backend.queries)
    assert all(w["followup"]["options"] == "labels" for w in result["windows"] if "followup" in w)


def test_alternatives_do_not_count_as_suggestions_and_conflicts_stay_open():
    task, = plan_reviews(_alignment())
    query = make_followup_query(task.window, task.source, task.target)
    for probability, valid in ((0.7, 0.9), (0.9, 0.4)):
        answers = _answers(query, probability=probability, valid=valid)
        result = interpret_followup(query, answers, task.window, 0.85)
        assert result["status"] == "review" and "alternative_path" in result and "suggested_path" not in result
    for choices, probability in ((FIX, 0.5), (["omitted"] * 8, 0.9), (["unclear"] * 8, 0.9),
                                 (["t2", "t1", *FIX[2:]], 0.9)):
        answers = _answers(query, choices, probability=probability, valid=0.6)
        result = interpret_followup(query, answers, task.window, 0.85)
        assert "alternative_path" not in result and "suggested_path" not in result
    original = _answers(query, [f"t{i}" for i in range(1, 9)])
    result = interpret_followup(query, original, task.window, 0.85)
    assert result["status"] == "review" and result["reason"] == "conflicting_decisions"


@pytest.mark.parametrize("size", [0, -1, 5, True, 3.5])
def test_invalid_followup_limit(size):
    with pytest.raises(ValueError, match="batch size"):
        review(_alignment(), mode="cascade", followup_batch_size=size)
