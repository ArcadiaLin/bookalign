"""The test backend and a fake HTTP transport never send data to a provider."""

from copy import deepcopy
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from bookalign.align.path import encode
from bookalign.alignment_json import save_alignment_result, load_alignment_result
from bookalign.benchmark import load_suite
from bookalign.decision_session import DecisionSession, JevBackend, cache_key
from bookalign.decisions import interpret, make_query, validate_answers
from bookalign.models.types import AlignedPair, AlignmentResult, Segment
from bookalign.review import plan_reviews, prioritize, review
from tests.test_benchmark import SUITE


FIX = ["t1", "omitted", "t2", "t3", "t4", "t5", "t6", "t8"]


def _case():
    return next(c for c in load_suite(SUITE) if c.name == "ja-mailbox")


def _alignment(case=None):
    case = case or _case()
    pairs = [
        AlignedPair([Segment(l, "", 1, i, None)], [Segment(r, "", 4, i, None)], 1.0)
        for i, (l, r) in enumerate(zip(case.source, case.target, strict=True))
    ]
    return AlignmentResult(pairs, case.language, case.target_language, "paragraph", score_kind="placeholder")


def _query(mode="links"):
    task, = plan_reviews(_alignment())
    return make_query(task.window, task.source, task.target, mode), task.window


def _answers(query, links=None, *, probability=0.94, valid=0.92):
    answers = {}
    for name, data in query.questions.items():
        if name == "valid":
            answers[name] = {"type": "noul", "noul": valid, "secret": "provider debug"}
        else:
            label = "p0" if name == "path" else (links or FIX)[int(name[1:]) - 1]
            options = data["criteria"]
            assert label in options
            probs = {k: probability if k == label else (1 - probability)/(len(options) - 1)
                     for k in options}
            answers[name] = {"type": "choice", "probabilities": probs, "choice": label,
                             "unexpected": "provider debug"}
    return answers


class FakeBackend:
    provider = "fake"
    model = "local-test-v1"
    max_tokens_per_request = 100
    usd_per_million = "0.042"

    def __init__(self):
        self.queries = []

    def decide(self, query):
        self.queries.append(query)
        return {"model": self.model, "usage": {"input_tokens": 60},
                "answers": _answers(query), "unknown": "provider debug"}


def test_local_plan_excludes_locked_pairs_chapter_and_slice_boundaries(tmp_path):
    alignment = _alignment()
    for p in alignment.pairs:
        p.score = 0.01
    alignment.score_kind = "path_margin"
    alignment.pairs[2].locked = True
    for p in alignment.pairs[4:]:
        p.job_id = "other"
    for p in alignment.pairs[6:]:
        p.target[0].chapter_idx = 8
    saved = save_alignment_result(alignment, tmp_path / "input.json")
    reloaded = load_alignment_result(saved)
    assert reloaded == alignment
    report = review(reloaded)
    assert [w["pairs"] for w in report["windows"]] == [[0, 2], [3, 4], [4, 6], [6, 8]]
    assert report["locked_pairs"] == 1
    assert report["usage"]["requests"] == 0
    assert report["planned_requests"] == 4
    assert report["planned_questions"] == 11
    assert all(w["reason"] == "local_only" for w in report["windows"])
    assert all(s not in json.dumps(report, ensure_ascii=False) for s in _case().source + _case().target)


def test_input_is_scoped_and_a_full_path_can_be_advised_without_editing_the_book(tmp_path):
    original = _alignment()
    original.pairs[0].locked = True
    task, = plan_reviews(original)
    query = make_query(task.window, task.source, task.target, "paths")
    assert _case().source[0] not in query.state["source"].values()
    assert set(query.questions) == {"valid", "path"}
    assert interpret(query, _answers(query), task.window, 0.85)["status"] == "agree"

    before = deepcopy(original)
    result = review(original, mode="paths", session=DecisionSession(FakeBackend(), tmp_path, live=True))
    assert result["counts"] == {"agree": 1}
    assert original == before


