"""Assemble refined components into a LoopSpec and write the artifacts to disk."""
from __future__ import annotations

import json
from pathlib import Path

from components import ORDER
from schemas import ComponentSpec, LoopSpec


def assemble(
    topic: str,
    specs: dict[str, ComponentSpec],
    version: int = 1,
    skill_name: str = "",
    skill: str = "",
) -> LoopSpec:
    notes = (
        "Main loop fires components in order: "
        + " -> ".join(ORDER)
        + ". Supervisor routes each turn; Guardrails gate every call; Memory persists "
        "STATE.md between turns. The Skill is injected into planner/worker/critic each run."
    )
    return LoopSpec(
        topic=topic, components=specs, skill_name=skill_name, skill=skill,
        assembly_notes=notes, version=version,
    )


def write_spec(spec: LoopSpec, out_dir: Path) -> None:
    """Write spec.json plus one readable prompt file per component."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "spec.json").write_text(spec.model_dump_json(indent=2))
    if spec.skill:
        (out_dir / "SKILL.md").write_text(spec.skill)

    prompts_dir = out_dir / "prompts"
    prompts_dir.mkdir(exist_ok=True)
    for name, comp in spec.components.items():
        header = (
            f"# {name} — {comp.role}\n"
            f"# cadence: {comp.cadence} · temp: {comp.temperature} · "
            f"tools: {comp.tool_allowlist}\n\n"
        )
        (prompts_dir / f"{name}.md").write_text(header + comp.system_prompt + "\n")
