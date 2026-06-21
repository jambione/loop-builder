# Loop Builder — a loop that builds loops

Give it a **topic**. It builds the best agentic "main loop" it can for that topic —
and it builds *each component of that loop with its own optimization loop*. That's the
recursion: a loop to build a loop, each piece "built by a loop to make it the best it
can be."

## The two levels

**Main loop (the product it builds)** — your six components plus an adversarial verifier:

| Component | Job | Cadence |
|---|---|---|
| Supervisor / Router | pick which component runs next | every turn |
| Planner | multi-step plan | turn 1 / every N |
| Worker (ReAct) | think → tool → observe | every step |
| Critic / Reflector | evaluate progress, catch errors | every 3–5 steps / on failure |
| **Verifier** (sub-agent) | hard pass/block on the success criterion, vs. evidence | when the worker tries to finish |
| Memory | persist state across turns | persistent |
| Guardrails | tool allowlist, cost/iteration caps | every call |

The **Verifier** is an explicit adversarial sub-agent (low temp + high `reasoning_effort`)
that judges the *artifact*, never the worker's word. It **gates `finish`**: a `BLOCK` feeds
issues back and the loop keeps working (bounded by `VERIFIER_MAX_BLOCKS`); only a `PASS`
lets the loop claim "done" (`verified: true`). Maker ≠ checker, enforced at the stop condition.

**Builder (the meta-loop that builds it):**

- **Inner loop** (`refine.py`): for each component, *generate → critique → refine* until a
  **separate** critic passes it, the iteration cap is hit, or budget runs low. The maker
  never grades its own homework.
- **Outer loop** (`builder.py`): assemble the six → smoke-test on the topic → an independent
  critic scores the run and names the **weakest** component → re-refine just that one →
  repeat. Recursion until good enough or a hard stop.

## Guardrails (so it halts, never runs off a cliff)

- Global **Budget** (`llm.py`): meters every LM Studio call by real token usage; raises
  `BudgetExceeded` past `MAX_CALLS` / `MAX_TOKENS` and finalizes partial state.
- Iteration caps (`config.py`): `INNER_MAX_ITERS`, `OUTER_MAX_ITERS`, `SMOKE_MAX_TURNS`.
- Tool **allowlist** enforced on every Worker action at runtime.

## Run

```bash
python build_loop.py "build a CI failure triage agent"
```

Output lands in `output/<slug>/`:

- `spec.json` — the full `LoopSpec` (6 components + skill, each an optimized prompt + config)
- `prompts/<component>.md` — readable per-component system prompts
- `SKILL.md` — the built project-knowledge skill, injected into the loop at runtime
- `STATE.md` — the human handoff (scores, iteration history, build log)
- `build_state.json` — machine-readable state / log

## Run the loop after it's built

`runtime.py` is the driver that executes an assembled `LoopSpec`. During a build it's
used internally for the smoke-test; to run a built loop on demand:

```bash
python run_loop.py output/<slug>                       # act on this repo
python run_loop.py output/<slug> --workdir /path/repo   # act on a target repo
```

This loads `spec.json` and runs the assembled main loop — Supervisor routes each turn,
Planner plans, Worker works the steps via real allowlisted tools, Critic checks — and
prints the turn-by-turn transcript.

### The Worker's tool layer (`tools.py`)

The Worker drives a real, safety-gated `Toolset` so the loop can **act and self-verify**,
not just talk:

| tool | does | args | needs |
|---|---|---|---|
| `run_shell` | read-only shell: `git log/status/diff`, `ls`, `cat`, `grep`, `find`, `wc` | command string | — |
| `read_file` | read a file in the workdir | path string | — |
| `write_file` | write a file (sandbox, or repo with Gate 1) | `{path, content}` | — |
| `edit_file` | replace an exact substring in a file | `{path, old, new}` | — |
| `list_dir` | list a directory | path string | — |
| `run_tests` | run the test command | command string (default `pytest -q`) | — |
| `finish` | end when the success criterion is met | summary string | — |
| `new_branch` | create + switch to a git branch | branch name | `--allow-git` |
| `git_commit` | stage all + commit | message string | `--allow-git` |
| `open_pr` | push branch + `gh pr create` | `{title, body}` | `--allow-pr` |

Safety is enforced in `tools.py`, not hoped for:
- **command allowlist**; `git` read-only by default (write subcommands need Gate 2)
- **blast radius**: reads confined to `--workdir`; writes confined to the sandbox (default)
  or the repo / `--write-scope` subdir (Gate 1) — path escapes are blocked
- no shell interpolation (argv parsed, `shell=False`), per-command timeout, output truncation
- every call recorded to an audit trail (`Toolset.calls`)

