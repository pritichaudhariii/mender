# Results

Produced by `mender bench run`, `mender bench score` and `mender report`. Patches are scored by the official SWE-bench evaluation, which applies each one to a clean checkout and runs the project's hidden tests.

- Benchmark: SWE-bench/SWE-bench_Verified.
- Tasks: 29. Selection rule: a random sample of 30 (seed 2026) from the tasks annotated as '<15 min fix' in the pure-Python projects (django, sympy, pytest, requests, sphinx, pylint, flask).
- Left out: `psf__requests-1921` (its tests call a live web service, and the reference fix itself fails 3 of them here).
- One attempt per task at temperature 0. No retries, no test-time hints, and the agent never sees the hidden tests.

![How far each run got on each task](results.svg)

## Resolved

| Model | Configuration | Tasks | Resolved | Steps per task | Tokens per task | Minutes per task |
|---|---|---|---|---|---|---|
| gemini-3.5-flash-lite | full | 29 | **14 (48%)** | 23.4 | 130,062 | 1.8 |
| gemini-3.1-flash-lite | full | 29 | **16 (55%)** | 22.7 | 121,968 | 2.1 |
| gemini-3.5-flash-lite | bash-only | 29 | **5 (17%)** | 24.4 | 97,971 | 2.6 |
| gemini-3.5-flash-lite | no-elision | 29 | **16 (55%)** | 22.7 | 202,884 | 2.5 |
| gemini-3.5-flash-lite | steps-40 | 29 | **20 (69%)** | 32.3 | 202,123 | 2.9 |

## Where runs stop

Each column is a stage on the way to a correct fix; a task counted in one column is counted in every column to its left only if it passed that stage too.

| Model | Configuration | Produced a patch | Changed the right file | Made the failing tests pass | Resolved (and broke nothing) |
|---|---|---|---|---|---|
| gemini-3.5-flash-lite | full | 17/29 | 17/29 | 14/29 | 14/29 |
| gemini-3.1-flash-lite | full | 25/29 | 25/29 | 17/29 | 16/29 |
| gemini-3.5-flash-lite | bash-only | 5/29 | 5/29 | 5/29 | 5/29 |
| gemini-3.5-flash-lite | no-elision | 21/29 | 21/29 | 16/29 | 16/29 |
| gemini-3.5-flash-lite | steps-40 | 24/29 | 24/29 | 20/29 | 20/29 |

## How runs end

| Model | Configuration | Submitted | Ran out of steps | Submissions sent back by the pre-submit check |
|---|---|---|---|---|
| gemini-3.5-flash-lite | full | 10 | 19 | 0 |
| gemini-3.1-flash-lite | full | 19 | 10 | 2 |
| gemini-3.5-flash-lite | bash-only | 5 | 24 | 8 |
| gemini-3.5-flash-lite | no-elision | 12 | 17 | 0 |
| gemini-3.5-flash-lite | steps-40 | 19 | 10 | 0 |

## Every task

`R` resolved · `t` made the failing tests pass but broke others · `f` changed the right file · `p` produced a patch · `-` no patch · blank: not run

| Task | gemini-3.5-flash-lite__full | gemini-3.1-flash-lite__full | gemini-3.5-flash-lite__bash-only | gemini-3.5-flash-lite__no-elision | gemini-3.5-flash-lite__steps-40 |
|---|---|---|---|---|---|
| django__django-10097 | **R** | **R** | - | **R** | **R** |
| django__django-10914 | **R** | **R** | - | **R** | **R** |
| django__django-11951 | **R** | f | **R** | **R** | **R** |
| django__django-11964 | - | - | - | - | **R** |
| django__django-12304 | **R** | **R** | - | **R** | **R** |
| django__django-12308 | f | f | - | f | f |
| django__django-12741 | **R** | **R** | - | **R** | **R** |
| django__django-13089 | - | **R** | - | - | **R** |
| django__django-14580 | - | f | - | **R** | **R** |
| django__django-14787 | f | f | - | f | **R** |
| django__django-14999 | - | f | - | - | f |
| django__django-15277 | **R** | **R** | **R** | **R** | **R** |
| django__django-15851 | **R** | t | **R** | **R** | **R** |
| django__django-16145 | - | **R** | - | f | f |
| django__django-16255 | **R** | **R** | - | **R** | **R** |
| django__django-16801 | **R** | **R** | **R** | **R** | **R** |
| django__django-17029 | **R** | **R** | - | **R** | **R** |
| django__django-9296 | **R** | **R** | **R** | **R** | **R** |
| pylint-dev__pylint-7277 | - | **R** | - | **R** | **R** |
| pytest-dev__pytest-7432 | **R** | f | - | f | **R** |
| sphinx-doc__sphinx-10449 | - | - | - | - | - |
| sphinx-doc__sphinx-7462 | f | f | - | - | f |
| sphinx-doc__sphinx-9258 | - | f | - | - | **R** |
| sphinx-doc__sphinx-9367 | **R** | **R** | - | **R** | **R** |
| sphinx-doc__sphinx-9711 | - | - | - | f | - |
| sympy__sympy-15875 | - | **R** | - | - | - |
| sympy__sympy-16766 | **R** | **R** | - | **R** | **R** |
| sympy__sympy-18189 | - | - | - | - | - |
| sympy__sympy-19495 | - | **R** | - | **R** | - |
