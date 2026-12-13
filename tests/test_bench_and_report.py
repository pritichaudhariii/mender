from __future__ import annotations

import gzip
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from mender import bench, report, viewer
from mender.agent import Config, Trajectory
from mender.bench import Task, files_in_patch, sample, score, write_predictions
from mender.cli import main, run_name

PATCH = "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n@@ -1 +1 @@\n-x\n+y\n"


def task(i: int, repo: str = "django/django", difficulty: str = "<15 min fix") -> Task:
    return Task(f"t{i:02d}", repo, "1.0", difficulty, f"issue {i}", f"image-{i}", ("pkg/core.py",))


def trajectory(patch: str = PATCH, exit: str = "submitted", steps: int = 3) -> dict[str, Any]:
    step = {
        "index": 1,
        "content": None,
        "prompt_tokens": 10,
        "completion_tokens": 1,
        "model_seconds": 0.1,
        "calls": [
            {"name": "bash", "arguments": {"command": "ls <b>"}, "output": "a\nb", "seconds": 0.1}
        ],
    }
    return {
        "task": "",
        "config": "full",
        "model": "m",
        "steps": [step] * steps,
        "patch": patch,
        "exit": exit,
        "summary": "",
        "rejections": ["sent back"] if exit == "step_limit" else [],
        "prompt_tokens": 900,
        "completion_tokens": 100,
        "seconds": 120.0,
        "error": "",
    }


def verdict(resolved: bool, f2p_fail: int = 0, p2p_fail: int = 0) -> dict[str, Any]:
    return {
        "patch_successfully_applied": True,
        "resolved": resolved,
        "tests_status": {
            "FAIL_TO_PASS": {"success": ["a"], "failure": ["x"] * f2p_fail},
            "PASS_TO_PASS": {"success": ["b"], "failure": ["y"] * p2p_fail},
        },
    }


def test_files_in_patch() -> None:
    two = PATCH + "diff --git a/docs/x.rst b/docs/x.rst\n" + PATCH
    assert files_in_patch(two) == ("pkg/core.py", "docs/x.rst") and files_in_patch("") == ()


def test_sample_is_reproducible_and_filtered() -> None:
    pool = [task(i) for i in range(40)]
    pool += [task(100, repo="scikit-learn/scikit-learn"), task(101, difficulty="1-4 hours")]
    first, again, other = sample(pool, 10, 7), sample(pool, 10, 7), sample(pool, 10, 8)
    assert [t.id for t in first] == [t.id for t in again] != [t.id for t in other]
    assert len(first) == 10 and [t.id for t in first] == sorted(t.id for t in first)
    assert {"t100", "t101"}.isdisjoint(t.id for t in sample(pool, 99, 1)) and len(
        sample(pool, 99, 1)
    ) == 40


def test_score_places_each_run_on_the_path_to_a_fix() -> None:
    tasks = [task(i) for i in range(6)]
    wrong_file = PATCH.replace("pkg/core.py", "pkg/other.py")
    runs = {
        "t00": trajectory(),  # resolved
        "t01": trajectory(),  # fixed the failing tests, broke another
        "t02": trajectory(),  # right file, tests still fail
        "t03": trajectory(wrong_file),  # wrong file
        "t04": trajectory("", exit="step_limit"),  # no patch
    }
    reports = {
        "t00": verdict(True),
        "t01": verdict(False, p2p_fail=2),
        "t02": verdict(False, f2p_fail=1),
        "t03": verdict(False, f2p_fail=1),
    }
    rows = {r["task"]: r for r in score(tasks, runs, reports)}
    assert list(rows) == ["t00", "t01", "t02", "t03", "t04"]  # t05 was never run
    keys = ("patched", "right_file", "fixed_failing_tests", "resolved")
    assert [tuple(rows[t][k] for k in keys) for t in rows] == [
        (True, True, True, True),
        (True, True, True, False),
        (True, True, False, False),
        (True, False, False, False),
        (False, False, False, False),
    ]
    assert rows["t01"]["broke_passing_tests"] == 2 and rows["t04"]["rejections"] == 1
    assert rows["t00"]["steps"] == 3 and rows["t00"]["repo"] == "django"


