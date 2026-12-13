# Design

How mender is put together, and why each piece is the way it is.

![Architecture](architecture.svg)

## The problem

A coding agent is a loop: show a model the issue, let it run commands in the repository,
and take whatever it changed as the answer. The loop is twenty lines. Everything that
decides whether the answer is right sits around it:

- where the commands run, since the model writes them and nobody reviews them first
- what the model can do in one step, and how much of the result it is shown
- what it is shown on step 20 of the things it did on step 3
- how the run ends when the model does not end it
- how anyone finds out afterwards why a run failed

mender is those pieces, each small enough to read, plus the measurement that says what
each one is worth.

## Sandbox (`sandbox.py`)

Every command the model writes runs in a Docker container started for that one task and
removed afterwards.

| Limit | Setting | Why |
|---|---|---|
| Network | none | A fix must come from the repository, not from a search or a `pip install` of a newer release that already has it |
| Memory | 3 GB | A runaway test cannot take the host down |
| CPUs | 2 | A busy loop cannot take the whole machine |
| Processes | 512 | A fork bomb stops at the limit |
| Capabilities | all dropped, `no-new-privileges` | Nothing in a bug fix needs them |
| Time per command | 90 s, enforced by `timeout` inside the container | A hung test kills itself and the run continues |

The time limit runs inside the container on purpose. Killing `docker exec` from the host
leaves the process running in the container; `timeout --kill-after` does not.

Files are written by piping the content to `cat` inside the container, never by building
a shell command around it, so file content with quotes or `$` in it arrives unchanged.

`LocalSandbox` runs the same interface against a local directory. It exists for the unit
tests and is not offered on the command line.

## Tools (`tools.py`)

Two sets, so the difference between them can be measured.

- `bash`: `bash` and `submit`. The model does everything with shell commands.
- `full`: adds `search`, `view`, `edit` and `create`.

What the purpose-built tools change:

- **`view`** returns numbered lines in a 150-line window. `cat` on a 3,000-line Django
  module fills the context with one call.
- **`search`** is `grep -rn` limited to 60 matches, each cut to 300 characters, with a
  message asking for a narrower pattern when there are more.
- **`edit`** replaces one exact string. It refuses when the string is missing or appears
  more than once, and says which. The usual shell alternative, `sed -i`, fails silently:
  a pattern that matches nothing exits 0 and the model believes the fix is in.
- **`create`** writes a whole file, for a reproduction script or a new module.

All tool output is clipped to 6,000 characters, keeping the head and the tail, since the
end of a test log is where the failure is.

Arguments are validated before the tool runs. A missing or misspelled argument comes back
as a message the model can act on, not as a stack trace. Numbers sent as strings are
accepted, because small models send them that way often.

## The loop (`agent.py`)

One model call per step, up to 25 steps. Four things are added to the bare loop.

**A step counter.** Each tool result ends with `[step 7 of 25; 18 left]`. With three
steps left the note says to finish and submit. A model cannot pace a budget it cannot see.

**A repeat warning.** The third identical call in a row gets a line saying it will not
give a different answer.

**A nudge on a reply with no tool call.** Small models sometimes answer in prose. The
loop asks for a tool call and continues; the step still counts.

**A pre-submit check.** `submit` is refused, with the reason, when:

- no tracked file has changed
- only test files have changed (the hidden tests replace them, so such a patch does nothing)
- a changed Python file does not compile

The check uses no model and no hidden information. It refuses at most twice, then lets
the submission through, so a wrong check can cost two steps and never a whole run.

When the budget runs out, whatever is in the working tree is the answer. A run that found
and made the fix but never called `submit` still gets scored.

## Context (`context.py`)

The conversation grows with every command. Sent whole on each turn, the token cost of a
run grows with the square of its length.

`elide` keeps every message in place and cuts the body of each tool result older than
the six most recent to 240 characters, followed by a line saying how much was hidden and
that the command can be run again. The model still sees what it did and in what order.
It loses the text of a file it read fifteen steps ago, and can get it back with one call.

Summarising old steps with a second model call was considered and left out: it adds a
request per step on a quota measured in requests, and a summary can be wrong in ways a
stub cannot.

## Models (`models.py`)

One client for any endpoint that speaks the OpenAI chat-completions format with tool
calls (Gemini, Groq, OpenRouter, OpenAI, a local Ollama). It handles:

- a minimum interval between requests, for per-minute limits
- retries with backoff on 429 and 5xx
- a separate error for a daily quota, so a benchmark run stops cleanly and can be resumed

The assistant message is passed back exactly as it was received. Some providers attach
fields to tool calls that must be returned unchanged on the next turn; rebuilding the
message from parsed parts drops them.

## Benchmark (`bench.py`)

Tasks come from SWE-bench Verified: real issues from open-source Python projects, each
with a container image holding the repository at the commit before the fix, and hidden
tests that fail before the fix and pass after it.

- **Subset.** `benchmarks/verified-30.json` lists the tasks and the rule that selected
  them (a seeded random sample of tasks annotated as under 15 minutes for a person, in
  pure-Python projects). The selection is reproducible with `mender bench sample`.
- **Validation.** `mender bench gold` scores the reference fix for every task in this
  environment. A task whose reference fix does not pass here is left out and named in
  the subset file, since no agent could pass it either.
- **Runs.** One trajectory file per task. A run that stops on a quota or provider error
  is not saved, so running the same command again continues where it stopped.
- **Scoring.** Patches go to the official SWE-bench evaluation, which applies each one
  to a clean container and runs the hidden tests. mender does not reimplement scoring.

The agent's container and the scoring container are different containers. Nothing the
agent does to its own environment can affect how it is scored.

### What is recorded per task

Resolved or not is one bit per task, which is too little to learn from at 30 tasks. Each
task is also placed on a path:

1. produced a patch
2. changed a file the reference fix changes
3. made the failing tests pass
4. broke no passing test (resolved)

plus how the run ended, steps, tokens, time, and submissions refused by the pre-submit
check. Two configurations with the same resolved count can differ clearly on where
their failures sit.

## Report and replay (`report.py`, `viewer.py`)

`mender report` reads `results/*.json` and writes `docs/RESULTS.md`, the chart, and one
self-contained HTML page per run that replays every trajectory step by step: what the
model said, each call, its output, the tokens. Nothing in the README's results section
is typed by hand, and CI fails if the committed report differs from what the results
generate.

## Left out

- **Planning or multiple agents.** One loop is the baseline everything else has to beat;
  adding roles before measuring the single loop hides where the gains come from.
- **Retrieval over an index of the repository.** `grep` in a sandbox is what the
  measured tasks need, and an index adds a build step per task.
- **Running the hidden tests during the run.** The agent never sees them. That is the
  point of the benchmark.
- **Several attempts per task.** A single attempt is reported. More attempts with a
  majority vote would raise the number and the request count together.
