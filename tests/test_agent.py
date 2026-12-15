from __future__ import annotations

from mender.agent import Config, check_submission, current_patch, solve
from mender.context import STUB_CHARS, elide, estimate_tokens
from mender.models import ProviderError, QuotaExhausted, Reply, ToolCall
from mender.sandbox import LocalSandbox
from tests.conftest import Script, say, tool

FIX = {"path": "stats/core.py", "old": "(len(values) - 1)", "new": "len(values)"}


def test_agent_fixes_the_bug_and_submits(repo: LocalSandbox) -> None:
    model = Script(
        tool("search", pattern="def mean"),
        tool("view", path="stats/core.py"),
        tool("edit", **FIX),
        tool("bash", command="python3 -c 'from stats.core import mean; print(mean([2, 4]))'"),
        tool("submit", summary="divide by the number of values"),
    )
    run = solve(
        "mean([2, 4]) returns 6.0, expected 3.0",
        repo,
        model,
        Config(),
        task="t1",
        model_name="script",
    )
    assert (run.exit, len(run.steps), run.summary) == (
        "submitted",
        5,
        "divide by the number of values",
    )
    assert "+    return sum(values) / len(values)" in run.patch
    assert run.steps[3].calls[0].output == "3.0"
    assert (run.prompt_tokens, run.completion_tokens) == (500, 50)
    assert run.to_dict()["task"] == "t1" and run.rejections == []
    # The model was shown the issue, and told where it stood in its budget.
    assert "mean([2, 4]) returns 6.0" in model.seen[0][1]["content"]
    assert model.seen[1][-1]["content"].endswith("[step 1 of 25; 24 left]")


def test_a_submission_with_nothing_to_submit_is_sent_back(repo: LocalSandbox) -> None:
    model = Script(
        tool("submit", summary="done"),
        tool("submit", summary="done"),
        tool("submit", summary="really"),
    )
    run = solve("bug", repo, model, Config())
    # Two refusals, then the agent's word is taken: the check must not trap a run.
    assert run.exit == "submitted" and len(run.rejections) == 2 and run.patch == ""
    assert (
        run.steps[0]
        .calls[0]
        .output.startswith("Not submitted. You have not changed any tracked file")
    )

    unchecked = solve("bug", repo, Script(tool("submit", summary="done")), Config(verify=False))
    assert unchecked.exit == "submitted" and unchecked.rejections == []


def test_pre_submit_check_catches_what_cannot_be_right(repo: LocalSandbox) -> None:
    assert "not changed any tracked file" in check_submission(repo)
    repo.write("tests/test_core.py", "def test_mean():\n    assert True\n")
    assert "only test files" in check_submission(repo)
    repo.write("stats/core.py", "def mean(values:\n    return 1\n")
    assert "does not compile" in check_submission(repo) and "SyntaxError" in check_submission(repo)
    repo.write("stats/core.py", "def mean(values):\n    return sum(values) / len(values)\n")
    assert check_submission(repo) == ""
    # Untracked scratch files are not part of the patch.
    repo.write("scratch.py", "print(1)")
    assert "scratch.py" not in current_patch(repo) and "stats/core.py" in current_patch(repo)


def test_the_loop_recovers_from_a_model_that_misbehaves(repo: LocalSandbox) -> None:
    bad_json = Reply(
        None,
        [ToolCall("c9", "edit", {}, "arguments were not valid JSON (Expecting value)")],
        {"role": "assistant", "content": None, "tool_calls": []},
    )
    model = Script(
        say("I think the divisor is wrong."),
        tool("teleport", to="the bug"),
        bad_json,
        tool("edit", path="stats/core.py"),
        tool("edit", **FIX),
        tool("submit", summary="fixed"),
    )
    run = solve("bug", repo, model, Config())
    outputs = [c.output for s in run.steps for c in s.calls]
    assert model.seen[1][-1]["content"].startswith("Respond with a tool call")
    assert outputs[0].startswith("There is no tool named 'teleport'. Tools: bash, view")
    assert outputs[1].startswith("arguments were not valid JSON")
    assert outputs[2].startswith("bad arguments for edit: missing old, new")
    assert run.exit == "submitted" and "len(values)" in run.patch


