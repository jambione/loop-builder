"""Pydantic models for the loop-builder + robust JSON extraction.

A 20B local model emits loose JSON (code fences, stray prose, trailing commas). The
parser strips the obvious noise and, failing that, asks the model once to reformat
its own output into valid JSON. This is the "output parser" guardrail in practice.
"""
from __future__ import annotations

import json
import re
from typing import Type, TypeVar

from pydantic import BaseModel, Field

import llm


# --- Models -------------------------------------------------------------------
class ComponentSpec(BaseModel):
    name: str                      # e.g. "supervisor"
    role: str                      # human-readable role description
    system_prompt: str             # the optimized prompt that drives this component
    temperature: float = 0.4
    cadence: str = "every turn"    # when this component fires in the main loop
    tool_allowlist: list[str] = Field(default_factory=list)
    version: int = 1


class Critique(BaseModel):
    score: float                   # 0-10
    passed: bool
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    actionable_fixes: list[str] = Field(default_factory=list)


class RunCritique(BaseModel):
    """Critique of a whole smoke-test run; names the component to improve next."""
    score: float
    passed: bool
    weakest_component: str
    reasoning: str = ""
    actionable_fixes: list[str] = Field(default_factory=list)


class Plan(BaseModel):
    steps: list[str] = Field(default_factory=list)
    success_criteria: str = ""
    deliverable: str = ""          # the single output file the loop must produce


class Verdict(BaseModel):
    """The adversarial verifier's hard pass/block ruling on whether work is DONE."""
    passed: bool
    score: float = 0.0                  # 0-10 confidence the criterion is truly met
    blocking_issues: list[str] = Field(default_factory=list)
    evidence_checked: list[str] = Field(default_factory=list)
    reasoning: str = ""


class LoopSpec(BaseModel):
    topic: str
    components: dict[str, ComponentSpec] = Field(default_factory=dict)
    skill_name: str = ""        # the project-knowledge Skill's name
    skill: str = ""             # SKILL.md body, injected into runtime components
    assembly_notes: str = ""
    version: int = 1


T = TypeVar("T", bound=BaseModel)


# --- Parsing ------------------------------------------------------------------
def _extract_json_blob(text: str) -> str:
    """Pull the most likely JSON object/array out of a noisy model response."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    # Grab from the first opening brace/bracket to its matching last one.
    start = min(
        [i for i in (text.find("{"), text.find("[")) if i != -1] or [-1]
    )
    if start == -1:
        return text.strip()
    end = max(text.rfind("}"), text.rfind("]"))
    if end > start:
        return text[start : end + 1].strip()
    return text.strip()


def parse_json(text: str, model: Type[T], reformat: bool = True) -> T:
    """Parse `text` into `model`, retrying once via the LLM if it isn't valid."""
    blob = _extract_json_blob(text)
    try:
        return model.model_validate_json(blob)
    except Exception:
        pass
    try:
        return model.model_validate(json.loads(blob))
    except Exception as first_err:
        if not reformat:
            raise
    # One reformat attempt: hand the schema + bad output back to the model.
    schema = json.dumps(model.model_json_schema())
    fixed = llm.system_user(
        "You convert text into a single valid JSON object. Output JSON only, no prose, "
        "no code fences.",
        f"Target JSON schema:\n{schema}\n\nReformat the following into valid JSON that "
        f"matches the schema:\n{text}",
        temperature=0.0,
    )
    blob = _extract_json_blob(fixed)
    return model.model_validate(json.loads(blob))
