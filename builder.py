"""Outer loop: build the whole main loop, then improve its weakest piece.

  1. Refine all six components (each via its own inner loop).
  2. Assemble them into a LoopSpec; write artifacts.
  3. Smoke-test the assembled loop on the topic.
  4. A separate critic scores the run and names the weakest component.
  5. If it passes or the outer cap is hit -> finalize. Otherwise re-refine just the
     weakest component with the run feedback and repeat.

This is "a loop to build a loop", with the recursion the user asked for: the loop
keeps improving itself until it is good enough or it hits a hard stop.
"""
from __future__ import annotations

import config
import knowledge
import llm
import logs
from assemble import assemble, write_spec
from components import ORDER, ROLE_BY_NAME
from logs import LoopLogger
from memory import Memory
from refine import refine_component
from runtime import smoke_test
from schemas import ComponentSpec, RunCritique, parse_json
from skills import build_skill
from tools import Toolset


def _score_run(spec, state) -> RunCritique:
    transcript = "\n".join(state["transcript"])
    system = (
        "You are an independent evaluator of an agentic loop's smoke-test run. "
        "You did not build it. Judge whether the loop made coherent forward progress "
        "(routed sensibly, planned, worked, self-checked) for the topic. "
        "Respond with JSON only: "
        '{"score": 0-10, "passed": bool, "weakest_component": one of '
        f"{ORDER}, " '"reasoning": "..", "actionable_fixes": [".."]}. '
        f"passed=true only if score >= {config.PASS_THRESHOLD}."
    )
    user = f"Topic: {spec.topic}\n\nRun transcript:\n{transcript}\n\nGrade the run. JSON only."
    with logs.context(phase="run_critique", component="run"):
        raw = llm.system_user(system, user, temperature=0.2)
    try:
        crit = parse_json(raw, RunCritique)
    except Exception:
        crit = RunCritique(score=5.0, passed=False, weakest_component="worker",
                           reasoning="unparseable critique; defaulting")
    if crit.weakest_component not in ORDER:
        crit.weakest_component = "worker"
    return crit


def build(topic: str) -> dict:
    mem = Memory(topic)
    logs.current = LoopLogger(mem.dir, label="build", topic=topic)
    mem.event(f"starting build for: {topic}")
    specs: dict[str, ComponentSpec] = {}
    crits: dict[str, object] = {}     # best critique per component, for the knowledgebase
    skill_name, skill_md = "", ""
    status = "in progress"
    notes = ""

    try:
        # --- 1. inner loops: build every component ---------------------------
        for name in ORDER:
            # Surface prior knowledge for this role (mechanical, char-budgeted, no LLM).
            kb = knowledge.retrieve(name, topic)
            if kb["injected_chars"]:
                logs.metric("warm_start", component=name,
                            injected_chars=kb["injected_chars"],
                            lessons=len(kb["lessons"]), seeded=bool(kb["seed_prompt"]))
            spec, crit, iters = refine_component(
                ROLE_BY_NAME[name], topic, mem,
                seed_prompt=kb["seed_prompt"], lessons=kb["lessons"],
            )
            specs[name] = spec
            crits[name] = crit

        # --- 1b. build the Skill (project knowledge), same loop discipline ---
        skill_name, skill_md, _, _ = build_skill(topic, mem)
        mem.save_json()

        # --- 2-6. outer loop: assemble, smoke-test, improve weakest ----------
        run_crit = None
        for outer in range(1, config.OUTER_MAX_ITERS + 1):
            spec = assemble(topic, specs, version=outer,
                            skill_name=skill_name, skill=skill_md)
            write_spec(spec, mem.dir)
            mem.event(f"outer pass {outer}: assembled {len(specs)} components")

            toolset = Toolset(workdir=".", write_dir=str(mem.dir / "workspace"))
            state = smoke_test(spec, toolset)
            run_crit = _score_run(spec, state)
            mem.event(
                f"outer pass {outer}: smoke-test scored {run_crit.score}/10 "
                f"(weakest: {run_crit.weakest_component})"
            )
            logs.metric("smoke_result", outer=outer, score=run_crit.score,
                        weakest=run_crit.weakest_component, passed=run_crit.passed)

            if run_crit.passed or run_crit.score >= config.PASS_THRESHOLD:
                break
            if outer == config.OUTER_MAX_ITERS or llm.budget.nearly_exhausted(6):
                break

            # Recurse: re-refine only the weakest component with run feedback.
            weak = run_crit.weakest_component
            feedback = "\n".join(f"- {f}" for f in run_crit.actionable_fixes) or run_crit.reasoning
            mem.event(f"re-refining weakest component: {weak}")
            new_spec, new_crit, _ = refine_component(
                ROLE_BY_NAME[weak], topic, mem, seed_feedback=feedback
            )
            specs[weak] = new_spec
            crits[weak] = new_crit

        # final write
        write_spec(assemble(topic, specs, skill_name=skill_name, skill=skill_md), mem.dir)
        passed = bool(run_crit and (run_crit.passed or run_crit.score >= config.PASS_THRESHOLD))
        status = "passed" if passed else "capped (best effort)"
        notes = (run_crit.reasoning if run_crit else "")

    except llm.BudgetExceeded as e:
        status = f"halted by guardrail: {e}"
        mem.event(status)
        if specs:
            write_spec(assemble(topic, specs, skill_name=skill_name, skill=skill_md), mem.dir)
    except KeyboardInterrupt:
        status = "interrupted"
        if specs:
            write_spec(assemble(topic, specs, skill_name=skill_name, skill=skill_md), mem.dir)

    mem.persist(status, llm.budget.summary(), notes)
    mem.event(f"done — {status} — {llm.budget.summary()}")

    # Mission close: record what was learned into the live knowledgebase so the next
    # build starts warm. Runs on every exit path (incl. budget halt) and never breaks a
    # build — partial specs/crits are captured as-is.
    try:
        harvest = logs.current.harvest() if logs.current is not None else None
        row = knowledge.capture(topic, harvest, specs, crits, status)
        mem.event(f"knowledgebase updated — tokens/build {row['tokens_per_build']:,}, "
                  f"tokens/accepted-component {row['tokens_per_accepted_component']}")
    except Exception as e:  # KB is a learning aid, not a critical path
        mem.event(f"knowledgebase capture skipped: {e}")

    reports = {}
    if logs.current is not None:
        reports = logs.current.close(status, llm.budget.summary(), notes)
        logs.current = None
    return {
        "status": status,
        "dir": str(mem.dir),
        "budget": llm.budget.summary(),
        "reports": reports,
    }