def test_links_reconstruct_gold_and_cached_replay_is_free_and_text_free(tmp_path):
    original = _alignment()
    before = deepcopy(original)
    backend = FakeBackend()
    session = DecisionSession(backend, tmp_path, live=True)
    report = review(original, session=session)
    assert original == before
    window, = report["windows"]
    assert window["suggested_path"] == encode(_case().gold[0])
    assert window["status"] == "suggest" and window["origin"] == "live"
    assert report["usage"]["questions"] == 9
    assert report["usage"]["input_tokens"] == 60
    assert report["usage"]["estimated_usd"] == pytest.approx(60 * 0.042 / 1_000_000)
    assert report["usage"]["unconfirmed_reserved_tokens"] == 0
    cache, = tmp_path.glob("*.json")
    data = json.dumps(report, ensure_ascii=False) + json.dumps(json.loads(cache.read_text()), ensure_ascii=False)
    for s in ["provider debug", *_case().source, *_case().target]:
        assert s not in data

    replay = review(original, session=DecisionSession(backend, tmp_path), threshold=0.99)
    assert replay["counts"] == {"review": 1}
    assert replay["windows"][0]["reason"] == "uncertain_window"
    assert replay["usage"]["requests"] == replay["usage"]["estimated_usd"] == 0
    assert replay["usage"]["cache_hits"] == 1
    assert replay["usage"]["replayed_input_tokens"] == 60
    assert len(backend.queries) == 1


@pytest.mark.parametrize("links,probability,valid,reason", [
    (FIX, 0.6, 1, "uncertain_choice"),
    (FIX, 1, 0.5, "uncertain_window"),
    (["unclear"] + FIX[1:], 1, 1, "missing_option"),
    (["omitted"] * 8, 1, 1, "no_links"),
    (["t2", "t1"] + FIX[2:], 1, 1, "incompatible_links"),
])
def test_abstain_on_uncertainty_or_invalid_path(links, probability, valid, reason):
    query, window = _query()
    answers = _answers(query, links, probability=probability, valid=valid)
    decision = interpret(query, validate_answers(query.questions, answers), window, 0.85)
    assert decision["status"] == "review"
    assert decision["reason"] == reason
    assert "suggested_path" not in decision


@pytest.mark.parametrize("error", ["missing", "extra", "prob", "type", "choice", "sum", "options", "nan", "bool"])
def test_untrusted_answers_fail_validation(error):
    query, _ = _query()
    answers = _answers(query)
    if error == "missing":
        answers.pop("valid")
    if error == "extra":
        answers["strange"] = {}
    if error == "type":
        answers["s1"]["type"] = "other"
    if error == "prob":
        answers["valid"]["noul"] = 1.01
    if error == "choice":
        answers["s1"]["choice"] = "t2"
    if error == "sum":
        answers["s1"]["probabilities"]["t1"] = 0.89
    if error == "options":
        answers["s1"]["probabilities"]["other"] = 0.0
    if error == "nan":
        answers["valid"]["noul"] = float("nan")
    if error == "bool":
        answers["valid"]["noul"] = True
    with pytest.raises(ValueError):
        validate_answers(query.questions, answers)


@pytest.mark.parametrize("limits", [
    {"max_requests": 0}, {"max_input_tokens": 99}, {"max_usd": "0.00000419"},
])
def test_budget_denied_before_any_call(tmp_path, limits):
    backend = FakeBackend()
    session = DecisionSession(backend, tmp_path, live=True, **limits)
    assert session.ask(_query()[0])["reason"] == "budget"
    assert not backend.queries
    assert session.summary()["requests"] == 0


def test_capacity_released_after_measured_usage_and_budgets_apply_to_the_whole_run(tmp_path):
    backend = FakeBackend()
    session = DecisionSession(backend, tmp_path, live=True, max_input_tokens=160)
    query, _ = _query()
    assert session.ask(query)["origin"] == "live"
    assert session.ask(query)["origin"] == "cache"
    assert session.ask(replace(query, state={"a": 1}))["origin"] == "live"
    assert session.ask(replace(query, state={"a": 2}))["reason"] == "budget"
    assert session.summary()["requests"] == 2
    assert session.summary()["input_tokens"] == 120
    assert session.summary()["cache_hits"] == 1


def test_cache_keys_and_invalid_cache_never_trigger_a_live_request(tmp_path):
    backend = FakeBackend()
    query, _ = _query()
    key = cache_key(backend, query)
    assert cache_key(backend, replace(query, state={"new": "text"})) != key
    assert cache_key(backend, replace(query, original=((1, 2),))) != key
    assert cache_key(backend, replace(query, questions={"new": {}})) != key
    backend.model = "local-test-v2"
    assert cache_key(backend, query) != key
    backend.model = "local-test-v1"
    assert DecisionSession(backend, tmp_path).ask(query)["reason"] == "cache_miss"
    (tmp_path / f"{key}.json").write_text("not JSON")
    assert DecisionSession(backend, tmp_path, live=True).ask(query)["reason"] == "invalid_cache"
    assert not backend.queries


