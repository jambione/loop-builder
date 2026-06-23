# Onboarding — Loop Builder

Welcome. This project is **a loop that builds loops**: give it a topic and it builds the
best agentic "main loop" it can — optimizing each component (Supervisor, Planner, Worker,
Critic, **Verifier**, Memory, Guardrails) with its *own* refinement loop, then assembling,
smoke-testing, and improving the weakest part. It also keeps a **live learning
knowledgebase** so each build starts warmer (and cheaper) than the last. Read
[README.md](README.md) for the full design; this file gets you running in a few minutes.

## 0. Where the code is

```
C:\Users\jonmb\repos\loop-builder\loop-builder
```

Pure Python, no build step. Only dependencies are `requests` and `pydantic`. Everything a
build produces is written under `output/<slug>/`; everything it *learns* is written under
`knowledge_base/`.

## 1. Prerequisites

- **Python 3.11+** with `requests` and `pydantic` (the only deps).
- **One LLM backend** (the model is modular — pick whichever you have):

  | `LLM_PROVIDER` | Backend | What you need |
  |---|---|---|
  | `lmstudio` (default) | LM Studio, local | LM Studio running on `:1234` with a chat model loaded |
  | `ollama` | Ollama, local | `ollama serve` running on `:11434`, a model pulled |
  | `github` | GitHub Models, hosted | `GITHUB_TOKEN` env var with `models: read` |
  | `claude` | Claude Code CLI, headless | the `claude` CLI on PATH (or `CLAUDE_BIN` set) |

- Configure it without editing code — put these in a `.env` file in the project root
  (copy [.env.example](.env.example)):

  ```ini
  LLM_PROVIDER=claude
  LLM_MODEL=haiku
  CLAUDE_BIN=C:\Users\jonmb\.local\bin\claude.exe   # only if claude isn't on PATH
  ```

  Per-run overrides: `LLM_MODEL`, `LLM_BASE_URL`, `LLM_API_KEY`, and the spend caps
  `LLM_MAX_CALLS` / `LLM_MAX_TOKENS`.

