"""Run the agent on SWE-bench Verified and score it with the official harness.

The benchmark gives each task as a repository at a commit, the text of a real GitHub
issue, and a container image with the project's dependencies installed. The agent
works in that container and produces a patch. Scoring is not done here: the patches
are handed to the benchmark's own evaluation, which applies each one to a clean copy,
runs the project's hidden tests, and decides.
"""

from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mender.agent import Config, Model, Trajectory, solve
from mender.sandbox import DockerSandbox

DATASET = "SWE-bench/SWE-bench_Verified"
ACTIVATE = "source /opt/miniconda3/bin/activate && conda activate testbed"
PLATFORM = "linux/amd64"

# Projects that are pure Python, so their published images run acceptably under
# emulation on an ARM laptop. The compiled scientific stack is left out for that reason.
LIGHT_REPOS = (
    "django/django",
    "sympy/sympy",
    "pytest-dev/pytest",
    "psf/requests",
    "sphinx-doc/sphinx",
    "pylint-dev/pylint",
    "pallets/flask",
)

CONFIGS = {
    "full": Config(name="full"),
    "bash-only": Config(name="bash-only", tools="bash"),
    "no-elision": Config(name="no-elision", context="all"),
    "no-verify": Config(name="no-verify", verify=False),
    "steps-40": Config(name="steps-40", max_steps=40),
}


@dataclass(frozen=True)
class Task:
    id: str
    repo: str
    version: str
    difficulty: str
    issue: str
    image: str
    gold_files: tuple[str, ...]


def files_in_patch(patch: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(re.findall(r"^diff --git a/(\S+) b/", patch, flags=re.M)))


def load_tasks(ids: Iterable[str] | None = None) -> list[Task]:
    from datasets import load_dataset

    wanted = set(ids) if ids is not None else None
    tasks = [
        Task(
            id=row["instance_id"],
            repo=row["repo"],
            version=row["version"],
            difficulty=row["difficulty"],
            issue=row["problem_statement"],
            image=row["image"],
            gold_files=files_in_patch(row["patch"]),
        )
        for row in load_dataset(DATASET, split="test")
        if wanted is None or row["instance_id"] in wanted
    ]
    return sorted(tasks, key=lambda t: t.id)


def sample(tasks: list[Task], n: int, seed: int, difficulty: str = "<15 min fix") -> list[Task]:
    """A reproducible sample of the short tasks in the pure-Python projects."""
    pool = [t for t in tasks if t.repo in LIGHT_REPOS and t.difficulty == difficulty]
    chosen = random.Random(seed).sample(pool, min(n, len(pool)))
    return sorted(chosen, key=lambda t: t.id)


def pull(task: Task) -> bool:
    """Fetch a task's image. The images are published for x86-64 only."""
    done = subprocess.run(
        ["docker", "pull", "--quiet", "--platform", PLATFORM, task.image], capture_output=True
    )
    return done.returncode == 0


def run_task(task: Task, model: Model, config: Config, model_name: str) -> Trajectory:
    with DockerSandbox(task.image, activate=ACTIVATE) as sandbox:
        return solve(task.issue, sandbox, model, config, task=task.id, model_name=model_name)


def run(
    tasks: list[Task], model: Model, config: Config, model_name: str, out: Path
) -> tuple[int, str]:
    """Run every task that has no saved trajectory yet. Returns (completed, why stopped).

    A run that hit a quota or a model error is not saved, so the same command picks up
    where it stopped.
    """
    out.mkdir(parents=True, exist_ok=True)
    completed = 0
    for task in tasks:
        path = out / f"{task.id}.json"
        if path.exists():
            completed += 1
            continue
        trajectory = run_task(task, model, config, model_name)
        if trajectory.exit in ("quota", "model_error"):
            return completed, f"{trajectory.exit}: {trajectory.error}"
        path.write_text(json.dumps(trajectory.to_dict(), indent=1) + "\n", encoding="utf-8")
        completed += 1
        print(
            f"{task.id:<34} {trajectory.exit:<10} {len(trajectory.steps):>2} steps  "
            f"{trajectory.prompt_tokens + trajectory.completion_tokens:>7} tokens  "
            f"{'patch' if trajectory.patch.strip() else 'no patch'}",
            flush=True,
        )
    return completed, ""


def load_run(directory: Path) -> dict[str, dict[str, Any]]:
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))
    }


def write_predictions(directory: Path, name: str, path: Path) -> int:
    """The benchmark's submission format: one JSON object per task."""
    rows = [
        {"instance_id": task, "model_name_or_path": name, "model_patch": run["patch"]}
        for task, run in load_run(directory).items()
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return len(rows)


def evaluate(
    predictions: Path | str, run_id: str, workdir: Path, ids: list[str], workers: int = 2
) -> Path:
    """Score predictions with the official SWE-bench evaluation. Returns its log folder."""
    workdir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, "-m", "swebench.harness.run_evaluation",
        "--dataset_name", DATASET, "--predictions_path", str(predictions),
        "--run_id", run_id, "--max_workers", str(workers), "--instance_ids", *ids,
    ]  # fmt: skip
    subprocess.run(
        command, cwd=workdir, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    )
    return workdir / "logs" / "run_evaluation" / run_id


def read_reports(log_dir: Path) -> dict[str, dict[str, Any]]:
    """The per-task verdicts written by the official evaluation."""
    out: dict[str, dict[str, Any]] = {}
    for path in log_dir.glob("*/*/report.json"):
        out.update(json.loads(path.read_text(encoding="utf-8")))
    return out


def score(
    tasks: list[Task], runs: dict[str, dict[str, Any]], reports: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """One row per task: how far down the path to a correct fix the run got.

    produced a patch → changed the right file → made the failing tests pass →
    broke nothing else (= resolved)
    """
    rows = []
    for task in tasks:
        run = runs.get(task.id)
        if run is None:
            continue
        report = reports.get(task.id, {})
        status = report.get("tests_status", {})
        f2p, p2p = status.get("FAIL_TO_PASS", {}), status.get("PASS_TO_PASS", {})
        touched = files_in_patch(run["patch"])
        rows.append(
            {
                "task": task.id,
                "repo": task.repo.split("/")[1],
                "exit": run["exit"],
                "steps": len(run["steps"]),
                "prompt_tokens": run["prompt_tokens"],
                "completion_tokens": run["completion_tokens"],
                "seconds": run["seconds"],
                "rejections": len(run["rejections"]),
                "patched": bool(run["patch"].strip()),
                "right_file": bool(set(touched) & set(task.gold_files)),
                "applied": bool(report.get("patch_successfully_applied")),
                "fixed_failing_tests": bool(f2p.get("success")) and not f2p.get("failure"),
                "broke_passing_tests": len(p2p.get("failure", [])),
                "resolved": bool(report.get("resolved")),
            }
        )
    return rows
