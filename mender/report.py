"""Render scored runs as Markdown and an SVG chart."""

from __future__ import annotations

from typing import Any

STAGES = (
    ("patched", "produced a patch"),
    ("right_file", "changed the right file"),
    ("fixed_failing_tests", "made the failing tests pass"),
    ("resolved", "resolved (and broke nothing)"),
)


def summarise(result: dict[str, Any]) -> dict[str, Any]:
    rows = result["rows"]
    n = max(1, len(rows))
    return {
        "name": result["name"],
        "model": result["model"],
        "config": result["config"],
        "tasks": len(rows),
        **{key: sum(1 for r in rows if r[key]) for key, _ in STAGES},
        "submitted": sum(1 for r in rows if r["exit"] == "submitted"),
        "step_limit": sum(1 for r in rows if r["exit"] == "step_limit"),
        "rejections": sum(r["rejections"] for r in rows),
        "mean_steps": round(sum(r["steps"] for r in rows) / n, 1),
        "mean_tokens": round(sum(r["prompt_tokens"] + r["completion_tokens"] for r in rows) / n),
        "mean_seconds": round(sum(r["seconds"] for r in rows) / n),
    }


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "n/a"


def render_markdown(
    results: list[dict[str, Any]], subset: dict[str, Any], chart: str | None = None
) -> str:
    summaries = [summarise(r) for r in results]
    out = [
        "# Results",
        "",
        "Produced by `mender bench run`, `mender bench score` and `mender report`. Patches "
        "are scored by the official SWE-bench evaluation, which applies each one to a clean "
        "checkout and runs the project's hidden tests.",
        "",
        f"- Benchmark: {subset['dataset']}.",
        f"- Tasks: {len(subset['tasks']) - len(subset.get('excluded', {}))}. "
        f"Selection rule: {subset['rule']}.",
        *(
            f"- Left out: `{task}` ({why})."
            for task, why in sorted(subset.get("excluded", {}).items())
        ),
        "- One attempt per task at temperature 0. No retries, no test-time hints, and the "
        "agent never sees the hidden tests.",
        "",
    ]
    if chart:
        out += [f"![How far each run got on each task]({chart})", ""]
    out += [
        "## Resolved",
        "",
        "| Model | Configuration | Tasks | Resolved | Steps per task | Tokens per task | "
        "Minutes per task |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in summaries:
        out.append(
            f"| {s['model']} | {s['config']} | {s['tasks']} | **{s['resolved']} "
            f"({_pct(s['resolved'], s['tasks'])})** | {s['mean_steps']} | "
            f"{s['mean_tokens']:,} | {s['mean_seconds'] / 60:.1f} |"
        )
    out += [
        "",
        "## Where runs stop",
        "",
        "Each column is a stage on the way to a correct fix; a task counted in one column is "
        "counted in every column to its left only if it passed that stage too.",
        "",
        "| Model | Configuration | " + " | ".join(label.capitalize() for _, label in STAGES) + " |",
        "|---|---|" + "---|" * len(STAGES),
    ]
    for s in summaries:
        cells = " | ".join(f"{s[key]}/{s['tasks']}" for key, _ in STAGES)
        out.append(f"| {s['model']} | {s['config']} | {cells} |")
    out += [
        "",
        "## How runs end",
        "",
        "| Model | Configuration | Submitted | Ran out of steps | Submissions sent back by "
        "the pre-submit check |",
        "|---|---|---|---|---|",
    ]
    for s in summaries:
        out.append(
            f"| {s['model']} | {s['config']} | {s['submitted']} | {s['step_limit']} | "
            f"{s['rejections']} |"
        )
    tasks = sorted({r["task"] for result in results for r in result["rows"]})
    out += [
        "",
        "## Every task",
        "",
        "`R` resolved · `t` made the failing tests pass but broke others · `f` changed the "
        "right file · `p` produced a patch · `-` no patch · blank: not run",
        "",
        "| Task | " + " | ".join(s["name"] for s in summaries) + " |",
        "|---|" + "---|" * len(summaries),
    ]
    for task in tasks:
        marks = [
            _mark(next((r for r in result["rows"] if r["task"] == task), None))
            for result in results
        ]
        out.append(f"| {task} | " + " | ".join(marks) + " |")
    return "\n".join(out)


def _mark(row: dict[str, Any] | None) -> str:
    if row is None:
        return ""
    if row["resolved"]:
        return "**R**"
    if row["fixed_failing_tests"]:
        return "t"
    if row["right_file"]:
        return "f"
    return "p" if row["patched"] else "-"


def render_chart(results: list[dict[str, Any]]) -> str:
    """One row of four bars per run: the funnel from patch to resolved."""
    summaries = [summarise(r) for r in results]
    width, left, bar_w, row_h = 900, 250, 400, 118
    height = 62 + row_h * len(summaries)
    colours = ("#b6c2cf", "#7fa8d1", "#3b82c4", "#009E73")
    ink, muted = "#1f2328", "#57606a"
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
        f'height="{height}" role="img" aria-label="For each run, how many tasks reached each '
        'stage from producing a patch to being resolved">',
        "<style>text{font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif;"
        f"fill:{ink}}}.t{{font-size:15px;font-weight:600}}.h{{font-size:13px;font-weight:600}}"
        f".s{{font-size:12px;fill:{muted}}}.v{{font-size:12px;font-weight:600}}</style>",
        f'<rect width="{width}" height="{height}" rx="10" fill="#ffffff"/>',
        '<text x="24" y="30" class="t">From patch to resolved: where each run loses tasks</text>',
    ]
    for i, s in enumerate(summaries):
        y = 52 + i * row_h
        parts.append(f'<text x="24" y="{y + 24}" class="h">{s["model"]}</text>')
        parts.append(
            f'<text x="24" y="{y + 42}" class="s">{s["config"]} · {s["tasks"]} tasks</text>'
        )
        for j, (key, label) in enumerate(STAGES):
            by = y + 6 + j * 24
            w = max(2.0, bar_w * s[key] / max(1, s["tasks"]))
            parts.append(
                f'<rect x="{left}" y="{by}" width="{w:.1f}" height="18" rx="3" fill="{colours[j]}"/>'
            )
            parts.append(f'<text x="{left + w + 8:.1f}" y="{by + 13}" class="v">{s[key]}</text>')
            parts.append(f'<text x="{left + w + 34:.1f}" y="{by + 13}" class="s">{label}</text>')
    parts.append("</svg>")
    return "\n".join(parts)
