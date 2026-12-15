"""The loop.

    read the issue → explore → change the code → check the change → submit

Everything the agent knows about the repository it learns by running tools in the
sandbox. The loop's job is to keep that conversation going within a step budget, show
the model a manageable context, catch the ways a run goes wrong (no tool call, the same
call repeated, a submission that cannot be right), and record every step.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from mender.context import elide
from mender.models import ProviderError, QuotaExhausted, Reply
from mender.sandbox import Sandbox
from mender.tools import Toolbox, call

SYSTEM = """You are a software engineer fixing a bug in a repository you have not seen before.
You work only through the tools you are given. The repository is the current directory.

How to work:
1. Find the code the issue is about. Search before you read; read before you change.
2. Understand why the current behaviour happens. If it is cheap, reproduce it.
3. Make the smallest change to the source that fixes the cause. Do not edit tests.
4. Check your change: run the code or the relevant existing tests.
5. Remove any scratch files you created, then call submit.

Hidden tests will judge the fix, so follow the behaviour the issue asks for exactly.
Always respond with a tool call. You have a limited number of steps; do not repeat a
command that already gave you its answer."""

TASK = """Fix this issue.

<issue>
{issue}
</issue>

The repository is checked out in the current directory with its dependencies installed."""


class Model(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply: ...


@dataclass(frozen=True)
class Config:
    """One way of running the agent. Each field is something the experiments vary."""

    name: str = "full"
    tools: str = "full"  # "full" or "bash"
    context: str = "elide"  # "elide" or "all"
    verify: bool = True  # check a submission before accepting it
    max_steps: int = 25
    keep_recent: int = 6
    command_timeout_s: float = 90.0
    output_limit: int = 6000


@dataclass
class Call:
    name: str
    arguments: dict[str, Any]
    output: str
    seconds: float


@dataclass
class Step:
    index: int
    content: str | None
    calls: list[Call]
    prompt_tokens: int
    completion_tokens: int
    model_seconds: float


@dataclass
class Trajectory:
    task: str
    config: str
    model: str
    steps: list[Step] = field(default_factory=list)
    patch: str = ""
    exit: str = ""  # submitted | step_limit | quota | model_error
    summary: str = ""
    rejections: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def current_patch(sandbox: Sandbox) -> str:
    """The agent's work so far: changes to tracked files against the starting commit."""
    result = sandbox.run("git diff HEAD --no-color", 60)
    return result.output if result.exit_code == 0 else ""


def _is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{path}"
        or "/test/" in f"/{path}"
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def check_submission(sandbox: Sandbox) -> str:
    """Cheap, model-free reasons a submission cannot be right. Empty means none found."""
    changed = [p for p in sandbox.run("git diff HEAD --name-only", 60).output.splitlines() if p]
    if not changed:
        return (
            "You have not changed any tracked file, so there is no fix to submit. Make the "
            "change, then submit."
        )
    if all(_is_test_path(p) for p in changed):
        return (
            "Your changes touch only test files. The hidden tests replace them; the fix has "
            "to be in the source."
        )
    # A deleted file is a change, but there is nothing left of it to compile.
    present = sandbox.run("git diff HEAD --name-only --diff-filter=d", 60).output.splitlines()
    python = [p for p in present if p.endswith(".py")]
    if python:
        quoted = " ".join(f"'{p}'" for p in python)
        compiled = sandbox.run(
            f"$(command -v python || command -v python3) -m py_compile {quoted}", 60
        )
        if compiled.exit_code != 0:
            return f"A file you changed does not compile:\n{compiled.output.strip()[-1500:]}"
    return ""


def solve(
    issue: str,
    sandbox: Sandbox,
    model: Model,
    config: Config,
    *,
    task: str = "",
    model_name: str = "",
    on_step: Callable[[Step], None] | None = None,
) -> Trajectory:
    """Work on one issue until the agent submits or the step budget runs out."""
    toolbox = Toolbox(sandbox, timeout_s=config.command_timeout_s, output_limit=config.output_limit)
    tools = {t.name: t for t in toolbox.tools(config.tools)}
    specs = [t.spec() for t in tools.values()]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": TASK.format(issue=issue.strip())},
    ]
    run = Trajectory(task=task, config=config.name, model=model_name)
    started = time.monotonic()
    previous: tuple[str, str] | None = None
    repeats = 0

    for index in range(1, config.max_steps + 1):
        shown = elide(messages, config.keep_recent) if config.context == "elide" else messages
        try:
            reply = model.complete(shown, specs)
        except QuotaExhausted as exc:
            run.exit, run.error = "quota", str(exc)
            break
        except ProviderError as exc:
            run.exit, run.error = "model_error", str(exc)
            break
        run.prompt_tokens += reply.prompt_tokens
        run.completion_tokens += reply.completion_tokens
        step = Step(
            index, reply.content, [], reply.prompt_tokens, reply.completion_tokens, reply.seconds
        )
        run.steps.append(step)
        messages.append(reply.message)

        if not reply.tool_calls:
            messages.append(
                {
                    "role": "user",
                    "content": "Respond with a tool call. If the fix is complete, call submit.",
                }
            )
            if on_step:
                on_step(step)
            continue

        submitted = False
        for tool_call in reply.tool_calls:
            began = time.monotonic()
            tool = tools.get(tool_call.name)
            if tool_call.error:
                output = f"{tool_call.error}. Send the arguments again as one JSON object."
            elif tool is None:
                output = f"There is no tool named {tool_call.name!r}. Tools: {', '.join(tools)}."
            elif tool_call.name == "submit":
                problem = (
                    check_submission(sandbox) if config.verify and len(run.rejections) < 2 else ""
                )
                if problem:
                    run.rejections.append(problem)
                    output = f"Not submitted. {problem}"
                else:
                    submitted = True
                    run.summary = str(tool_call.arguments.get("summary", ""))
                    output = "Submitted."
            else:
                output = call(tool, dict(tool_call.arguments))
                signature = (tool_call.name, json.dumps(tool_call.arguments, sort_keys=True))
                repeats = repeats + 1 if signature == previous else 0
                previous = signature
                if repeats >= 2:
                    output += (
                        "\n[You have made this exact call three times in a row. It will not "
                        "give a different answer. Try a different approach.]"
                    )
            step.calls.append(
                Call(
                    tool_call.name, tool_call.arguments, output, round(time.monotonic() - began, 2)
                )
            )
            messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": output})
        if not submitted and step.calls:
            # Tell the model where it is in its budget; it cannot pace itself otherwise.
            left = config.max_steps - index
            note = f"\n[step {index} of {config.max_steps}; {left} left]"
            if left <= 3:
                note += " Finish now: make sure the fix is in place and call submit."
            messages[-1] = {**messages[-1], "content": messages[-1]["content"] + note}
        if on_step:
            on_step(step)
        if submitted:
            run.exit = "submitted"
            break
    else:
        run.exit = "step_limit"

    # Whatever state the run ended in, the work done so far is the answer it gives.
    run.patch = current_patch(sandbox)
    run.seconds = round(time.monotonic() - started, 1)
    return run
