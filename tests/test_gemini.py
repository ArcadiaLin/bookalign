"""Google Decisions API contract and opt-in handling. No credentials or network required."""

from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler

import pytest

from bookalign.decision_session import DecisionSession, JevBackend, cache_key
from bookalign.decisions import make_followup_query
from bookalign.gemini import GeminiBackend
from bookalign.review import plan_reviews, review
from tests.test_decisions import _alignment, _answers, _case, _query


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in ("GEMINI_API_KEY", "GEMINI_PROXY", "GEMINI_DECISION_ENDPOINT", "GEMINI_DECISION_MODEL"):
        monkeypatch.delenv(name, raising=False)


def test_transport_uses_scoped_settings_and_normalizes_real_response_shape(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "\ufeff# local settings\nexport GEMINI_API_KEY = 'test-only' # ignored\n"
        "GEMINI_PROXY=http://127.0.0.1:7890\n"
        f"GEMINI_DECISION_MODEL={GeminiBackend.model}\nGEMINI_DECISION_ENDPOINT={GeminiBackend.endpoint}\n"
        "UNRELATED_SECRET=do-not-read\n", encoding="utf-8",
    )
    monkeypatch.setenv("GEMINI_API_KEY", "without-file")
    backend = GeminiBackend.from_environment(env)
    assert os.environ["GEMINI_API_KEY"] == "without-file"
    assert "GEMINI_PROXY" not in os.environ
    calls = []
    task, = plan_reviews(_alignment())
    query = make_followup_query(task.window, task.source, task.target)
    assert cache_key(backend, query) != cache_key(JevBackend(), query)
    assert cache_key(backend, query) != cache_key(backend, _query()[0])
    assert set(json.loads(JevBackend()._body(query))["questions"]["valid"]["criteria"]) == {"true", "false"}

    class Transport:
        def open(self, request, timeout):
            calls.append(request.full_url)
            assert request.full_url == "https://generativelanguage.googleapis.com/v1beta/decisions"
            assert request.get_header("X-goog-api-key") == "test-only"
            assert request.get_method() == "POST" and timeout == 30
            payload = json.loads(request.data)
            assert payload["model"] == "gemini-decision-1"
            assert json.loads(payload["input"]) == query.state
            assert payload["questions"] == query.questions
            assert set(payload["questions"]["valid"]["criteria"]) == {"true_description", "false_description"}
            assert len(request.data) == backend.request_bytes(query)
            return BytesIO(json.dumps({"answers": _answers(query),
                                       "usage": {"total_input_tokens": 228, "total_output_tokens": 0,
                                                 "total_tokens": 228}}).encode())

    def opener(no_redirect, proxy):
        assert no_redirect.redirect_request() is None
        assert isinstance(proxy, ProxyHandler)
        assert proxy.proxies == {"https": "http://127.0.0.1:7890"}
        return Transport()

    monkeypatch.setattr("bookalign.gemini.build_opener", opener)
    cache = tmp_path / "cache"
    session = DecisionSession(backend, cache, live=True)
    assert session.ask(replace(query, state={"text": "长" * 10000}))["reason"] == "oversized_window"
    assert session.ask(query)["origin"] == "live"
    assert session.summary()["input_tokens"] == 228
    assert session.summary()["estimated_usd"] == pytest.approx(0.0000228)
    assert DecisionSession(GeminiBackend(), cache).ask(query)["origin"] == "cache"
    assert len(calls) == 1
    saved = next(cache.glob("*.json")).read_text(encoding="utf-8")
    assert all(value not in saved for value in ("test-only", "do-not-read", "debug", task.source[0]))


@pytest.mark.parametrize("setting", [
    "GEMINI_API_KEY=", "GEMINI_API_KEY='broken", "GEMINI_API_KEY=bad key",
    "GEMINI_DECISION_ENDPOINT=https://example.org", "GEMINI_DECISION_MODEL=other",
    "GEMINI_PROXY=http://user:pass@127.0.0.1:7777", "GEMINI_PROXY=http://[invalid",
    "GEMINI_PROXY=http://127.0.0.1:password", "GEMINI_PROXY=ftp://example.org",
])
def test_invalid_live_settings_stop_before_connecting(tmp_path, setting):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=private\n" + setting, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        GeminiBackend.from_environment(env)
    assert all(x not in str(exc.value) for x in ("private", "broken", "password", "example.org"))


@pytest.mark.parametrize("limit", [
    {"max_requests": 0}, {"max_usd": "0.01"}, {"max_input_tokens": 262143},
])
def test_gemini_reserves_full_context_before_sending(tmp_path, limit):
    session = DecisionSession(GeminiBackend(), tmp_path, live=True, **limit)
    assert session.ask(_query()[0])["reason"] == "budget"
    assert session.summary()["requests"] == 0