### Capabilities & the safety gates

What a built loop can do, and what each capability requires — **escalating, opt-in**:

| Task | Default | Gate |
|---|---|---|
| Report on data · code review · run/triage tests · author tests (to sandbox) | ✅ | — |
| **Update code in place** (`write_file`/`edit_file` → repo) | ❌ | `--allow-write` (Gate 1, optionally `--write-scope src`) |
| **Branch + commit** (`new_branch`, `git_commit`) | ❌ | `--allow-git` (Gate 2, local history) |
| **Open a pull request** (push + `gh pr create`) | ❌ | `--allow-pr` (Gate 2b, outward-facing; implies `--allow-git`) |

```bash
python run_loop.py output/<slug> --workdir /path/repo                 # read-only + sandbox
python run_loop.py output/<slug> --workdir /path/repo --allow-write   # edit the repo
python run_loop.py output/<slug> --workdir /path/repo --allow-write --allow-git   # + commit
python run_loop.py output/<slug> --workdir /path/repo --allow-write --allow-pr    # + PR
```

`push` is blocked unless `--allow-pr` is set, even with `--allow-git`. PRs use the local
`gh` CLI — **no MCP required** (MCP stays deferred). The adversarial verifier gates `finish`,
so a loop can't claim "done" (or open a PR on the strength of it) without artifact evidence.

Runtime **Guardrails** still gate *which* tools the worker may call (the spec's allowlist);
`tools.py` gates *what each tool may do*.

## Skills — project knowledge, built once, read every run

Alongside the six components, the builder produces a **Skill** (`SKILL.md`) for the topic —
reusable project knowledge so the loop stops re-deriving context from zero each cycle:

> "The reusable unit inside the loop is a skill, not a prompt."

It's built with the same maker/checker discipline as the components (`skills.py`:
generate → independent critic → refine, capped), graded against a rubric that demands a
flat description, concrete conventions, a **Never do** section, and reusable (not one-off)
knowledge. The result is written to `output/<slug>/SKILL.md` and, at runtime, **injected
into the planner / worker / critic** system prompts so intent compounds.

The Skill shows up in build reports as its own row (`component: skill`) with a score.

## Logs & reports

Every build and every run produces two levels of output (`logs.py`):

**Summary report** — `report-build.md` / `report-run.md` at the run root:
outcome, wall time, total calls/tokens/latency, a **by-phase** table (refine / loop /
run_critique), a **by-component** table (score, iterations, passed, calls, tokens), the
**smoke-test results** per outer pass, and a milestone **timeline**.

**Detailed logs** — under `logs/`:
- `<label>-detailed.jsonl` — one line per event; every LLM call carries the *full* prompt,
  full response, token counts, latency, and attribution (phase / component / iteration).
  Machine-parseable.
- `<label>-detailed.md` — the same, rendered readable with truncated previews.

Builds write to `output/<slug>/`. Runs write to `output/<slug>/runs/<timestamp>/`, so run
history accumulates instead of overwriting.

Every `llm.chat` call is captured automatically; callers attach attribution with
`logs.context(phase=..., component=..., iteration=...)`. When no logger is active the
logging helpers are safe no-ops.

## Config

LM Studio connection and all caps live in `config.py` (default model
`gpt-oss-20b-turboquant-mlx` at `localhost:1234`). `reasoning_effort=low` trims the
gpt-oss reasoning channel so completions don't get eaten before content is emitted.

## Layout

```
config.py      connection + caps/thresholds
llm.py         LM Studio client + Budget guardrail
schemas.py     Pydantic models + robust JSON parsing
components.py  the 7 roles (incl. adversarial verifier) + the rubric each is graded against
refine.py      INNER loop: build one component as well as it can be
assemble.py    wire components -> LoopSpec, write artifacts
runtime.py     the assembled main loop (tool layer, skill injection, verifier finish-gate)
tools.py       the Worker's real, safety-gated tools (shell/git, file I/O, tests, git/PR)
skills.py      build the loop's Skill (SKILL.md project knowledge), same loop discipline
builder.py     OUTER loop: build all 7 + skill -> smoke-test -> improve weakest
memory.py      STATE.md + build_state.json
logs.py        logs & reports — detailed LLM logs, summary report, live status file
build_loop.py  CLI: build a loop for a topic
run_loop.py    CLI: run a loop (--allow-write / --allow-git / --allow-pr gates)
status.py      CLI: is a loop running and on what step (reads the live status file)
```

## Non-goals (for now)

No framework, no executing LLM-generated code, no network beyond LM Studio. Tools are
local only — **MCP / external connectors are deliberately deferred** until a concrete
connector earns its slot; the `tool_allowlist` + Guardrails design leaves the seam for it.
