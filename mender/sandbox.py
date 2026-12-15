"""Where the agent's commands run.

The agent executes shell commands written by a language model against a repository it
has never seen. That has to happen somewhere it cannot reach the network, cannot use
the host's files, and cannot take the machine down with a fork bomb or a runaway test.
``DockerSandbox`` is that place. ``LocalSandbox`` runs commands in a temporary
directory on the host and exists for tests and for trusted code only.
"""

from __future__ import annotations

import shlex
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Result:
    exit_code: int
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class Sandbox(Protocol):
    def run(self, command: str, timeout_s: float = 60.0) -> Result: ...

    def read(self, path: str) -> str: ...

    def write(self, path: str, content: str) -> None: ...

    def close(self) -> None: ...


class SandboxError(RuntimeError):
    pass


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


class DockerSandbox:
    """One container per task, torn down afterwards.

    The container has no network, a memory and process cap, no capabilities beyond the
    default set being dropped, and no way to gain privileges. Every command runs under
    ``timeout`` inside the container, so a hung test kills itself and not the run.
    """

    def __init__(
        self,
        image: str,
        *,
        workdir: str = "/testbed",
        activate: str = "",
        network: bool = False,
        memory: str = "3g",
        cpus: float = 2.0,
        pids: int = 512,
    ) -> None:
        self.workdir = workdir
        self._activate = activate
        self.name = f"mender-{uuid.uuid4().hex[:12]}"
        command = [
            "docker", "run", "--detach", "--rm", "--name", self.name,
            "--memory", memory, "--cpus", str(cpus), "--pids-limit", str(pids),
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "--workdir", workdir,
        ]  # fmt: skip
        if not network:
            command += ["--network", "none"]
        command += [image, "sleep", "infinity"]
        started = subprocess.run(command, capture_output=True)
        if started.returncode != 0:
            raise SandboxError(f"could not start {image}: {_decode(started.stderr).strip()}")

    def run(self, command: str, timeout_s: float = 60.0) -> Result:
        script = f"{self._activate}\ncd {shlex.quote(self.workdir)}\n{command}"
        wrapped = [
            "docker", "exec", "--interactive", self.name,
            "timeout", "--kill-after=5", f"{timeout_s:g}s", "bash", "-c", script,
        ]  # fmt: skip
        try:
            done = subprocess.run(
                wrapped, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=timeout_s + 30,
            )  # fmt: skip
        except subprocess.TimeoutExpired as hung:
            return Result(124, _decode(hung.stdout or b""), timed_out=True)
        # `timeout` exits 124 when it had to stop the command, 137 if it had to kill it.
        return Result(done.returncode, _decode(done.stdout), done.returncode in (124, 137))

    def read(self, path: str) -> str:
        done = subprocess.run(
            ["docker", "exec", "--workdir", self.workdir, self.name, "cat", "--", path],
            capture_output=True,
        )
        if done.returncode != 0:
            raise FileNotFoundError(_decode(done.stderr).strip() or path)
        return _decode(done.stdout)

    def write(self, path: str, content: str) -> None:
        script = 'mkdir -p "$(dirname "$1")" && cat > "$1"'
        done = subprocess.run(
            ["docker", "exec", "--interactive", "--workdir", self.workdir, self.name,
             "sh", "-c", script, "sh", path],
            input=content.encode(), capture_output=True,
        )  # fmt: skip
        if done.returncode != 0:
            raise SandboxError(_decode(done.stderr).strip())

    def copy_in(self, source: str | Path) -> None:
        """Copy a directory's contents from the host into the working directory."""
        done = subprocess.run(
            ["docker", "cp", f"{Path(source).resolve()}/.", f"{self.name}:{self.workdir}"],
            capture_output=True,
        )
        if done.returncode != 0:
            raise SandboxError(_decode(done.stderr).strip())
        # The copy keeps the host user's ownership, and the container's root has no
        # capability to write to another user's files. Hand them to root, from outside
        # the container's own limits.
        owned = subprocess.run(
            ["docker", "exec", "--privileged", "--user", "0", self.name,
             "chown", "-R", "0:0", self.workdir],
            capture_output=True,
        )  # fmt: skip
        if owned.returncode != 0:
            raise SandboxError(_decode(owned.stderr).strip())

    def close(self) -> None:
        subprocess.run(["docker", "kill", self.name], capture_output=True)

    def __enter__(self) -> DockerSandbox:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class LocalSandbox:
    """Commands in a directory on the host. No isolation: for tests and trusted code."""

    def __init__(self, root: str | Path | None = None) -> None:
        self._temp = tempfile.TemporaryDirectory() if root is None else None
        self.root = Path(root if root is not None else self._temp.name).resolve()  # type: ignore[union-attr]

    def _path(self, path: str) -> Path:
        resolved = (self.root / path).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise SandboxError(f"{path} is outside the workspace")
        return resolved

    def run(self, command: str, timeout_s: float = 60.0) -> Result:
        try:
            done = subprocess.run(
                ["bash", "-c", command], cwd=self.root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout_s,
            )  # fmt: skip
        except subprocess.TimeoutExpired as hung:
            return Result(124, _decode(hung.stdout or b""), timed_out=True)
        return Result(done.returncode, _decode(done.stdout))

    def read(self, path: str) -> str:
        return self._path(path).read_text(encoding="utf-8", errors="replace")

    def write(self, path: str, content: str) -> None:
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def close(self) -> None:
        if self._temp is not None:
            self._temp.cleanup()
