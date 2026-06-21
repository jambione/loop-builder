"""The six roles that make up the main loop, with the rubric each is graded against.

These rubrics ARE the spec for "the best it can be" — the critic scores a generated
system prompt against the role's `rubric`, and the refiner uses the gaps to improve.
Order matters: it's the order the components fire in the assembled main loop.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ComponentRole:
    name: str
    title: str
    goal: str
    cadence: str
    default_tools: list[str]
    rubric: list[str]


ROLES: list[ComponentRole] = [
    ComponentRole(
        name="supervisor",
        title="Supervisor / Router",
        goal="Decide which component runs next each turn, based on current state.",
        cadence="every turn",
        default_tools=[],
        rubric=[
            "Routes to exactly one of: planner, worker, critic, finish.",
            "Decision is grounded in the state file, not guesswork.",
            "Avoids infinite ping-pong; makes forward progress every turn.",
            "Knows when the goal is met and routes to finish.",
        ],
    ),
    ComponentRole(
        name="planner",
        title="Planner",
        goal="Turn the topic into a short, ordered, verifiable multi-step plan.",
        cadence="turn 1, then every N turns",
        default_tools=[],
        rubric=[
            "Produces concrete, ordered steps tied to the topic.",
            "States a machine-checkable success criterion.",
            "Keeps the plan short (no busywork).",
            "Output is valid structured data (steps + success_criteria).",
        ],
    ),
    ComponentRole(
        name="worker",
        title="Worker Loop (ReAct)",
        goal="Execute one plan step: think, pick a tool, observe the result.",
        cadence="every step",
        default_tools=["run_shell", "read_file", "write_file", "append_file",
                       "edit_file", "list_dir", "run_tests", "finish"],
        rubric=[
            "Follows think -> act (tool) -> observe; one tool per step.",
            "Only uses tools from its allowlist.",
            "Makes concrete progress on the current step.",
            "Calls finish only when the success criterion is actually met.",
        ],
    ),
    ComponentRole(
        name="critic",
        title="Critic / Reflector",
        goal="Evaluate progress against the plan and spec; catch errors and drift.",
        cadence="every 3-5 steps or on failure",
        default_tools=[],
        rubric=[
            "Judges against an objective signal, not vibes.",
            "Flags goal drift and repeated/no-progress behavior.",
            "Gives specific, actionable fixes the worker can apply.",
            "Refuses to declare done without evidence.",
        ],
    ),
    ComponentRole(
        name="verifier",
        title="Adversarial Verifier (sub-agent)",
        goal="Render a hard pass/block verdict on whether the success criterion is "
             "actually met, judging the artifact and evidence — not the worker's word.",
        cadence="when the worker tries to finish",
        default_tools=["read_file", "list_dir", "run_shell"],
        rubric=[
            "Assumes the work is incomplete until evidence proves otherwise.",
            "Checks the produced artifact/evidence against the exact success criterion.",
            "Blocks with specific, fixable issues; never passes on vibes.",
            "Independent of the maker — judges output, not intentions or effort.",
        ],
    ),
    ComponentRole(
        name="memory",
        title="Memory",
        goal="Persist what is done/in-progress/next across turns in the state file.",
        cadence="persistent (read first, write last)",
        default_tools=["read_state", "write_state"],
        rubric=[
            "Reads STATE.md at the start and writes it at the end of each turn.",
            "Keeps the record short and structured (done/in-progress/next/never).",
            "Captures lessons so the next turn doesn't repeat mistakes.",
            "Never loses the 'never touch' constraints.",
        ],
    ),
    ComponentRole(
        name="guardrails",
        title="Guardrails",
        goal="Enforce safety, tool permissions, and cost/iteration limits every call.",
        cadence="every call",
        default_tools=[],
        rubric=[
            "Enforces the tool allowlist; blocks anything outside it.",
            "Enforces hard stops: max turns, budget ceiling.",
            "Defines the blast radius (what the loop may never touch).",
            "Fails safe: on doubt, halt and escalate to a human.",
        ],
    ),
]

ROLE_BY_NAME = {r.name: r for r in ROLES}
ORDER = [r.name for r in ROLES]
