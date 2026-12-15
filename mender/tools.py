"""The agent's hands.

Two tool sets, because which one is better is an empirical question:

``bash``  one tool, a shell. The model edits files with sed, heredocs or Python.
``full``  the shell plus purpose-built tools for the things shell is bad at: viewing a
          numbered window of a file, searching, and replacing an exact string.

Every tool returns text for the model. A tool never raises on a bad call; it explains
what was wrong, because the caller is a model and an explanation is what lets it
recover.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mender.sandbox import Sandbox, SandboxError

VIEW_WINDOW = 150
SEARCH_LIMIT = 60


def clip(text: str, limit: int) -> str:
    """Keep the head and the tail: the start of output says what ran, the end says
    how it finished, and the middle of a long log is the part worth dropping."""
    if len(text) <= limit:
        return text
    head, tail = limit * 2 // 5, limit * 3 // 5
    dropped = len(text) - head - tail
    return f"{text[:head]}\n[... {dropped} characters omitted ...]\n{text[-tail:]}"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    run: Callable[..., str]

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _schema(required: list[str], **properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


STRING = {"type": "string"}
INTEGER = {"type": "integer"}


class Toolbox:
    def __init__(
        self, sandbox: Sandbox, *, timeout_s: float = 90.0, output_limit: int = 6000
    ) -> None:
        self._sandbox = sandbox
        self._timeout_s = timeout_s
        self._limit = output_limit

    # -- the tools --------------------------------------------------------------------

    def bash(self, command: str) -> str:
        result = self._sandbox.run(command, self._timeout_s)
        output = clip(result.output.rstrip(), self._limit) or "(no output)"
        if result.timed_out:
            return f"{output}\n[timed out after {self._timeout_s:g}s; the command was killed]"
        return output if result.exit_code == 0 else f"{output}\n[exit code {result.exit_code}]"

    def view(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        try:
            lines = self._sandbox.read(path).splitlines()
        except (FileNotFoundError, IsADirectoryError, SandboxError) as exc:
            return f"cannot read {path}: {exc}"
        start = max(1, start_line)
        end = min(len(lines), end_line or start + VIEW_WINDOW - 1, start + VIEW_WINDOW - 1)
        if start > len(lines):
            return f"{path} has {len(lines)} lines; line {start} does not exist"
        body = "\n".join(f"{n:>6}  {lines[n - 1]}" for n in range(start, end + 1))
        more = (
            f"\n[{len(lines) - end} more lines; view from line {end + 1}]"
            if end < len(lines)
            else ""
        )
        return f"{path} lines {start}-{end} of {len(lines)}\n{body}{more}"

    def search(self, pattern: str, path: str = ".") -> str:
        command = (
            f"grep -rnIE --exclude-dir=.git -e {shlex.quote(pattern)} {shlex.quote(path)} "
            f"| head -n {SEARCH_LIMIT + 1}"
        )
        result = self._sandbox.run(command, self._timeout_s)
        lines = result.output.splitlines()
        if not lines:
            return f"no matches for {pattern!r} in {path}"
        shown = [clip(line, 300) for line in lines[:SEARCH_LIMIT]]
        if len(lines) > SEARCH_LIMIT:
            shown.append(f"[more than {SEARCH_LIMIT} matches; narrow the pattern or the path]")
        return "\n".join(shown)

    def edit(self, path: str, old: str, new: str) -> str:
        try:
            content = self._sandbox.read(path)
        except (FileNotFoundError, IsADirectoryError, SandboxError) as exc:
            return f"cannot read {path}: {exc}"
        count = content.count(old)
        if old == "":
            return "old must not be empty; use create to write a new file"
        if count == 0:
            return (
                f"old text not found in {path}. It must match the file exactly, including "
                "indentation. View the lines again and copy them."
            )
        if count > 1:
            return (
                f"old text occurs {count} times in {path}. Include more surrounding lines "
                "so that it matches exactly one place."
            )
        if old == new:
            return "old and new are identical; nothing to change"
        updated = content.replace(old, new, 1)
        try:
            self._sandbox.write(path, updated)
        except SandboxError as exc:
            return f"cannot write {path}: {exc}"
        line = content[: content.index(old)].count("\n") + 1
        last = line + new.count("\n")
        return f"edited {path}\n" + self.view(path, max(1, line - 3), last + 3)

    def create(self, path: str, content: str) -> str:
        try:
            self._sandbox.write(path, content)
        except SandboxError as exc:
            return f"cannot write {path}: {exc}"
        return f"wrote {path} ({content.count(chr(10)) + 1} lines)"

    # -- tool sets --------------------------------------------------------------------

    def tools(self, kind: str) -> list[Tool]:
        bash = Tool(
            "bash",
            "Run a shell command in the repository root and return its output. "
            f"Commands are killed after {self._timeout_s:g} seconds. No network.",
            _schema(["command"], command=STRING),
            self.bash,
        )
        submit = Tool(
            "submit",
            "Finish the task. Call this once the fix is in place and you have checked it. "
            "The current changes to tracked files are taken as your patch.",
            _schema(["summary"], summary=STRING),
            lambda summary: summary,
        )
        if kind == "bash":
            return [bash, submit]
        if kind != "full":
            raise ValueError(f"unknown tool set {kind!r}")
        return [
            bash,
            Tool(
                "view",
                f"Show a file with line numbers, up to {VIEW_WINDOW} lines at a time.",
                _schema(["path"], path=STRING, start_line=INTEGER, end_line=INTEGER),
                self.view,
            ),
            Tool(
                "search",
                "Search file contents with an extended regular expression (grep -rnE). "
                "Returns file:line:text.",
                _schema(["pattern"], pattern=STRING, path=STRING),
                self.search,
            ),
            Tool(
                "edit",
                "Replace one exact occurrence of `old` with `new` in a file. `old` must "
                "match the file character for character and occur exactly once.",
                _schema(["path", "old", "new"], path=STRING, old=STRING, new=STRING),
                self.edit,
            ),
            Tool(
                "create",
                "Write a new file, or overwrite an existing one, with the given content.",
                _schema(["path", "content"], path=STRING, content=STRING),
                self.create,
            ),
            submit,
        ]


def call(tool: Tool, arguments: dict[str, Any]) -> str:
    """Run a tool with arguments a model produced. Wrong arguments become a message."""
    known = tool.parameters["properties"]
    unknown = sorted(set(arguments) - set(known))
    missing = [name for name in tool.parameters["required"] if name not in arguments]
    if unknown or missing:
        problems = []
        if missing:
            problems.append(f"missing {', '.join(missing)}")
        if unknown:
            problems.append(f"unknown {', '.join(unknown)}")
        return f"bad arguments for {tool.name}: {'; '.join(problems)}. Expected {', '.join(known)}."
    for name, value in arguments.items():
        wanted = known[name]["type"]
        if wanted == "integer" and isinstance(value, str) and value.lstrip("-").isdigit():
            arguments = {**arguments, name: int(value)}
        elif wanted == "string" and not isinstance(value, str):
            return f"bad arguments for {tool.name}: {name} must be a string"
        elif wanted == "integer" and not isinstance(value, int):
            return f"bad arguments for {tool.name}: {name} must be an integer"
    return tool.run(**arguments)