def test_runs_are_resumable_and_stop_cleanly_on_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = iter(["submitted", "quota", "submitted", "submitted"])
    seen: list[str] = []

    def fake(task: Task, model: Any, config: Config, name: str) -> Trajectory:
        seen.append(task.id)
        return Trajectory(
            task=task.id,
            config=config.name,
            model=name,
            exit=next(outcomes),
            patch=PATCH,
            error="spent",
        )

    monkeypatch.setattr(bench, "run_task", fake)
    tasks = [task(i) for i in range(3)]
    done, stopped = bench.run(tasks, None, Config(), "m", tmp_path)  # type: ignore[arg-type]
    assert (done, stopped) == (1, "quota: spent") and sorted(
        p.name for p in tmp_path.iterdir()
    ) == ["t00.json"]
    done, stopped = bench.run(tasks, None, Config(), "m", tmp_path)  # type: ignore[arg-type]
    assert (done, stopped) == (3, "") and seen == ["t00", "t01", "t01", "t02"]

    predictions = tmp_path / "out" / "p.jsonl"
    assert write_predictions(tmp_path, "run-a", predictions) == 3
    first = json.loads(predictions.read_text().splitlines()[0])
    assert first == {"instance_id": "t00", "model_name_or_path": "run-a", "model_patch": PATCH}
    assert set(bench.load_run(tmp_path)) == {"t00", "t01", "t02"}


def test_official_reports_are_read_from_the_log_tree(tmp_path: Path) -> None:
    for name in ("t00", "t01"):
        folder = tmp_path / "model" / name
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({name: verdict(name == "t00")}))
    reports = bench.read_reports(tmp_path)
    assert reports["t00"]["resolved"] and not reports["t01"]["resolved"]


def results() -> list[dict[str, Any]]:
    tasks = [task(i) for i in range(4)]
    runs = {
        "t00": trajectory(),
        "t01": trajectory(),
        "t02": trajectory("", "step_limit"),
        "t03": trajectory(),
    }
    full = score(
        tasks, runs, {"t00": verdict(True), "t01": verdict(False, f2p_fail=1), "t03": verdict(True)}
    )
    bash = score(tasks[:3], runs, {"t00": verdict(True), "t01": verdict(False, p2p_fail=1)})
    return [
        {"name": "m__full", "model": "m", "config": "full", "rows": full},
        {"name": "m__bash-only", "model": "m", "config": "bash-only", "rows": bash},
    ]


def test_report_tables_and_chart() -> None:
    subset = {
        "dataset": "SWE-bench/SWE-bench_Verified",
        "rule": "a sample",
        "tasks": ["t00", "t01", "t02", "t03"],
    }
    summary = report.summarise(results()[0])
    assert (
        summary["resolved"],
        summary["patched"],
        summary["right_file"],
        summary["step_limit"],
    ) == (2, 3, 3, 1)
    assert (summary["mean_steps"], summary["mean_tokens"], summary["rejections"]) == (3.0, 1000, 1)
    text = report.render_markdown(results(), subset, "results.svg")
    assert "| m | full | 4 | **2 (50%)** | 3.0 | 1,000 | 2.0 |" in text
    assert "| m | bash-only | 3/3 | 2/3 | 2/3 | 1/3 |".replace("3/3", "2/3", 1) in text
    assert "| t01 | f | t |" in text and "| t02 | - | - |" in text and "| t03 | **R** |  |" in text
    assert "![How far each run got on each task](results.svg)" in text
    chart = ET.fromstring(report.render_chart(results()))
    assert sum(1 for el in chart.iter() if el.tag.endswith("rect")) == 1 + 2 * 4


def test_replay_page_escapes_what_the_agent_saw() -> None:
    result = results()[0]
    page = viewer.render(result, {"t00": trajectory(), "t02": trajectory("", "step_limit")})
    assert (
        "2 of 4 tasks resolved" in page
        and "ls &lt;b&gt;" in page
        and "<b>" not in page.split("<body>")[1]
    )
    assert page.count("badge ok") == 1 and page.count("badge bad") == 1 and "(no patch)" in page
    assert viewer._clip("x" * 100, 30).count("x") == 30


def test_report_command_writes_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for folder in ("results", "docs", "benchmarks"):
        Path(folder).mkdir()
    Path("benchmarks/verified-30.json").write_text(
        json.dumps({"dataset": "d", "rule": "r", "tasks": ["t00"]})
    )
    for result in results():
        Path(f"results/{result['name']}.json").write_text(json.dumps(result))
        with gzip.open(f"results/{result['name']}.trajectories.json.gz", "wt") as archive:
            json.dump({"t00": trajectory()}, archive)
    assert main(["report", "--order", "m__full", "m__bash-only"]) == 0
    text = Path("docs/RESULTS.md").read_text()
    assert text.index("| m | full |") < text.index("| m | bash-only |")
    assert Path("docs/results.svg").read_text().startswith("<svg")
    assert sorted(p.name for p in Path("docs/runs").iterdir()) == [
        "m__bash-only.html",
        "m__full.html",
    ]
    assert run_name("gemini:gemini-3.5-flash-lite", "full") == "gemini-3.5-flash-lite__full"
    with pytest.raises(SystemExit):
        main(["bench", "run", "--model", "ollama:x", "--config", "imaginary"])
