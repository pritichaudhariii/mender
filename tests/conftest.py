from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest

from mender.models import Reply, ToolCall
from mender.sandbox import LocalSandbox

BUGGY = '''def mean(values):
    """Return the arithmetic mean of a non-empty list."""
    return sum(values) / (len(values) - 1)
'''


@pytest.fixture
def repo() -> Iterator[LocalSandbox]:
    """A tiny git repository with one bug in it."""
    sandbox = LocalSandbox()
    sandbox.write("stats/core.py", BUGGY)
    sandbox.write(
        "tests/test_core.py",
        "from stats.core import mean\n\ndef test_mean():\n    assert mean([2, 4]) == 3\n",
    )
    setup = (
        "git init -q && git config user.email t@example.com && git config user.name t "
        "&& git add -A && git commit -q -m start"
    )
    assert sandbox.run(setup).ok
    yield sandbox
    sandbox.close()


def tool(name: str, **arguments: Any) -> Reply:
    call = ToolCall(f"call_{name}", name, arguments)
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": call.id, "type": "function", "function": {"name": name, "arguments": "{}"}}
        ],
    }
    return Reply(None, [call], message, prompt_tokens=100, completion_tokens=10)


def say(text: str) -> Reply:
    return Reply(
        text, [], {"role": "assistant", "content": text}, prompt_tokens=100, completion_tokens=5
    )


class Script:
    """A model that plays back replies and records what it was shown."""

    def __init__(self, *replies: Reply | Exception) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []
        self.tools: list[str] = []

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        self.seen.append([dict(m) for m in messages])
        self.tools = [t["function"]["name"] for t in tools]
        reply = self.replies[min(len(self.seen), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not docker_available(), reason="Docker is not running")