def test_repeating_a_call_draws_a_warning(repo: LocalSandbox) -> None:
    model = Script(
        *[tool("bash", command="ls")] * 3, tool("bash", command="pwd"), tool("submit", summary="x")
    )
    run = solve("bug", repo, model, Config(verify=False))
    outputs = [s.calls[0].output for s in run.steps]
    assert "three times in a row" not in outputs[1] and "three times in a row" in outputs[2]
    assert "three times in a row" not in outputs[3]


def test_running_out_of_steps_still_returns_the_work_done(repo: LocalSandbox) -> None:
    model = Script(tool("edit", **FIX), tool("bash", command="git status --short"))
    run = solve("bug", repo, model, Config(max_steps=4))
    assert (run.exit, len(run.steps)) == ("step_limit", 4) and "len(values)" in run.patch
    assert "Finish now" in model.seen[1][-1]["content"]


def test_model_failures_end_the_run_with_a_reason(repo: LocalSandbox) -> None:
    quota = solve("bug", repo, Script(tool("edit", **FIX), QuotaExhausted("daily quota")), Config())
    assert (quota.exit, quota.error, len(quota.steps)) == ("quota", "daily quota", 1)
    assert "len(values)" in quota.patch
    broken = solve("bug", repo, Script(ProviderError("500")), Config())
    assert (broken.exit, broken.error) == ("model_error", "500")


def test_tool_sets_and_context_policies_are_what_the_config_says(repo: LocalSandbox) -> None:
    long_command = tool("bash", command="python3 -c \"print('x' * 3000)\"")
    for config, tools, hidden in (
        (Config(keep_recent=1), ["bash", "view", "search", "edit", "create", "submit"], True),
        (
            Config(context="all", keep_recent=1),
            ["bash", "view", "search", "edit", "create", "submit"],
            False,
        ),
        (Config(tools="bash", keep_recent=1), ["bash", "submit"], True),
    ):
        model = Script(long_command, long_command, tool("submit", summary="x"))
        solve("bug", repo, model, Config(**{**config.__dict__, "verify": False}))
        first_result = model.seen[2][3]["content"]
        assert model.tools == tools
        assert ("hidden to save context" in first_result) is hidden
        assert len(model.seen[2][5]["content"]) > 3000  # the most recent result is always whole


def test_elide_shortens_old_results_only() -> None:
    messages = [
        {"role": "system", "content": "s" * 2000},
        {"role": "tool", "tool_call_id": "1", "content": "a" * 2000},
        {"role": "assistant", "content": "b" * 2000},
        {"role": "tool", "tool_call_id": "2", "content": "short"},
        {"role": "tool", "tool_call_id": "3", "content": "c" * 2000},
    ]
    out = elide(messages, keep_recent=1)
    assert out[1]["content"].startswith("a" * STUB_CHARS + "\n[1760 more characters hidden")
    assert [out[i]["content"] for i in (0, 2, 3, 4)] == [
        messages[i]["content"] for i in (0, 2, 3, 4)
    ]
    assert messages[1]["content"] == "a" * 2000  # the caller's history is untouched
    assert all(len(m["content"]) < 600 for m in elide(messages, 0) if m["role"] == "tool")
    assert elide(messages, 5) == messages
    assert estimate_tokens(messages) == 2001
    assert estimate_tokens(out) < estimate_tokens(messages)


def test_deleting_a_file_is_not_a_compile_error(repo: LocalSandbox) -> None:
    repo.write("stats/old.py", "x = 1\n")
    assert repo.run("git add -A && git commit -q -m more").ok
    assert repo.run("rm stats/old.py && echo 'y = 2' >> stats/core.py").ok
    assert check_submission(repo) == ""
