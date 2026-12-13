"""What the model is shown on each turn.

An agent's context grows with every command it runs, and most of that growth is tool
output it has already acted on: a file it viewed fifteen steps ago, a test log from
before the fix. Sending all of it on every turn costs tokens in proportion to the
square of the run's length.

``elide`` keeps the conversation's shape (every call and every result is still there,
in order) and shortens the bodies of old results. The model can see that it ran the
command and can run it again if it needs the output back.
"""

from __future__ import annotations

from typing import Any

STUB_CHARS = 240


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """About four characters per token. Used for reporting only."""
    total = 0
    for message in messages:
        content = message.get("content")
        total += len(content) if isinstance(content, str) else 0
        for call in message.get("tool_calls") or []:
            total += len(str(call.get("function", {}).get("arguments", "")))
    return total // 4


def elide(messages: list[dict[str, Any]], keep_recent: int) -> list[dict[str, Any]]:
    """Return the messages with all but the most recent ``keep_recent`` tool results
    shortened to a stub. The input is not modified."""
    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(tool_indexes[:-keep_recent] if keep_recent > 0 else tool_indexes)
    out = []
    for i, message in enumerate(messages):
        content = message.get("content")
        if i in old and isinstance(content, str) and len(content) > 2 * STUB_CHARS:
            dropped = len(content) - STUB_CHARS
            message = {
                **message,
                "content": f"{content[:STUB_CHARS]}\n[{dropped} more characters hidden to "
                "save context. Run the command again if you need them.]",
            }
        out.append(message)
    return out
