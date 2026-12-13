from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from mender.models import ChatModel, ProviderError, QuotaExhausted, load_env


def client(*responses: httpx.Response | Exception) -> tuple[httpx.Client, list[dict[str, Any]]]:
    queue = list(responses)
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.Client(transport=httpx.MockTransport(handler)), sent


def ok(message: dict[str, Any], usage: dict[str, int] | None = None) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage or {}})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr("mender.models.time.sleep", slept.append)
    return slept


def test_reply_parses_tool_calls_and_keeps_the_raw_message() -> None:
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "a1",
                "type": "function",
                "function": {"name": "bash", "arguments": '{"command": "ls"}'},
                "extra_content": {"provider": "opaque"},
            },
            {"function": {"name": "edit", "arguments": "{not json"}},
            {"id": "a3", "function": {"name": "view", "arguments": "[1, 2]"}},
        ],
    }
    http, sent = client(ok(message, {"prompt_tokens": 40, "completion_tokens": 7}))
    model = ChatModel("ollama:test", client=http)
    reply = model.complete([{"role": "user", "content": "hi"}], [{"type": "function"}])
    first, second, third = reply.tool_calls
    assert (first.id, first.name, first.arguments, first.error) == (
        "a1",
        "bash",
        {"command": "ls"},
        "",
    )
    assert second.id == "call_1" and second.error.startswith("arguments were not valid JSON")
    assert third.error == "arguments must be a JSON object" and third.arguments == {}
    # The message goes back to the provider untouched, extra fields included.
    assert reply.message["tool_calls"][0]["extra_content"] == {"provider": "opaque"}
    assert (reply.prompt_tokens, reply.completion_tokens, model.calls) == (40, 7, 1)
    assert sent[0]["temperature"] == 0 and sent[0]["tools"] == [{"type": "function"}]


def test_a_reply_with_no_choices_is_an_empty_message() -> None:
    http, sent = client(httpx.Response(200, json={}))
    reply = ChatModel("ollama:test", client=http).complete([], [])
    assert (
        reply.tool_calls == [] and reply.message["role"] == "assistant" and "tools" not in sent[0]
    )


def test_per_minute_limits_are_waited_out(no_sleep: list[float]) -> None:
    throttled = httpx.Response(429, json={"error": {"details": [{"retryDelay": "17s"}]}})
    busy = httpx.Response(503, headers={"retry-after": "3"}, text="busy")
    http, sent = client(throttled, busy, httpx.ConnectError("reset"), ok({"content": "done"}))
    reply = ChatModel("ollama:test", client=http).complete([], [])
    assert reply.content == "done" and len(sent) == 4
    assert no_sleep == [18.0, 4.0, 8.0]  # the provider's delay plus one second, else backoff


def test_a_spent_daily_quota_stops_at_once(no_sleep: list[float]) -> None:
    gone = httpx.Response(
        429, text='{"error": {"message": "requests per day limit exceeded", "quotaId": "PerDay"}}'
    )
    http, sent = client(gone)
    with pytest.raises(QuotaExhausted, match="daily quota exhausted for test"):
        ChatModel("ollama:test", client=http).complete([], [])
    assert len(sent) == 1 and no_sleep == []


def test_persistent_failures_give_up() -> None:
    http, sent = client(httpx.Response(500, text="boom"))
    with pytest.raises(ProviderError, match="500 from test"):
        ChatModel("ollama:test", client=http, max_retries=2).complete([], [])
    assert len(sent) == 3
    http, _ = client(httpx.Response(401, text="bad key"))
    with pytest.raises(ProviderError, match="401"):
        ChatModel("ollama:test", client=http).complete([], [])
    http, _ = client(httpx.ConnectError("down"))
    with pytest.raises(ProviderError, match="ConnectError"):
        ChatModel("ollama:test", client=http, max_retries=1).complete([], [])


def test_requests_are_spaced_by_the_minimum_interval(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    now = [100.0]
    monkeypatch.setattr("mender.models.time.monotonic", lambda: now[0])
    http, _ = client(ok({"content": "x"}))
    model = ChatModel("ollama:test", client=http, min_interval_s=5)
    model.complete([], [])
    now[0] = 102.0
    model.complete([], [])
    assert no_sleep == [3.0]


def test_spec_and_key_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ChatModel("nowhere:model")
    with pytest.raises(ValueError):
        ChatModel("gemini:")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        ChatModel("gemini:some-model")
    (tmp_path / ".env").write_text(
        "# a comment\nGEMINI_API_KEY='from-file'\nOTHER=1\n\nbroken line\n"
    )
    load_env(tmp_path)
    assert ChatModel("gemini:some-model")._headers == {"Authorization": "Bearer from-file"}
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    load_env(tmp_path)
    assert ChatModel("gemini:some-model")._headers == {"Authorization": "Bearer from-env"}
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("OTHER")
