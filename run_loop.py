#!/usr/bin/env python3
"""Driver for a loop AFTER the project has built it.

`build_loop.py` produces output/<slug>/spec.json. This loads that spec and actually
runs the assembled main loop (Supervisor -> Planner -> Worker ReAct -> Critic, with
Memory + Guardrails), printing the turn-by-turn transcript.

Usage:
    python run_loop.py output/<slug>                       # safe: read-only + sandbox
    python run_loop.py output/<slug> --workdir /path/repo  # target a different repo
    python run_loop.py output/<slug> --allow-write [--write-scope src]   # Gate 1
    python run_loop.py output/<slug> --allow-write --allow-git           # + commits
    python run_loop.py output/<slug> --allow-write --allow-pr            # + push & PR

Safety is opt-in and escalating:
  (default)        read-only shell/git; writes land in the run's workspace/ sandbox.
  --allow-write    Gate 1: writes go to the repo (optionally confined to --write-scope).
  --allow-git      Gate 2: git add/commit + new_branch tools (local history only).
  --allow-pr       Gate 2b: push + `gh pr create` (OUTWARD-FACING). Implies --allow-git.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import llm
import logs
from logs import LoopLogger
from runtime import smoke_test
from schemas import LoopSpec
from tools import Toolset


def load_spec(path: str) -> tuple[LoopSpec, Path]:
    p = Path(path)
    base = p if p.is_dir() else p.parent
    if p.is_dir():
        p = p / "spec.json"
    if not p.exists():
        raise SystemExit(f"no spec found at {p}")
    return LoopSpec.model_validate_json(p.read_text()), base


def _take_opt(args: list[str], name: str) -> tuple[list[str], str | None]:
    """Pull `--name value` out of args; return (remaining, value-or-None)."""
    if name in args:
        i = args.index(name)
        val = args[i + 1] if i + 1 < len(args) else None
        return args[:i] + args[i + 2:], val
    return args, None


def main() -> int:
    args = sys.argv[1:]
    args, workdir = _take_opt(args, "--workdir")
    workdir = workdir or "."
    args, write_scope = _take_opt(args, "--write-scope")
    allow_write = "--allow-write" in args
    allow_git = "--allow-git" in args
    allow_pr = "--allow-pr" in args
    allow_web = "--allow-web" in args
    args = [a for a in args
            if a not in ("--allow-write", "--allow-git", "--allow-pr", "--allow-web")]
    if not args:
        print("usage: python run_loop.py output/<slug> [--workdir /path/repo] "
              "[--allow-write [--write-scope DIR]] [--allow-git] [--allow-pr] [--allow-web]")
        return 2
    spec, base = load_spec(args[0])

    # Each run gets its own timestamped folder so run history is preserved.
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_dir = base / "runs" / ts
    run_dir.mkdir(parents=True, exist_ok=True)
    logs.current = LoopLogger(run_dir, label="run", topic=spec.topic)

    write_target = (
        f"repo:{workdir}" + (f"/{write_scope}" if write_scope else "")
        if allow_write else f"sandbox:{run_dir / 'workspace'}"
    )
    caps = []
    if allow_write:
        caps.append("write" + (f"({write_scope})" if write_scope else ""))
    if allow_git or allow_pr:
        caps.append("git")
    if allow_pr:
        caps.append("PR/push")
    if allow_web:
        caps.append("web")
    print(f"\n=== Running built loop ===\n  topic: {spec.topic}")
    print(f"  components: {', '.join(spec.components)}")
    print(f"  read: {workdir}  ·  write: {write_target}")
    print(f"  unlocked: {', '.join(caps) or 'none (read-only + sandbox)'}\n")

    toolset = Toolset(
        workdir=workdir,
        write_dir=str(run_dir / "workspace"),
        allow_repo_write=allow_write,
        write_scope=write_scope,
        allow_git=allow_git,
        allow_pr=allow_pr,
        allow_web=allow_web,
    )
    logs.event(f"run started (workdir={workdir}, caps={caps or 'none'})")
    state = smoke_test(spec, toolset)
    if state.get("verified"):
        status = "verified done"
    elif state["finished"]:
        status = "finished (unverified)"
    elif state.get("blocks"):
        status = f"blocked by verifier ({state['blocks']}x)"
    else:
        status = "stopped (max turns / budget)"
    logs.event(f"run {status}")

    print("--- transcript ---")
    for line in state["transcript"]:
        print(line)
    print("\n--- result ---")
    print(f"plan steps:   {len(state['plan'])}")
    print(f"steps done:   {len(state['done'])}")
    print(f"finished:     {state['finished']}  ·  verified: {state.get('verified')}"
          f"  ·  verifier blocks: {state.get('blocks', 0)}")
    if state.get("summary"):
        print(f"summary:      {state['summary'][:300]}")
    print(f"\nbudget used:  {llm.budget.summary()}")

    reports = logs.current.close(status, llm.budget.summary())
    logs.current = None
    print(f"\nreport:   {reports['report']}")
    print(f"detailed: {reports['detailed']}  (+ {Path(reports['jsonl']).name})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
