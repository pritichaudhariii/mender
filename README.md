# mender

[![CI](https://github.com/pritichaudhariii/mender/actions/workflows/ci.yml/badge.svg)](https://github.com/pritichaudhariii/mender/actions/workflows/ci.yml)

A coding agent built from the ground up and measured on real bugs. Give it an issue and a
repository; it explores the code inside a locked-down container, makes a fix, checks it,
and returns a patch.

It is scored on [SWE-bench Verified](https://www.swebench.com/) with the benchmark's own
evaluation: real issues from Django, SymPy, Sphinx, pytest and pylint, judged by tests
the agent never sees.

| Model (free tier) | Tasks | Resolved |
|---|---|---|
| Gemini 3.1 Flash-Lite | 29 | **16 (55%)** |
| Gemini 3.5 Flash-Lite | 29 | **14 (48%)** |

Read the numbers with their limits: 29 tasks, one attempt each, drawn from the
benchmark's easier tasks (annotated as under 15 minutes for a person). They are not
comparable to a full-leaderboard score. [What the numbers do and do not show](#limits).

No agent framework is used. The loop, the tools, the sandbox and the model client are
about 1,500 lines of typed Python with one runtime dependency (`httpx`).

## One run

Django issue 16801: `ImageField` connects a `post_init` signal handler on every model
even when it has nothing to do, which slows model creation. The agent's eleven steps,
from the [replay page](docs/runs/gemini-3.5-flash-lite__full.html):

| Step | Tool | What it did |
|---|---|---|
| 1 | search | `post_init` across the repository |
| 2–3 | view | `django/db/models/fields/files.py`, lines 360–510 |
| 4 | search | `width_field` in that file |
| 5 | search | `ImageField` under `tests/` |
| 6 | view | the 16 lines around the signal connection |
| 7 | bash | ran `model_fields.test_imagefield` before changing anything |
| 8 | edit | one line |
| 9 | bash | ran the same tests again |
| 10 | bash | `git diff` |
| 11 | submit | |

```diff
-        if not cls._meta.abstract:
+        if not cls._meta.abstract and (self.width_field or self.height_field):
             signals.post_init.connect(self.update_dimension_fields, sender=cls)
```

The hidden tests passed. 51,530 tokens.

## Results

![From patch to resolved](docs/results.svg)

Full tables, including every task: [docs/RESULTS.md](docs/RESULTS.md). Every step of
every run: [docs/runs/](docs/runs/) (download a page and open it; each is one
self-contained HTML file).

### What the runs show

**The step budget, not the fix, is what the weaker run loses on.** Gemini 3.5 Flash-Lite
ran out of its 25 steps on 19 of 29 tasks, and on 12 of those it had not changed a single
file. Its trajectories are almost all `search` and `view`: it reads until the budget is
gone. When it did submit, it was right 10 times out of 10.

**The two models fail in opposite ways.** Gemini 3.1 Flash-Lite writes a reproduction
script, edits early and submits on 19 of 29 tasks, but 5 of those submissions were wrong.
One model is careful and slow, the other quick and less accurate. A single resolved
number (14 against 16) hides this; the stage counts show it.

**Finding the file is not the hard part.** Every patch either model produced touched a
file the reference fix touches (17 of 17 and 25 of 25). The losses come after that:
from the right file to the right change.

**Taking the working tree when the budget runs out is worth keeping.** Six resolved
tasks across the two runs (4 and 2) came from runs that never called `submit`. An agent
that returned nothing on a timeout would have scored 10 and 14.

**The two models solve different tasks.** 11 tasks are resolved by both, 19 by at least
one. The gap between 16 and 19 is what a second attempt with a different model could buy
on this set.

### Comparisons in progress

The same 29 tasks are being run with one piece changed at a time, to measure what each
piece is worth. Each takes more than a day of free-tier quota, and results are added to
[docs/RESULTS.md](docs/RESULTS.md) as they finish.

| Configuration | What changes |
|---|---|
| `steps-40` | 40 steps in place of 25 |
| `bash-only` | only `bash` and `submit`; no `search`, `view`, `edit`, `create` |
| `no-elision` | the model is sent the full history on every turn |
| `no-verify` | `submit` is always accepted |

## Use it on your own repository

Requires Python 3.11+, Docker, and an API key for any provider with an OpenAI-compatible
endpoint (Gemini, Groq, OpenRouter, OpenAI) or a local Ollama.

```bash
pip install -e .
```

```bash
export GEMINI_API_KEY=...
```

```bash
mender solve --repo ~/code/myproject --issue @issue.md --model gemini:gemini-3.5-flash-lite --setup "pip install -e ." --network --out fix.patch
```

The repository is copied into a container, so your working tree is never touched. The
agent's steps print as it works, and the result is a patch you can read and then apply
with `git apply fix.patch`. `--network` is needed only when `--setup` has to download
dependencies; leave it off otherwise.

## Reproduce the benchmark

```bash
pip install -e ".[bench]"
```

```bash
mender bench pull
```

```bash
mender bench gold
```

```bash
mender bench run --model gemini:gemini-3.5-flash-lite --config full
```

```bash
mender bench score gemini-3.5-flash-lite__full
```

```bash
mender report
```

- `pull` downloads the task images (about 50 GB for this subset; x86-64 images, which
  run under emulation on Apple Silicon).
- `gold` scores the reference fixes on your machine first, so a task that cannot pass
  there is known before any agent run.
- `run` stops cleanly when a daily quota is reached. The same command continues from
  where it stopped.

The task list and the rule that selected it are in
[benchmarks/verified-30.json](benchmarks/verified-30.json).

## How it is built

![Architecture](docs/architecture.svg)

| Part | File | What it does |
|---|---|---|
| Sandbox | [mender/sandbox.py](mender/sandbox.py) | One container per task: no network, memory, CPU and process limits, no capabilities, a time limit per command |
| Tools | [mender/tools.py](mender/tools.py) | `bash`, `search`, `view`, `edit`, `create`, `submit`, with validated arguments and clipped output |
| Loop | [mender/agent.py](mender/agent.py) | Step budget the model can see, repeat and no-tool-call guards, a model-free check before a submission is accepted |
| Context | [mender/context.py](mender/context.py) | Old tool output is cut to a stub so cost does not grow with the square of the run |
| Models | [mender/models.py](mender/models.py) | One client for OpenAI-compatible endpoints: pacing, retries, daily-quota detection |
| Benchmark | [mender/bench.py](mender/bench.py) | Task selection, resumable runs, scoring through the official SWE-bench evaluation |
| Report | [mender/report.py](mender/report.py), [mender/viewer.py](mender/viewer.py) | Tables, chart and replay pages generated from the results; CI fails if they drift |

The reasoning behind each choice, and what was left out, is in
[docs/DESIGN.md](docs/DESIGN.md).

## Limits

- **Small sample.** 29 tasks with one attempt each. A difference of two tasks between
  runs (14 against 16) is within what chance alone produces. The stage counts and the
  ways runs end are steadier than the resolved count.
- **Easier tasks.** The subset is drawn from tasks annotated as under 15 minutes for a
  person, in pure-Python projects. Scores on the full 500-task set are lower for every
  system.
- **Small models.** Runs use free-tier models with a daily request limit. Nothing here
  says how the harness does with a frontier model.
- **One task left out.** `psf__requests-1921` is excluded because its tests call a live
  web service and the reference fix itself fails here.
- **Python only.** The pre-submit compile check and the benchmark are Python. The loop
  and tools are not.

## Development

```bash
pip install -e ".[dev]"
```

```bash
make check test
```

32 tests, including one that starts a real container. Lint is `ruff`, types are `mypy --strict`.

## License

MIT
