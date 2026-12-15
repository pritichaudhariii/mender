from __future__ import annotations

from pathlib import Path

import pytest

from mender.sandbox import DockerSandbox, LocalSandbox, SandboxError
from mender.tools import SEARCH_LIMIT, VIEW_WINDOW, Toolbox, call, clip
from tests.conftest import needs_docker


def test_local_sandbox_runs_reads_and_writes(repo: LocalSandbox) -> None:
    done = repo.run("echo out; echo err >&2; exit 3")
    assert (done.exit_code, done.output, done.ok) == (3, "out\nerr\n", False)
    repo.write("a/b/new.txt", "hello")
    assert repo.read("a/b/new.txt") == "hello"
    hung = repo.run("sleep 5", timeout_s=0.3)
    assert hung.timed_out and not hung.ok
    with pytest.raises(SandboxError):
        repo.read("../outside")
    with pytest.raises(FileNotFoundError):
        repo.read("missing.txt")


def test_clip_keeps_the_head_and_the_tail() -> None:
    text = "START" + "x" * 5000 + "END"
    clipped = clip(text, 1000)
    assert (
        clipped.startswith("START") and clipped.endswith("END") and "characters omitted" in clipped
    )
    assert len(clipped) < 1100 and clip("short", 1000) == "short"


def test_bash_reports_exit_codes_and_timeouts(repo: LocalSandbox) -> None:
    tools = Toolbox(repo, timeout_s=0.3)
    assert tools.bash("echo hi") == "hi"
    assert tools.bash("true") == "(no output)"
    assert tools.bash("echo no; exit 2") == "no\n[exit code 2]"
    assert "timed out after 0.3s" in tools.bash("sleep 3")


def test_view_shows_numbered_windows(repo: LocalSandbox) -> None:
    tools = Toolbox(repo)
    shown = tools.view("stats/core.py")
    assert (
        shown.startswith("stats/core.py lines 1-3 of 3")
        and "     3      return sum(values)" in shown
    )
    repo.write("long.py", "\n".join(f"line {i}" for i in range(1, 401)))
    window = tools.view("long.py", 100)
    assert (
        f"lines 100-{99 + VIEW_WINDOW} of 400" in window
        and "more lines; view from line 250" in window
    )
    assert tools.view("long.py", 10, 12).count("\n") == 4
    assert "line 500 does not exist" in tools.view("long.py", 500)
    assert tools.view("nope.py").startswith("cannot read nope.py")


def test_search_finds_and_limits(repo: LocalSandbox) -> None:
    tools = Toolbox(repo)
    assert tools.search("def mean") == "./stats/core.py:1:def mean(values):"
    assert tools.search("no_such_symbol") == "no matches for 'no_such_symbol' in ."
    repo.write("many.txt", "needle\n" * 200)
    found = tools.search("needle", "many.txt")
    assert found.count("\n") == SEARCH_LIMIT and "narrow the pattern" in found
    assert ".git/" not in tools.search("start")


def test_edit_requires_exactly_one_match(repo: LocalSandbox) -> None:
    tools = Toolbox(repo)
    assert "old text not found" in tools.edit("stats/core.py", "len(values) - 2", "len(values)")
    assert "occurs 3 times" in tools.edit("stats/core.py", "values)", "v)")
    assert "must not be empty" in tools.edit("stats/core.py", "", "x")
    assert "identical" in tools.edit("stats/core.py", "sum(values)", "sum(values)")
    assert tools.edit("gone.py", "a", "b").startswith("cannot read gone.py")
    done = tools.edit("stats/core.py", "(len(values) - 1)", "len(values)")
    assert done.startswith("edited stats/core.py") and "return sum(values) / len(values)" in done
    assert "len(values) - 1" not in repo.read("stats/core.py")
    assert tools.create("notes/x.md", "a\nb") == "wrote notes/x.md (2 lines)"


def test_bad_tool_arguments_become_messages(repo: LocalSandbox) -> None:
    tools = {t.name: t for t in Toolbox(repo).tools("full")}
    assert list(tools) == ["bash", "view", "search", "edit", "create", "submit"]
    assert [t.name for t in Toolbox(repo).tools("bash")] == ["bash", "submit"]
    with pytest.raises(ValueError):
        Toolbox(repo).tools("everything")
    assert call(tools["edit"], {"path": "x"}) == (
        "bad arguments for edit: missing old, new. Expected path, old, new."
    )
    assert "unknown cmd" in call(tools["bash"], {"cmd": "ls", "command": "ls"})
    assert "command must be a string" in call(tools["bash"], {"command": ["ls"]})
    assert "start_line must be an integer" in call(
        tools["view"], {"path": "stats/core.py", "start_line": "two"}
    )
    # A number sent as a string is accepted: models do this often and the meaning is clear.
    assert call(tools["view"], {"path": "stats/core.py", "start_line": "2"}).startswith(
        "stats/core.py lines 2-3"
    )
    assert all(t.spec()["function"]["name"] == t.name for t in tools.values())


@needs_docker
def test_docker_sandbox_is_isolated(tmp_path: Path) -> None:
    (tmp_path / "hello.txt").write_text("from the host")
    with DockerSandbox("python:3.12", workdir="/workspace", memory="512m", pids=64) as sandbox:
        sandbox.copy_in(tmp_path)
        assert sandbox.read("hello.txt") == "from the host"
        sandbox.write("hello.txt", "changed in the container")  # copied files are writable
        assert sandbox.read("hello.txt") == "changed in the container"
        sandbox.write("sub/dir/file with space.txt", "x'y\"z\n$HOME")
        assert sandbox.read("sub/dir/file with space.txt") == "x'y\"z\n$HOME"
        assert sandbox.run("pwd").output.strip() == "/workspace"
        # No network: a connection attempt fails instead of hanging.
        offline = sandbox.run(
            "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\"", 20
        )
        assert offline.exit_code != 0
        hung = sandbox.run("sleep 30", timeout_s=1)
        assert hung.timed_out
        assert sandbox.run("echo still alive").output.strip() == "still alive"
        with pytest.raises(FileNotFoundError):
            sandbox.read("missing.txt")
    # An invalid reference fails at once, without a registry lookup.
    with pytest.raises(SandboxError):
        DockerSandbox("Not A Valid Image")
