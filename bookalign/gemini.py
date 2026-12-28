"""Text-only adapter for Google Gemini Decisions. No SDK or implicit dotenv loading."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from bookalign.decision_session import _NoRedirect
from bookalign.decisions import Query


_SETTINGS = ("GEMINI_API_KEY", "GEMINI_DECISION_ENDPOINT", "GEMINI_DECISION_MODEL", "GEMINI_PROXY")


def _settings(path: Path | None) -> dict[str, str]:
    """Parse only four literal settings. Never source a file or change the process environment."""
    values = {name: os.environ[name] for name in _SETTINGS if name in os.environ}
    if path is None:
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not sep or name not in _SETTINGS:
            continue
        value = value.partition(" #")[0].strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[0] != value[-1]:
                raise ValueError(f"Unmatched quote for {name}")
            value = value[1:-1]
        values[name] = value
    return values


class GeminiBackend:
    provider = "google"
    model = "gemini-decision-1"
    endpoint = "https://generativelanguage.googleapis.com/v1beta/decisions"
    max_tokens_per_request = 262_144
    usd_per_million = "0.10"
    # Reserve a full context, including the provider's internal question formatting.
    default_max_input_tokens = 300_000
    default_max_usd = "0.03"

    def __init__(self, *, key: str | None = None, proxy: str | None = None):
        self._key = key
        self._proxy = proxy

    @classmethod
    def from_environment(cls, path: Path | None = None) -> GeminiBackend:
        settings = _settings(path)
        if settings.get("GEMINI_DECISION_ENDPOINT", cls.endpoint) != cls.endpoint:
            raise ValueError("Only the Google Gemini Decisions HTTPS endpoint is supported")
        if settings.get("GEMINI_DECISION_MODEL", cls.model) != cls.model:
            raise ValueError(f"Expected GEMINI_DECISION_MODEL={cls.model}")
        key = settings.get("GEMINI_API_KEY")
        if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise ValueError("Set GEMINI_API_KEY to enable Gemini Decisions")
        proxy = settings.get("GEMINI_PROXY")
        if proxy:
            try:
                url = urlsplit(proxy)
                if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                        or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
                    raise ValueError
            except ValueError:
                raise ValueError("GEMINI_PROXY must be an HTTP(S) proxy URL without credentials") from None
        return cls(key=key, proxy=proxy)

    def _body(self, query: Query) -> bytes:
        state = json.dumps(query.state, ensure_ascii=False, separators=(",", ":"))
        return json.dumps(
            {"model": self.model, "input": state, "questions": query.questions},
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")

    def request_bytes(self, query: Query) -> int:
        return len(self._body(query))

    def accepts(self, query: Query) -> bool:
        return self.request_bytes(query) <= 24_000

    def decide(self, query: Query) -> dict:
        if not self._key:
            raise ValueError("Use GeminiBackend.from_environment() for live requests")
        request = Request(self.endpoint, data=self._body(query), headers={
            "x-goog-api-key": self._key, "Content-Type": "application/json",
        })
        handlers = [_NoRedirect()]
        if self._proxy:
            handlers.append(ProxyHandler({"https": self._proxy}))
        with build_opener(*handlers).open(request, timeout=30) as response:
            data = json.loads(response.read(1_048_576))
        usage = data["usage"]
        used = usage["total_input_tokens"]
        if usage.get("total_output_tokens", 0) != 0 or usage.get("total_tokens", used) != used:
            raise ValueError("Unexpected Gemini Decisions token usage")
        # Google normally omits the model ID. Use the pinned request ID in that case.
        return {"model": data.get("model", self.model), "answers": data["answers"],
                "usage": {"input_tokens": used}}