@pytest.mark.parametrize("case", ["timeout", "bad_model", "bad_usage", "bad_options"])
def test_failure_stops_later_remote_calls_even_if_requests_remain(tmp_path, case):
    class Broken(FakeBackend):
        def decide(self, query):
            if case == "timeout":
                raise TimeoutError("secret credential")
            payload = super().decide(query)
            if case == "bad_model":
                payload["model"] = "wrong"
            if case == "bad_usage":
                payload["usage"]["input_tokens"] = True
            if case == "bad_options":
                payload["answers"].pop("s1")
            return payload

    session = DecisionSession(Broken(), tmp_path, live=True)
    query, _ = _query()
    first = session.ask(query)
    assert first["reason"] == "backend_error" and "secret" not in str(first)
    assert session.ask(query)["reason"] == "backend_stopped"
    assert session.summary()["requests"] == session.summary()["failures"] == 1
    assert session.summary()["unconfirmed_reserved_tokens"] == (100 if case in ("bad_usage", "timeout") else 0)
    assert not list(tmp_path.glob("*.json"))


def test_jev_transport_uses_pinned_version_limited_text_and_no_redirect(monkeypatch, tmp_path):
    query, _ = _query()
    backend = JevBackend()
    calls = []

    class OfflineTransport:
        def open(self, request, timeout):
            calls.append(request.full_url)
            assert request.full_url == "https://api.typesafe.ai/v1/systemone"
            assert request.get_header("Authorization") == "Bearer test-credential"
            assert timeout == 30
            assert json.loads(request.data) == {
                "model": backend.model, "state": query.state, "questions": query.questions,
            }
            return BytesIO(json.dumps({"model": backend.model, "answers": _answers(query),
                                       "usage": {"input_tokens": 800}}).encode())

    def stub(handler):
        assert handler.redirect_request() is None
        return OfflineTransport()

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-credential")
    monkeypatch.setattr("bookalign.decision_session.build_opener", stub)
    session = DecisionSession(backend, tmp_path, live=True)
    huge = replace(query, state={"s": "书" * 10000})
    assert session.ask(huge)["reason"] == "oversized_window"
    assert session.ask(query)["origin"] == "live"
    assert len(calls) == 1
    assert "test-credential" not in next(tmp_path.glob("*.json")).read_text()
    assert session.summary()["estimated_usd"] == pytest.approx(0.0000336)


def test_sparse_review_visits_whole_book_before_exhausting_early_chapters():
    alignment = _alignment()
    alignment.pairs = [replace(p, job_id=str(n)) for n in range(9) for p in alignment.pairs]
    tasks = list(prioritize(plan_reviews(alignment)))
    assert [t.start for t in tasks[:3]] == [32, 16, 56]
    assert len({t.start for t in tasks}) == 9


def test_cli_replay_and_default_mode_never_open_a_socket_or_modify_the_input(tmp_path):
    original = save_alignment_result(_alignment(), tmp_path / "book.json")
    before = original.read_bytes()
    driver = (
        "import sys; from bookalign.review import main; "
        "sys.addaudithook(lambda event, args: sys.exit(99) if event.startswith('socket.') else None); main()"
    )
    for args, reason in [([], "local_only"), (["--dm", "replay"], "cache_miss")]:
        report = tmp_path / "report.json"
        subprocess.run([sys.executable, "-c", driver, str(original), "--output", str(report), *args], check=True)
        assert json.loads(report.read_text())["windows"][0]["reason"] == reason
        assert original.read_bytes() == before
    assert not (tmp_path / "decision-cache").exists()


def test_standalone_skill_and_core_produce_identical_plans(tmp_path):
    source = save_alignment_result(_alignment(), tmp_path / "book.json")
    standalone = Path(__file__).resolve().parents[1] / "skills/bookalign-labse/review.py"
    output = tmp_path / "review.json"
    subprocess.run([sys.executable, str(standalone), str(source), "--output", str(output)],
                   cwd=tmp_path, check=True)
    result = json.loads(output.read_text())
    assert result.pop("alignment_sha256")
    assert result == json.loads(json.dumps(review(_alignment())))
