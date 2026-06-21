# Onboarding — Loop Builder

Welcome. This project is **a loop that builds loops**: give it a topic and it builds the
best agentic "main loop" it can — optimizing each component (Supervisor, Planner, Worker,
Critic, **Verifier**, Memory, Guardrails) with its *own* refinement loop, then assembling,
smoke-testing, and improving the weakest part. Read [README.md](README.md) for the full
design; this file gets you running in a few minutes.

## 1. Prerequisites

- **Python 3.11+** with `requests` and `pydantic` (only deps).
- **LM Studio** running locally with a chat model loaded, serving the OpenAI-compatible API:
  - URL: `http://localhost:1234/v1` · default model: `gpt-oss-20b-turboquant-mlx`
  - Change either in [config.py](config.py) (`LM_STUDIO_URL`, `MODEL_NAME`).
- Sanity check the connection:
  ```bash
  python -c "import llm; print(llm.chat([{'role':'user','content':'say hi'}]))"
  ```

## 2. Sixty-second quickstart

```bash
# Build a loop for a topic (writes everything to output/<slug>/)
python build_loop.py "summarize the python modules in this project"

# Run the loop it built (read-only + sandbox by default — safe)
python run_loop.py output/summarize-the-python-modules-in-this-project

# Is a loop running, and on what step?
python status.py
```

## 3. The three CLIs

| Command | Does |
|---|---|
| `python build_loop.py "<topic>"` | Builds the loop: optimizes 7 components + a Skill, assembles, smoke-tests, improves the weakest. |
| `python run_loop.py output/<slug>` | Runs a built loop. Flags unlock capabilities (see §5). |
| `python status.py` | Shows the most recent loop's live status; `--all` lists every loop; add a substring to filter. |

## 4. Watching progress & reading results

Everything lands in `output/<slug>/`:

- **Live:** `python status.py` (current phase/component/turn) or `tail -f output/<slug>/logs/build-detailed.jsonl` (every LLM call as it streams).
- **Summary report:** `report-build.md` / `report-run.md` — scores, by-phase/by-component tables, smoke-test results, timeline.
- **Detailed logs:** `logs/<label>-detailed.md` (readable) and `.jsonl` (machine).
- **Artifacts:** `spec.json` (the built loop), `prompts/<component>.md`, `SKILL.md`, `STATE.md` (human handoff).
- Runs accumulate under `output/<slug>/runs/<timestamp>/`.

## 5. Capabilities & safety gates (opt-in, escalating)

By default a run is **read-only + sandbox** (it can analyze, review, run tests, and draft
files into a sandbox). Unlock more, deliberately:

```bash
python run_loop.py output/<slug> --workdir /path/repo                # safe default
python run_loop.py output/<slug> --workdir /path/repo --allow-write  # edit the repo (Gate 1)
python run_loop.py output/<slug> --workdir /path/repo --allow-write --allow-git  # + commit
python run_loop.py output/<slug> --workdir /path/repo --allow-write --allow-pr   # + push & PR
```

`push`/PR require `--allow-pr` even with `--allow-git`. The **adversarial Verifier** gates
`finish`, so a loop can't claim "done" (or open a PR) without artifact evidence.

## 6. The mental model

```
Builder (meta-loop)                 Main loop (the product it builds)
─────────────────────               ─────────────────────────────────
for each component:                 Supervisor → Planner → Worker(ReAct)
  generate → critique → refine        → Critic → Verifier(gate) → done
assemble → smoke-test → improve     Memory persists · Guardrails on every call
weakest → repeat                    Worker uses real tools (tools.py)
```

Maker ≠ checker everywhere: the generator and the critic/verifier are always *separate*
LLM calls, so nothing grades its own homework.

## 7. Code map (where to look)

| File | Role |
|---|---|
| [config.py](config.py) | connection + caps/thresholds (turn budget, pass threshold, budget ceiling) |
| [llm.py](llm.py) | LM Studio client + global Budget guardrail |
| [components.py](components.py) | the 7 roles + the rubric each is graded against |
| [refine.py](refine.py) | inner loop: build one component well |
| [skills.py](skills.py) | build the loop's SKILL.md |
| [builder.py](builder.py) | outer loop: build all + smoke-test + improve weakest |
| [runtime.py](runtime.py) | the assembled main loop (tools, skill injection, verifier gate) |
| [tools.py](tools.py) | the Worker's real, safety-gated tools |
| [logs.py](logs.py) | detailed logs, summary report, live status file |
| [memory.py](memory.py) | STATE.md + build_state.json |

## 8. Gotchas

- **`gpt-oss` spends `max_tokens` on a hidden reasoning channel first** — keep `max_tokens`
  generous or completions come back empty. `config.REASONING_EFFORT="low"` trims it.
- **Local 20B model** → keep loops small and machine-checkable. The smaller and more
  concrete the success criterion, the better the verifier can enforce it.
- **A build is ~50–70 LLM calls** and a few minutes; the global Budget halts it gracefully
  if it runs long, writing partial state.
- **Stale specs** (built before a tool/component was added) still run — the runtime falls
  back sensibly — but rebuild to get the newest components (e.g. the Verifier) optimized.
