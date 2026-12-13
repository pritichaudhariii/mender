"""A chat model behind any OpenAI-compatible endpoint, with the retry behaviour a long
unattended run needs: back off on per-minute limits, and stop cleanly, with everything
saved, when a daily quota is gone."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

PROVIDERS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": ("http://localhost:11434/v1", ""),
}


class ProviderError(RuntimeError):
    """The endpoint could not be used. The run should stop and be resumed later."""


class QuotaExhausted(ProviderError):
    """A daily quota is spent. Retrying within the day will not help."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    error: str = ""  # set when the model's arguments were not valid JSON


@dataclass(frozen=True)
class Reply:
    content: str | None
    tool_calls: list[ToolCall]
    message: dict[str, Any]  # the assistant message exactly as returned, to send back
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0


def load_env(*directories: Path) -> None:
    """Read KEY=VALUE lines from .env in the given directories without overriding the
    environment. Values are never logged."""
    for directory in directories or (Path.cwd(), Path.cwd().parent):
        path = directory / ".env"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name and not name.startswith("#"):
                os.environ.setdefault(name.strip(), value.strip().strip("'\""))


def _retry_delay(response: httpx.Response) -> float | None:
    header = response.headers.get("retry-after", "")
    if header.replace(".", "", 1).isdigit():
        return float(header)
    found = re.search(r'"retryDelay":\s*"([0-9.]+)s"', response.text)
    return float(found.group(1)) if found else None


@dataclass
class ChatModel:
    """``ChatModel("gemini:gemini-3.5-flash")``."""

    spec: str
    min_interval_s: float = 0.0
    max_retries: int = 6
    timeout_s: float = 180.0
    client: httpx.Client | None = None
    calls: int = field(default=0, init=False)
    _last: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        provider, _, model = self.spec.partition(":")
        if provider not in PROVIDERS or not model:
            raise ValueError(f"expected <provider>:<model>, provider one of {sorted(PROVIDERS)}")
        base_url, key_env = PROVIDERS[provider]
        key = os.environ.get(key_env, "") if key_env else ""
        if key_env and not key:
            raise ProviderError(f"set {key_env} to use {provider}")
        self.model = model
        self._url = f"{base_url}/chat/completions"
        self._headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._client = self.client or httpx.Client(timeout=self.timeout_s)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0}
        if tools:
            body["tools"] = tools
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            wait = self._last + self.min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            started = self._last = time.monotonic()
            try:
                response = self._client.post(self._url, json=body, headers=self._headers)
            except httpx.HTTPError as exc:
                if attempt == self.max_retries:
                    raise ProviderError(f"{type(exc).__name__}: {exc}") from exc
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            self.calls += 1
            if response.status_code == 200:
                return self._reply(response.json(), time.monotonic() - started)
            text = response.text[:400].replace("\n", " ")
            if response.status_code == 429 and re.search(r"per ?day", response.text, re.I):
                raise QuotaExhausted(f"daily quota exhausted for {self.model}: {text}")
            if response.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                time.sleep(min(_retry_delay(response) or delay, 90) + 1)
                delay = min(delay * 2, 60)
                continue
            raise ProviderError(f"{response.status_code} from {self.model}: {text}")
        raise AssertionError("unreachable")

    @staticmethod
    def _reply(data: dict[str, Any], seconds: float) -> Reply:
        choices = data.get("choices") or [{}]
        message = choices[0].get("message") or {"role": "assistant", "content": ""}
        calls = []
        for i, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function", {})
            if not raw.get("id"):
                raw["id"] = f"call_{i}"
            try:
                arguments = json.loads(function.get("arguments") or "{}")
                error = "" if isinstance(arguments, dict) else "arguments must be a JSON object"
            except json.JSONDecodeError as exc:
                arguments, error = {}, f"arguments were not valid JSON ({exc.msg})"
            calls.append(
                ToolCall(
                    raw["id"],
                    function.get("name", ""),
                    arguments if isinstance(arguments, dict) else {},
                    error,
                )
            )
        message.setdefault("role", "assistant")
        usage = data.get("usage") or {}
        return Reply(
            content=message.get("content"),
            tool_calls=calls,
            message=message,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            seconds=round(seconds, 2),
        )
