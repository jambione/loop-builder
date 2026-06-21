"""Build the loop's Skill — project knowledge written once, read on every run.

"The reusable unit inside the loop is a skill, not a prompt." A Skill is a SKILL.md the
loop reads each cycle so it stops re-deriving the topic's context from zero. It is built
with the same maker/checker discipline as the components: generate -> separate critic ->
refine, capped by INNER_MAX_ITERS and the budget. The result is injected into the
planner / worker / critic at runtime so intent compounds instead of evaporating.
"""
from __future__ import annotations

import re

import config
import llm
import logs
from schemas import Critique, parse_json

SKILL_RUBRIC = [
    "Has a name and a flat, literal description of when it applies.",
    "Captures concrete conventions / steps the loop needs for THIS topic.",
    "Includes a 'Never do' section (the blast-radius / safety constraints).",
    "Is reusable knowledge, not a one-off answer to the task.",
    "Short and skimmable — no padding the agent must wade through.",
]


def _slug(topic: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-") or "loop")[:40]


def _generate(topic: str, feedback: str = "") -> str:
    rubric = "\n".join(f"- {c}" for c in SKILL_RUBRIC)
    fb = f"\n\nA previous attempt fell short. Apply these fixes:\n{feedback}" if feedback else ""
    system = (
        "You write SKILL.md files — reusable project knowledge an agentic loop reads at "
        "the start of every run. You are NOT performing the task; you are writing the "
        "durable know-how the loop needs to do the task well every time. Output Markdown "
        "only, starting with a YAML front-matter block (name, description), then short "
        "sections of conventions, useful steps, and a 'Never do' list."
    )
    user = (
        f"Loop topic: {topic}\n\n"
        f"Write a SKILL.md that satisfies every rubric item:\n{rubric}{fb}\n\n"
        "Format:\n"
        "---\nname: <kebab-name>\ndescription: <one literal sentence>\n---\n"
        "# <title>\n\n## Conventions\n- ...\n\n## Useful steps\n- ...\n\n## Never do\n- ...\n"
    )
    return llm.system_user(system, user, temperature=0.5)


def _critique(topic: str, skill_md: str) -> Critique:
    rubric = "\n".join(f"- {c}" for c in SKILL_RUBRIC)
    system = (
        "You are a strict, independent reviewer grading a SKILL.md against a rubric. You "
        "did not write it. If it performs the task instead of capturing reusable "
        "knowledge, score it <= 3. Respond with JSON only: "
        '{"score": 0-10, "passed": bool, "strengths": [..], "weaknesses": [..], '
        '"actionable_fixes": [..]}. '
        f"passed=true only if score >= {config.PASS_THRESHOLD}."
    )
    user = (
        f"Loop topic: {topic}\n\nRubric:\n{rubric}\n\n"
        f"SKILL.md under review:\n\"\"\"\n{skill_md}\n\"\"\"\n\nGrade it. JSON only."
    )
    return parse_json(llm.system_user(system, user, temperature=0.2), Critique)


def build_skill(topic: str, memory) -> tuple[str, str, Critique, int]:
    """Inner refinement loop for the Skill. Returns (name, skill_md, critique, iters)."""
    best_md, best_crit = "", None
    feedback = ""
    iters = 0
    for i in range(1, config.INNER_MAX_ITERS + 1):
        iters = i
        with logs.context(phase="refine", component="skill", iteration=i):
            with logs.context(step="generate"):
                skill_md = _generate(topic, feedback)
            with logs.context(step="critique"):
                crit = _critique(topic, skill_md)
        memory.event(f"skill: pass {i} scored {crit.score}/10")
        logs.metric("component_pass", component="skill", iteration=i, score=crit.score)
        if best_crit is None or crit.score > best_crit.score:
            best_md, best_crit = skill_md, crit
        if crit.passed or crit.score >= config.PASS_THRESHOLD:
            break
        if llm.budget.nearly_exhausted():
            memory.event("skill: stopping early, budget nearly exhausted")
            break
        feedback = "\n".join(f"- {f}" for f in crit.actionable_fixes) or "\n".join(
            f"- {w}" for w in crit.weaknesses
        )

    assert best_crit is not None
    # Pull the declared name from front-matter, else derive from the topic.
    m = re.search(r"name:\s*([A-Za-z0-9_-]+)", best_md)
    name = m.group(1) if m else _slug(topic)
    memory.record_component("skill", best_crit.score, iters, best_crit.passed)
    logs.metric("component_done", component="skill", score=best_crit.score,
                iterations=iters, passed=best_crit.passed)
    return name, best_md, best_crit, iters
