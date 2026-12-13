"""A self-contained HTML page that replays every run step by step."""

from __future__ import annotations

import html
import json
from typing import Any

STYLE = """
:root{color-scheme:light dark;--ink:#1f2328;--muted:#57606a;--line:#d0d7de;--bg:#fff;--soft:#f6f8fa;
--ok:#1a7f37;--bad:#b35900}
@media(prefers-color-scheme:dark){:root{--ink:#e6edf3;--muted:#9198a1;--line:#30363d;--bg:#0d1117;--soft:#161b22;
--ok:#3fb950;--bad:#e3b341}}
body{font:14px/1.5 -apple-system,'Segoe UI',Helvetica,Arial,sans-serif;color:var(--ink);background:var(--bg);
max-width:1000px;margin:0 auto;padding:24px}
h1{font-size:20px;margin:0 0 4px}p.sub{color:var(--muted);margin:0 0 20px}
details{border:1px solid var(--line);border-radius:8px;margin:8px 0;background:var(--bg)}
details>summary{padding:8px 12px;cursor:pointer;list-style:none;display:flex;gap:10px;align-items:baseline}
details>summary::-webkit-details-marker{display:none}
details details{margin:6px 12px;background:var(--soft)}
.badge{font-size:12px;font-weight:600;padding:1px 8px;border-radius:10px;border:1px solid currentColor}
.ok{color:var(--ok)}.bad{color:var(--bad)}.meta{color:var(--muted);font-size:12px;margin-left:auto}
.tool{font-weight:600}.args{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
pre{margin:0;padding:10px 12px;overflow:auto;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;
border-top:1px solid var(--line);white-space:pre-wrap;word-break:break-word;max-height:420px}
"""


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return (
        text[: limit * 2 // 3]
        + f"\n[... {len(text) - limit} characters ...]\n"
        + text[-limit // 3 :]
    )


def render(
    result: dict[str, Any], runs: dict[str, dict[str, Any]], output_limit: int = 2500
) -> str:
    verdict = {row["task"]: row for row in result["rows"]}
    resolved = sum(1 for row in result["rows"] if row["resolved"])
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>mender: {html.escape(result['name'])}</title><style>{STYLE}</style></head><body>",
        f"<h1>{html.escape(result['model'])} · {html.escape(result['config'])}</h1>",
        f"<p class='sub'>{resolved} of {len(result['rows'])} tasks resolved, scored by the official "
        "SWE-bench evaluation. Open a task to replay what the agent did.</p>",
    ]
    for task, run in sorted(runs.items()):
        row = verdict.get(task)
        ok = bool(row and row["resolved"])
        badge = "resolved" if ok else "not resolved"
        tokens = run["prompt_tokens"] + run["completion_tokens"]
        parts.append(
            f"<details><summary><span class='badge {'ok' if ok else 'bad'}'>{badge}</span>"
            f"<strong>{html.escape(task)}</strong><span class='meta'>{len(run['steps'])} steps · "
            f"{tokens:,} tokens · {run['exit'].replace('_', ' ')}</span></summary>"
        )
        for step in run["steps"]:
            if step["content"] and not step["calls"]:
                parts.append(
                    f"<details><summary><span class='tool'>{step['index']}. said</span></summary>"
                    f"<pre>{html.escape(_clip(step['content'], output_limit))}</pre></details>"
                )
            for call in step["calls"]:
                args = json.dumps(call["arguments"], ensure_ascii=False)
                shown = call["arguments"].get("command") or call["arguments"].get("path") or args
                parts.append(
                    f"<details><summary><span class='tool'>{step['index']}. {html.escape(call['name'])}</span>"
                    f"<span class='args'>{html.escape(str(shown)[:160])}</span></summary>"
                    f"<pre>{html.escape(_clip(args, output_limit))}</pre>"
                    f"<pre>{html.escape(_clip(call['output'], output_limit))}</pre></details>"
                )
        patch = run["patch"].strip() or "(no patch)"
        parts.append(
            f"<details><summary><span class='tool'>patch</span></summary>"
            f"<pre>{html.escape(_clip(patch, 6000))}</pre></details></details>"
        )
    parts.append("</body></html>")
    return "\n".join(parts)
