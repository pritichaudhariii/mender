"""Command line entry point."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mender import __version__

SUBSET = Path("benchmarks/verified-30.json")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mender", description="A coding agent for real repositories."
    )
    parser.add_argument("--version", action="version", version=f"mender {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    solve = sub.add_parser("solve", help="fix an issue in a repository of your own")
    solve.add_argument("--repo", type=Path, required=True, help="a git repository on this machine")
    solve.add_argument(
        "--issue", required=True, help="the issue text, or @file to read it from a file"
    )
    solve.add_argument("--model", required=True, help="<provider>:<model>")
    solve.add_argument("--image", default="python:3.12", help="container image to work in")
    solve.add_argument("--setup", default="", help="shell command to run in the container first")
    solve.add_argument(
        "--network", action="store_true", help="allow network access during setup and the run"
    )
    solve.add_argument("--config", default="full")
    solve.add_argument("--min-interval", type=float, default=0.0)
    solve.add_argument("--out", type=Path, help="write the patch here instead of standard output")
    solve.set_defaults(fn=_solve)

    bench = sub.add_parser("bench", help="SWE-bench Verified: sample, pull, run, score")
    actions = bench.add_subparsers(dest="action", required=True)
    pick = actions.add_parser("sample", help="choose the task subset")
    pick.add_argument("--n", type=int, default=30)
    pick.add_argument("--seed", type=int, default=2026)
    pick.set_defaults(fn=_sample)
    actions.add_parser("pull", help="download the task images").set_defaults(fn=_pull)
    gold = actions.add_parser("gold", help="check that the reference fixes pass on this machine")
    gold.set_defaults(fn=_gold)
    run = actions.add_parser("run", help="run the agent on the subset (resumable)")
    run.add_argument("--model", required=True)
    run.add_argument("--config", default="full")
    run.add_argument("--min-interval", type=float, default=4.2)
    run.add_argument("--limit", type=int, help="stop after this many tasks")
    run.set_defaults(fn=_run)
    score = actions.add_parser("score", help="score a run with the official evaluation")
    score.add_argument("name", help="a folder under runs/")
    score.set_defaults(fn=_score)

    report = sub.add_parser("report", help="render results as Markdown, a chart and replay pages")
    report.add_argument("--out", type=Path, default=Path("docs/RESULTS.md"))
    report.add_argument("--chart", type=Path, default=Path("docs/results.svg"))
    report.add_argument("--pages", type=Path, default=Path("docs/runs"))
    report.add_argument("--order", nargs="*", default=[], help="run names, in display order")
    report.set_defaults(fn=_report)

    args = parser.parse_args(argv)
    return int(args.fn(args))


def _model(spec: str, min_interval: float) -> Any:
    from mender.models import ChatModel, load_env

    load_env()
    return ChatModel(spec, min_interval_s=min_interval)


def _config(name: str) -> Any:
    from mender.bench import CONFIGS

    if name not in CONFIGS:
        raise SystemExit(f"unknown configuration {name!r}; choose from {', '.join(CONFIGS)}")
    return CONFIGS[name]


def run_name(model: str, config: str) -> str:
    return f"{model.split(':', 1)[-1]}__{config}"


def _solve(args: argparse.Namespace) -> int:
    from mender.agent import solve
    from mender.sandbox import DockerSandbox

    issue = (
        Path(args.issue[1:]).read_text(encoding="utf-8")
        if args.issue.startswith("@")
        else args.issue
    )
    model = _model(args.model, args.min_interval)
    with DockerSandbox(args.image, workdir="/workspace", network=args.network) as sandbox:
        sandbox.copy_in(args.repo)
        if args.setup:
            done = sandbox.run(args.setup, 600)
            if not done.ok:
                print(done.output[-2000:], file=sys.stderr)
                return 2
        sandbox.run("git config --global --add safe.directory /workspace", 30)

        def show(step: Any) -> None:
            for call in step.calls:
                shown = call.arguments.get("command") or call.arguments.get("path") or ""
                print(f"{step.index:>3}  {call.name:<7} {str(shown)[:90]}", file=sys.stderr)

        run = solve(issue, sandbox, model, _config(args.config), on_step=show)
    print(
        f"{run.exit} after {len(run.steps)} steps, {run.prompt_tokens + run.completion_tokens:,} tokens",
        file=sys.stderr,
    )
    if run.error:
        print(run.error, file=sys.stderr)
    if args.out:
        args.out.write_text(run.patch, encoding="utf-8")
    else:
        print(run.patch, end="")
    return 0 if run.patch.strip() else 1


def _subset() -> dict[str, Any]:
    if not SUBSET.exists():
        raise SystemExit(f"{SUBSET} not found; run `mender bench sample` first")
    data: dict[str, Any] = json.loads(SUBSET.read_text(encoding="utf-8"))
    return data


def _scored_ids() -> list[str]:
    """The subset minus the tasks whose reference fix does not pass in this environment."""
    subset = _subset()
    excluded = subset.get("excluded", {})
    return [task for task in subset["tasks"] if task not in excluded]


def _sample(args: argparse.Namespace) -> int:
    from mender.bench import DATASET, LIGHT_REPOS, load_tasks, sample

    tasks = sample(load_tasks(), args.n, args.seed)
    repos = ", ".join(r.split("/")[1] for r in LIGHT_REPOS)
    SUBSET.parent.mkdir(parents=True, exist_ok=True)
    SUBSET.write_text(
        json.dumps(
            {
                "dataset": DATASET,
                "rule": f"a random sample of {args.n} (seed {args.seed}) from the tasks annotated "
                f"as '<15 min fix' in the pure-Python projects ({repos})",
                "tasks": [t.id for t in tasks],
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"{len(tasks)} tasks written to {SUBSET}")
    return 0


def _pull(args: argparse.Namespace) -> int:
    from mender.bench import load_tasks, pull

    failed = [t.id for t in load_tasks(_subset()["tasks"]) if not pull(t)]
    print(f"could not pull: {', '.join(failed)}" if failed else "all task images are present")
    return 1 if failed else 0


def _gold(args: argparse.Namespace) -> int:
    from mender.bench import evaluate, read_reports

    ids = _scored_ids()
    reports = read_reports(evaluate("gold", "gold", Path("runs/_eval"), ids))
    broken = [i for i in ids if not reports.get(i, {}).get("resolved")]
    print(f"{len(ids) - len(broken)} of {len(ids)} reference fixes pass here")
    if broken:
        print("not passing: " + ", ".join(broken))
    return 1 if broken else 0


def _run(args: argparse.Namespace) -> int:
    from mender.bench import load_tasks, run

    config = _config(args.config)  # reject an unknown name before loading anything
    tasks = load_tasks(_scored_ids())[: args.limit]
    name = run_name(args.model, args.config)
    completed, stopped = run(
        tasks, _model(args.model, args.min_interval), config,
        args.model.split(":", 1)[-1], Path("runs") / name,
    )  # fmt: skip
    print(f"{completed} of {len(tasks)} tasks done in runs/{name}")
    if stopped:
        print(f"stopped: {stopped[:300]}\nrun the same command to resume", file=sys.stderr)
        return 3
    return 0


def _score(args: argparse.Namespace) -> int:
    from mender.bench import evaluate, load_run, load_tasks, read_reports, score, write_predictions

    directory = Path("runs") / args.name
    scored = set(_scored_ids())
    runs = {task: run for task, run in load_run(directory).items() if task in scored}
    if not runs:
        raise SystemExit(f"no trajectories in {directory}")
    predictions = Path("runs/_eval") / f"{args.name}.jsonl"
    write_predictions(directory, args.name, predictions)
    patched = [task for task, run in runs.items() if run["patch"].strip()]
    reports = (
        read_reports(evaluate(predictions.resolve(), args.name, Path("runs/_eval"), patched))
        if patched
        else {}
    )
    tasks = load_tasks(runs)
    rows = score(tasks, runs, reports)
    model, _, config = args.name.partition("__")
    result = {"name": args.name, "model": model, "config": config, "rows": rows}
    Path("results").mkdir(exist_ok=True)
    Path(f"results/{args.name}.json").write_text(
        json.dumps(result, indent=1) + "\n", encoding="utf-8"
    )
    with gzip.open(f"results/{args.name}.trajectories.json.gz", "wt", encoding="utf-8") as archive:
        json.dump(runs, archive)
    resolved = sum(1 for r in rows if r["resolved"])
    print(f"{args.name}: {resolved} of {len(rows)} resolved")
    return 0


def _report(args: argparse.Namespace) -> int:
    from mender import report, viewer

    results = [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path("results").glob("*.json"))
    ]
    if not results:
        raise SystemExit("no scored runs in results/")
    position = {name: i for i, name in enumerate(args.order)}
    results.sort(key=lambda r: (position.get(r["name"], len(position)), r["name"]))
    args.chart.write_text(report.render_chart(results) + "\n", encoding="utf-8")
    args.out.write_text(
        report.render_markdown(results, _subset(), args.chart.name) + "\n", encoding="utf-8"
    )
    args.pages.mkdir(parents=True, exist_ok=True)
    for result in results:
        archive = Path(f"results/{result['name']}.trajectories.json.gz")
        if archive.exists():
            with gzip.open(archive, "rt", encoding="utf-8") as handle:
                runs = json.load(handle)
            (args.pages / f"{result['name']}.html").write_text(
                viewer.render(result, runs), encoding="utf-8"
            )
    print(f"{len(results)} runs in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