- Sanity-check the active backend (works for any provider — prints the model's reply):
  ```bash
  python -c "import providers; print('backend:', providers.describe())"
  python -c "import llm; print(llm.chat([{'role':'user','content':'say hi'}]))"
  ```

## 2. Sixty-second quickstart

```bash
# Build a loop for a topic (writes everything to output/<slug>/)
python build_loop.py "build a CI failure triage agent"

# See what the builder has learned across builds
python knowledge.py

# Run the loop it built (read-only + sandbox by default — safe)
python run_loop.py output/build-a-ci-failure-triage-agent

# Is a loop running, and on what step?
python status.py
```

The startup banner prints which backend is active, so you always know what's answering.

## 3. The CLIs

| Command | Does |
|---|---|
| `python build_loop.py "<topic>"` | Builds the loop: optimizes 7 components + a Skill, assembles, smoke-tests, improves the weakest. Warm-starts from the knowledgebase. |
| `python run_loop.py output/<slug>` | Runs a built loop. Flags unlock capabilities (see §6). |
| `python knowledge.py` | Across-builds summary: tokens/build, tokens-per-accepted-component, lessons by role. |
| `python status.py` | Shows the most recent loop's live status; `--all` lists every loop; add a substring to filter. |

## 4. The live learning knowledgebase

Every build is a "mission" that, at close, writes what it learned into `knowledge_base/`;
the next build surfaces the relevant pieces again so it doesn't start cold. This is the
self-improvement layer, and it's designed to *save* tokens, not spend them.

- `knowledge_base/sessions/<ts>-<slug>.md` — a readable journal per build (scores, token
  cost, tokens-per-accepted-component).
- `knowledge_base/lessons/<role>.{jsonl,md}` — distilled lessons per component role, plus
  the winning prompt for each role that passed.
- `knowledge_base/builds.jsonl` — the metrics ledger that proves whether builds are getting
  cheaper over time.

**How it helps:** before refining a component, the builder pulls the best prior prompt +
relevant lessons (mechanical lookup, *no* extra LLM call) and warm-starts from them, which
typically converges in fewer refinement passes. Run two similar topics back-to-back and
watch `tokens_per_build` fall in `python knowledge.py`. Delete `knowledge_base/` anytime to
reset to a cold start.

## 5. Watching progress & reading results

Everything lands in `output/<slug>/`:

- **Live:** `python status.py`, or `tail -f output/<slug>/logs/build-status.txt` (stdout is
  buffered when piped, so the status file is the reliable live view).
- **Summary report:** `report-build.md` — scores, by-phase/by-component tables (incl. a
  **tok/accept** column = cost per *accepted* change), smoke-test results, timeline.
- **Detailed logs:** `logs/build-detailed.md` (readable) and `.jsonl` (machine; one line
  per LLM call with full prompt/response/tokens).
- **Artifacts:** `spec.json` (the built loop), `prompts/<component>.md`, `SKILL.md`,
  `STATE.md` (human handoff).
- Runs accumulate under `output/<slug>/runs/<timestamp>/`.

## 6. Capabilities & safety gates (opt-in, escalating)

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

## 7. The mental model

```
Builder (meta-loop)                 Main loop (the product it builds)
─────────────────────               ─────────────────────────────────
for each component:                 Supervisor → Planner → Worker(ReAct)
  retrieve (KB warm-start)            → Critic → Verifier(gate) → done
  generate → critique → refine      Memory persists · Guardrails on every call
assemble → smoke-test → improve     Worker uses real tools (tools.py)
weakest → repeat → capture (KB)
```

Maker ≠ checker everywhere: the generator and the critic/verifier are always *separate* LLM
calls, so nothing grades its own homework. The backend behind every call is pluggable.

## 8. Code map (where to look)

| File | Role |
|---|---|
| [config.py](config.py) | provider presets + caps/thresholds (overridable via env) |
| [providers.py](providers.py) | pluggable backends: OpenAI-compatible (LM Studio/Ollama/GitHub) + Claude CLI |
| [llm.py](llm.py) | backend-agnostic `chat()` + global Budget guardrail |
| [knowledge.py](knowledge.py) | live learning knowledgebase: capture lessons, warm-start next build |
| [components.py](components.py) | the 7 roles + the rubric each is graded against |
| [refine.py](refine.py) | inner loop: build one component well (warm-started from the KB) |
| [skills.py](skills.py) | build the loop's SKILL.md |
| [builder.py](builder.py) | outer loop: build all + smoke-test + improve weakest + capture |
| [runtime.py](runtime.py) | the assembled main loop (tools, skill injection, verifier gate) |
| [tools.py](tools.py) | the Worker's real, safety-gated tools |
| [logs.py](logs.py) | detailed logs, summary report, live status file |
| [memory.py](memory.py) | STATE.md + build_state.json |

## 9. Gotchas

- **Pick the right backend for the job.** Local (LM Studio/Ollama) is free but lower-quality
  and needs the server running. Hosted (GitHub Models) and the **Claude CLI** are stronger
  but metered — see cost notes below.
- **Claude CLI is slower and costlier per call.** Each call is a fresh `claude -p`
  subprocess (~15-25s cold start) that re-sends a large cached context (~20k tokens/call).
  A full build is ~50-70 calls, so use `LLM_MODEL=haiku` and a cap (`LLM_MAX_CALLS`) for
  test runs. It also auto-strips the nested-session guard so it works even when driven from
  inside another Claude session.
- **Cap spend before a metered run:** `LLM_MAX_CALLS` is usually the meaningful bound for
  hosted models (large fixed context per call); `LLM_MAX_TOKENS` is the other ceiling. Both
  halt the build gracefully and still write partial state + capture to the knowledgebase.
- **`gpt-oss` spends `max_tokens` on a hidden reasoning channel first** — keep `max_tokens`
  generous or completions come back empty. `config.REASONING_EFFORT="low"` trims it.
- **Smaller local models** → keep loops small and machine-checkable. The more concrete the
  success criterion, the better the verifier can enforce it.
- **Stale specs** (built before a component was added) still run — the runtime falls back
  sensibly — but rebuild to get the newest components optimized.
