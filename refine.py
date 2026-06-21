"""Inner loop: build one component as well as it can be.

generate -> critique (separate call) -> refine, repeated until the critic passes it,
the iteration cap is hit, or the budget runs low. The generator and the critic are
deliberately different calls with different instructions: the maker never grades its
own homework. Returns the best-scoring ComponentSpec seen across iterations.
"""
from __future__ import annotations

import config
import llm
import logs
from components import ComponentRole
from schemas import ComponentSpec, Critique, parse_json


def _generate(role: ComponentRole, topic: str, feedback: str = "") -> str:
    rubric = "\n".join(f"- {c}" for c in role.rubric)
    fb = f"\n\nA previous attempt fell short. Apply these fixes:\n{feedback}" if feedback else ""
    system = (
        "You are a prompt engineer. Your output is a SYSTEM PROMPT (operating "
        "instructions) for one component of an agentic loop — NOT the result of that "
        "component's work. Do NOT perform the task. Do NOT output a plan, JSON, code, or "
        "an example answer. Write instructions addressed to the component in the second "
        "person ('You are the ... . Each time you run, you ...'), telling it how to "
        "behave every time it runs. Output the instruction text only — no preamble, no "
        "markdown headers, no fences."
    )
    user = (
        f"Loop topic: {topic}\n\n"
        f"Write the system prompt for this component:\n"
        f"  Component: {role.title} ({role.name})\n"
        f"  Its job: {role.goal}\n"
        f"  It runs: {role.cadence}\n"
        f"  Tools it may use: {role.default_tools or 'none'}\n\n"
        f"The instructions you write must make the component satisfy every rubric item:\n"
        f"{rubric}{fb}\n\n"
        "Remember: write INSTRUCTIONS for the component, not an answer to the task. "
        "Begin with 'You are'."
    )
    return llm.system_user(system, user, temperature=0.5)


def _critique(role: ComponentRole, topic: str, prompt: str) -> Critique:
    rubric = "\n".join(f"- {c}" for c in role.rubric)
    system = (
        "You are a strict, independent reviewer grading a component's SYSTEM PROMPT "
        "(its operating instructions) against a rubric. You did not write it. "
        "If the text performs the task instead of instructing the component how to "
        "behave (e.g. it IS a plan/answer/JSON rather than instructions), score it <= 3. "
        "Be specific and hard to please. "
        "Respond with JSON only matching: "
        '{"score": number 0-10, "passed": bool, "strengths": [..], '
        '"weaknesses": [..], "actionable_fixes": [..]}. '
        f"Set passed=true only if score >= {config.PASS_THRESHOLD}."
    )
    user = (
        f"Loop topic: {topic}\n"
        f"Component: {role.title} — {role.goal}\n\n"
        f"Rubric:\n{rubric}\n\n"
        f"Prompt under review:\n\"\"\"\n{prompt}\n\"\"\"\n\n"
        "Grade it. JSON only."
    )
    raw = llm.system_user(system, user, temperature=0.2)
    return parse_json(raw, Critique)


def refine_component(role: ComponentRole, topic: str, memory, seed_feedback: str = "") -> tuple[ComponentSpec, Critique, int]:
    """Run the inner refinement loop for one component."""
    best_spec: ComponentSpec | None = None
    best_crit: Critique | None = None
    feedback = seed_feedback

    iters = 0
    for i in range(1, config.INNER_MAX_ITERS + 1):
        iters = i
        with logs.context(phase="refine", component=role.name, iteration=i):
            with logs.context(step="generate"):
                prompt = _generate(role, topic, feedback)
            with logs.context(step="critique"):
                crit = _critique(role, topic, prompt)
        spec = ComponentSpec(
            name=role.name,
            role=role.goal,
            system_prompt=prompt,
            cadence=role.cadence,
            tool_allowlist=list(role.default_tools),
            version=i,
        )
        memory.event(f"{role.name}: pass {i} scored {crit.score}/10")
        logs.metric("component_pass", component=role.name, iteration=i, score=crit.score)

        if best_crit is None or crit.score > best_crit.score:
            best_spec, best_crit = spec, crit

        if crit.passed or crit.score >= config.PASS_THRESHOLD:
            break
        if llm.budget.nearly_exhausted():
            memory.event(f"{role.name}: stopping early, budget nearly exhausted")
            break
        # Feed the critic's fixes forward into the next generation.
        feedback = "\n".join(f"- {f}" for f in crit.actionable_fixes) or "\n".join(
            f"- {w}" for w in crit.weaknesses
        )

    assert best_spec is not None and best_crit is not None
    memory.record_component(role.name, best_crit.score, iters, best_crit.passed)
    logs.metric("component_done", component=role.name, score=best_crit.score,
                iterations=iters, passed=best_crit.passed)
    return best_spec, best_crit, iters
