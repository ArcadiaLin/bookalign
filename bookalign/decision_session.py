"""Explicit remote opt-in, request limits, and text-free local decision replay."""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bookalign.decisions import DecisionBackend, Query, validate_answers


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class JevBackend:
    """One explicit request, with no redirects, retries, or model fallback."""

    provider = "typesafe"
    model = "jev-1.16.0"
    max_tokens_per_request = 65_536
    usd_per_million = "0.042"

    def _body(self, query: Query) -> bytes:
        questions = {}
        for name, question in query.questions.items():
            if question["type"] == "noul" and "criteria" in question:
                # System One calls the yes/no explanations "true" and "false".
                criteria = question["criteria"]
                question = {**question, "criteria": {
                    "true": criteria["true_description"], "false": criteria["false_description"],
                }}
            questions[name] = question
        return json.dumps(
            {"model": self.model, "state": query.state, "questions": questions},
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")

    def accepts(self, query: Query) -> bool:
        # Conservative local size guard for atypically long paragraphs.
        # This is not a tokenizer and is never used for billing.
        return self.request_bytes(query) <= 24_000

    def request_bytes(self, query: Query) -> int:
        return len(self._body(query))

    def decide(self, query: Query) -> dict:
        token = os.environ.get("TYPESAFE_API_KEY")
        if not token:
            raise ValueError("Set TYPESAFE_API_KEY to enable the Jev backend")
        request = Request(
            "https://api.typesafe.ai/v1/systemone", data=self._body(query),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with build_opener(_NoRedirect()).open(request, timeout=30) as response:
            return json.loads(response.read(1_048_576))


def cache_key(backend: DecisionBackend, query: Query) -> str:
    request = [1, backend.provider, backend.model, query.mode, query.state, query.questions, query.original]
    payload = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(payload.encode("utf-8")).hexdigest()


def _store(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
        json.dump(result, f, allow_nan=False)
    Path(f.name).replace(path)


class DecisionSession:
    """One budget per book/run. Only explicit live mode can contact a provider."""

    def __init__(
        self, backend: DecisionBackend, cache_dir: Path, *, live: bool = False,
        max_requests: int = 250, max_input_tokens: int | None = None, max_usd: str | None = None,
    ):
        self.backend = backend
        self.cache_dir = cache_dir
        self.live = live
        if max_input_tokens is None:
            max_input_tokens = getattr(backend, "default_max_input_tokens", 200_000)
        if max_usd is None:
            max_usd = getattr(backend, "default_max_usd", "0.01")
        self.max_requests = max_requests
        self.max_input_tokens = max_input_tokens
        self.max_usd = Decimal(max_usd)
        self.rate = Decimal(backend.usd_per_million) / 1_000_000
        if (type(max_requests) is not int or type(max_input_tokens) is not int
                or type(backend.max_tokens_per_request) is not int
                or max_requests < 0 or max_input_tokens < 0 or not self.max_usd.is_finite()
                or self.max_usd < 0 or not self.rate.is_finite() or self.rate < 0
                or backend.max_tokens_per_request <= 0):
            raise ValueError("Invalid decision budget or backend limits")
        self.calls = self.questions = self.tokens = self.reserved = self.hits = self.failures = 0
        self.cached_tokens = 0
        self.stopped = False
        self.http_status = None

    def summary(self) -> dict:
        return {
            "provider": self.backend.provider, "model": self.backend.model,
            "mode": "live" if self.live else "replay",
            "requests": self.calls, "questions": self.questions, "cache_hits": self.hits,
            "failures": self.failures, "input_tokens": self.tokens,
            **({"http_status": self.http_status} if self.http_status is not None else {}),
            "unconfirmed_reserved_tokens": self.reserved,
            "replayed_input_tokens": self.cached_tokens,
            "reserve_per_request": self.backend.max_tokens_per_request,
            "usd_per_million": self.backend.usd_per_million,
            "estimated_usd": float(self.tokens * self.rate),
            "replayed_value_usd": float(self.cached_tokens * self.rate),
            "estimated_usd_with_reservations": float((self.tokens + self.reserved) * self.rate),
            "max_requests": self.max_requests, "max_input_tokens": self.max_input_tokens,
            "max_usd": str(self.max_usd),
        }

    def ask(self, query: Query) -> dict:
        key = cache_key(self.backend, query)
        path = self.cache_dir / f"{key}.json"
        if path.is_file():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if saved["key"] != key or saved["model"] != self.backend.model:
                    raise ValueError("Wrong cached result")
                used = saved["input_tokens"]
                if type(used) is not int or not 0 <= used <= self.backend.max_tokens_per_request:
                    raise ValueError("Invalid cached usage")
                answers = validate_answers(query.questions, saved["answers"])
            except (OSError, TypeError, ValueError, KeyError, OverflowError):
                return {"status": "review", "reason": "invalid_cache", "key": key}
            self.hits += 1
            self.cached_tokens += used
            return {"key": key, "origin": "cache", "answers": answers}
        if not self.live:
            return {"status": "review", "reason": "cache_miss", "key": key}
        if self.stopped:
            return {"status": "review", "reason": "backend_stopped", "key": key}
        accepts = getattr(self.backend, "accepts", None)
        if accepts is not None and not accepts(query):
            return {"status": "review", "reason": "oversized_window", "key": key}

        # Without a provider tokenizer, reserve the full request context before
        # sending. Release unused capacity only after validated provider usage.
        reserve = self.backend.max_tokens_per_request
        ceiling = self.tokens + self.reserved + reserve
        if (self.calls >= self.max_requests or ceiling > self.max_input_tokens
                or ceiling * self.rate > self.max_usd):
            return {"status": "review", "reason": "budget", "key": key}

        self.calls += 1
        self.questions += len(query.questions)
        self.reserved += reserve
        try:
            raw = self.backend.decide(query)
            used = raw["usage"]["input_tokens"]
            if type(used) is not int or used < 0:
                raise ValueError("Invalid usage")
            self.tokens += used
            self.reserved -= reserve
            if raw["model"] != self.backend.model or used > reserve:
                raise ValueError("Unexpected model or usage")
            answers = validate_answers(query.questions, raw["answers"])
        except (OSError, HTTPException, RuntimeError, ValueError, KeyError, TypeError, OverflowError) as error:
            # Do not include provider errors, request contents or credentials in the report.
            if isinstance(error, HTTPError) and type(error.code) is int:
                self.http_status = error.code
            self.failures += 1
            self.stopped = True
            return {"status": "review", "reason": "backend_error", "key": key}
        result = {"key": key, "model": self.backend.model, "input_tokens": used, "answers": answers}
        try:
            _store(path, result)
        except OSError:
            self.stopped = True
            self.failures += 1
            return {"status": "review", "reason": "cache_write_failed", "key": key}
        return {**result, "origin": "live"}