def test_budget_evaluation_can_replay_gemini_without_credentials_or_live_requests(tmp_path):
    from benchmarks.review_budget import curve

    query, _ = _query()
    backend = GeminiBackend()
    key = cache_key(backend, query)
    (tmp_path / f"{key}.json").write_text(json.dumps({
        "key": key, "model": backend.model, "input_tokens": 945, "answers": _answers(query),
    }))
    replay = curve([_case()], cache_dir=tmp_path, caps=[1], backend_name="gemini")
    assert replay["live_requests"] == 0 and replay["model"] == backend.model
    assert replay["rows"][0]["cache_hits"] == 1 and replay["rows"][0]["cached_input_tokens"] == 945
    assert curve([_case()], cache_dir=tmp_path, caps=[1])["rows"][0]["cache_hits"] == 0


def test_preflight_rejects_file_conflicts_before_live_requests(tmp_path):
    from bookalign.alignment_json import save_alignment_result
    from bookalign.review import write_review_artifacts

    path = save_alignment_result(_alignment(), tmp_path / "book.json")
    before = path.read_bytes()
    output = tmp_path / "report.json"
    for report, html, cache in (
        (path, None, tmp_path), (tmp_path, None, tmp_path), (output, output / "report.html", tmp_path),
        (output, None, path), (output, None, output), (output, output, tmp_path),
    ):
        session = DecisionSession(GeminiBackend(), cache, live=True)
        with pytest.raises(ValueError):
            write_review_artifacts(path, report, html, session=session)
        assert session.calls == 0
    assert not output.exists() and path.read_bytes() == before


def test_an_output_cannot_be_a_hard_link_to_an_input(tmp_path):
    from bookalign.output_paths import check_outputs

    path, alias = tmp_path / "input", tmp_path / "output"
    path.write_bytes(b"keep")
    try:
        alias.hardlink_to(path)
    except OSError:
        pytest.skip("Test directory does not support hard links")
    with pytest.raises(ValueError, match="not overwrite"):
        check_outputs([path], [alias])


@pytest.mark.parametrize("bad", ["http", "invalid_total", "unexpected_output", "missing_usage", "model"])
def test_failures_stop_spending_without_reporting_body(tmp_path, monkeypatch, bad):
    class Transport:
        def open(self, request, timeout):
            if bad == "http":
                raise HTTPError(request.full_url, 429, "private details", {}, None)
            data = {"answers": {}, "usage": {"total_input_tokens": 100}}
            if bad == "invalid_total":
                data["usage"]["total_tokens"] = 300
            if bad == "unexpected_output":
                data["usage"]["total_output_tokens"] = 2
            if bad == "missing_usage":
                del data["usage"]
            if bad == "model":
                data["model"] = "unknown"
            return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr("bookalign.gemini.build_opener", lambda *args: Transport())
    session = DecisionSession(GeminiBackend(key="private"), tmp_path, live=True)
    result = review(_alignment(), session=session)
    assert session.ask(_query()[0])["reason"] == "backend_stopped"
    assert result["usage"]["requests"] == result["usage"]["failures"] == 1
    assert "private" not in json.dumps(result)
    if bad == "http":
        assert result["usage"]["http_status"] == 429
    if bad != "model":
        assert result["usage"]["unconfirmed_reserved_tokens"] == 262144


@pytest.mark.parametrize("dm", ["off", "replay", "gemini-replay"])
def test_cli_never_reads_dotenv_or_opens_network_implicitly(tmp_path, dm):
    from bookalign.alignment_json import save_alignment_result

    path = save_alignment_result(_alignment(), tmp_path / "book.json")
    settings = tmp_path / ".env"
    settings.write_text("GEMINI_API_KEY=private", encoding="utf-8")
    output = tmp_path / "report.json"
    driver = """
import sys,os
from bookalign.review import main
def guard(event, args):
    if event.startswith("socket.") or (event=="open" and str(args[0]).endswith(".env")):
        sys.exit(98)
sys.addaudithook(guard)
main()
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "GEMINI_API_KEY": "private"}
    command = [sys.executable, "-c", driver, str(path), "--output", str(output), "--mode", "cascade", "--dm", dm]
    subprocess.run(command, env=env, cwd=tmp_path, check=True)
    result = json.loads(output.read_text())
    assert result["usage"]["requests"] == result["planned_followups"] == 0
    assert "private" not in json.dumps(result)
    for args in (["--env-file", str(settings)],
                 ["--dm", "gemini", "--env-file", str(settings), "--output", str(settings)]):
        invalid = subprocess.run([*command, *args], env=env, cwd=tmp_path, capture_output=True)
        assert invalid.returncode == 2 and b"private" not in invalid.stderr
    assert settings.read_text() == "GEMINI_API_KEY=private"
