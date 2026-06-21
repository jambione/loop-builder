"""Runtime for the assembled main loop — used here as a bounded smoke-test driver.

This executes the product the builder produced: the six components, each driven by
its built system prompt, wired in the requested shape:

    Supervisor/Router -> Planner -> Worker (ReAct) -> Critic/Reflector
    with Memory persistent and Guardrails on every call.

It is capped (SMOKE_MAX_TURNS + the global budget) and drives a REAL tool layer
(tools.Toolset): read-only shell/git, sandboxed file I/O, run-tests. Pass a Toolset
pointed at a target repo to run a topic for real.
"""
from __future__ import annotations

import re
from typing import Any

import config
import llm
import logs
import schemas
from schemas import LoopSpec, Plan, Verdict, parse_json
from tools import TOOL_DOCS, Toolset


def _sys(spec: LoopSpec, component: str) -> str:
    """Component system prompt with the Skill (project knowledge) prepended.

    This is how a Skill is read on every run — the loop stops re-deriving the topic's
    context from zero. Injected into the reasoning/acting components.
    """
    comp = spec.components.get(component)
    base = comp.system_prompt if comp else ""
    if spec.skill and component in ("planner", "worker", "critic", "verifier"):
        return (
            "Project knowledge (SKILL.md) — read and follow it:\n"
            f"\"\"\"\n{spec.skill}\n\"\"\"\n\n{base}"
        )
    return base


class Guardrails:
    """Every call passes through here: tool-allowlist + hard stops."""

    def __init__(self, allowlist: set[str]) -> None:
        self.allowlist = allowlist

    def check_tool(self, tool: str) -> tuple[bool, str]:
        if tool not in self.allowlist:
            return False, f"BLOCKED: '{tool}' not in allowlist {sorted(self.allowlist)}"
        return True, "ok"


@logs.context(phase="loop", component="supervisor")
def _route(spec: LoopSpec, state: dict) -> str:
    comp = spec.components["supervisor"]
    steps_total = len(state["plan"])
    steps_done = len(state["done"])
    remaining = steps_total - steps_done
    raw = llm.system_user(
        comp.system_prompt,
        f"Topic: {spec.topic}\n"
        f"Current state: plan_exists={bool(state['plan'])}, "
        f"steps_total={steps_total}, steps_done={steps_done}, "
        f"steps_remaining={remaining}, critic_checked={state['critic_checked']}, "
        f"finished={state['finished']}.\n\n"
        "Routing policy:\n"
        "- no plan yet -> planner\n"
        "- plan exists and steps remain -> worker\n"
        "- all steps done but critic has not checked -> critic\n"
        "- critic checked and success criterion met -> finish\n\n"
        "Reply with exactly one word from: planner, worker, critic, finish.",
        temperature=0.1,
        max_tokens=600,
    )
    word = raw.lower().strip().split()[0].strip(".,") if raw.strip() else "worker"
    return word if word in {"planner", "worker", "critic", "finish"} else "worker"


@logs.context(phase="loop", component="planner")
def _plan(spec: LoopSpec, state: dict) -> Plan:
    comp = spec.components["planner"]
    raw = llm.system_user(
        _sys(spec, "planner"),
        f"Topic: {spec.topic}\nProduce a short plan as JSON: "
        '{"steps": [..], "success_criteria": "..", "deliverable": "<one output filename>"}.\n'
        'Each step should be ONE section to write into the single deliverable file '
        '(e.g. a .md report). "deliverable" is that file\'s name. JSON only.',
        temperature=comp.temperature,
    )
    try:
        plan = parse_json(raw, Plan)
    except Exception:
        plan = Plan(steps=["draft the result", "fill in details", "review"],
                    success_criteria="result addresses the topic")
    if not plan.deliverable:
        plan.deliverable = "report.md"
    return plan


@logs.context(phase="loop", component="worker")
def _work(spec: LoopSpec, state: dict, tools: dict, guard: Guardrails) -> str:
    comp = spec.components["worker"]
    next_step = state["plan"][len(state["done"])] if (
        state["plan"] and len(state["done"]) < len(state["plan"])
    ) else "wrap up and finish"
    tool_help = "\n".join(
        f"- {name}: {TOOL_DOCS.get(name, '')}" for name in sorted(guard.allowlist)
    )
    recent = "\n".join(state["notes"][-3:]) or "(none yet)"
    nudge = ("CITE-OR-BLOCK: before writing ANY price/number, call web_search for it "
             "first, then write the figure followed by the EXACT result URL you saw "
             "(e.g. '$320/night [https://real-result-url]'). Never invent, guess, or "
             "reuse an unrelated URL — the verifier rejects prices whose URL the loop "
             "never actually retrieved.\n"
             if "web_search" in guard.allowlist else "")
    deliverable = state.get("deliverable") or "report.md"
    started = state.get("deliverable_started")
    file_rule = (
        f"append_file to add the CURRENT step's full section to {deliverable}"
        if started else
        f"write_file ONCE to create {deliverable} with a title and the first section"
    )
    raw = llm.system_user(
        _sys(spec, "worker"),
        f"Topic: {spec.topic}\n"
        f"THE DELIVERABLE IS ONE FILE: {deliverable}. Building that file IS the job.\n"
        f"Current step (one section): {next_step}\n\n"
        f"Tools you may call (allowlist):\n{tool_help}\n\n"
        f"Rules:\n"
        f"- This turn: {file_rule}.\n"
        f"- Write the ACTUAL content (headings, specifics, tables) — never category "
        f"lists, placeholders, or notes-to-self.\n"
        f"- Be SPECIFIC: name real places/options and give concrete numbers. For any "
        f"cost, give a price in USD (convert from local currency) — e.g. "
        f"'Hotel Danieli, Venice — ~$320/night [source]', not 'mid-range hotel'.\n"
        f"- When money is involved, include a breakdown (flights, hotels, food, "
        f"entertainment) and a total, all in USD.\n"
        f"- NEVER leave placeholder values ($XXX, $XX, TBD). Fill every budget cell "
        f"with a real number computed from the specific prices you already cited.\n"
        f"- Do NOT create any other file. Only {deliverable}.\n"
        f"- {nudge}"
        f"\nRecent observations:\n{recent}\n\n"
        'Take ONE action. Respond with JSON only: '
        '{"thought": "..", "tool": "<one tool name>", "args": <string or object>}.',
        temperature=comp.temperature,
    )
    action = _parse_action(raw, set(guard.allowlist))

    ok, msg = guard.check_tool(action.tool)
    if not ok:
        state["notes"].append(f"[{action.tool}] {msg}")
        return msg  # guardrail blocked it; observation is the block message

    obs = tools[action.tool](action.args)
    state["notes"].append(f"[{action.tool}] {str(obs)[:200]}")
    # Only count the step done if the tool actually succeeded — don't burn the plan
    # on errored/blocked calls; let the worker retry the same step.
    if not str(obs).startswith(("ERROR", "BLOCKED")):
        state["done"].append(next_step)
        if action.tool in ("write_file", "append_file"):
            state["deliverable_started"] = True
    return obs


@logs.context(phase="loop", component="critic")
def _criticize(spec: LoopSpec, state: dict) -> str:
    comp = spec.components["critic"]
    return llm.system_user(
        _sys(spec, "critic"),
        f"Topic: {spec.topic}\nPlan: {state['plan']}\nSteps done: {state['done']}\n"
        f"Notes: {state['notes']}\nIn one or two sentences: is this on track, and what "
        "is the single most important fix? Do not say 'done' without evidence.",
        temperature=0.2,
        max_tokens=500,
    )


def _gather_evidence(toolset: Toolset) -> str:
    """Assemble the concrete artifact evidence the verifier judges against."""
    written = []
    for c in toolset.calls:
        if c["tool"] in ("write_file", "append_file") and c["ok"]:
            p = toolset._arg(c["args"], "path")
            if p and p not in written:
                written.append(p)
    parts = [f"Files written to sandbox: {written or 'NONE'}"]
    for rel in written[:3]:
        fp = toolset.write_dir / rel
        try:
            body = fp.read_text(errors="replace")
        except Exception:
            continue
        parts.append(f"\n--- {rel} ({len(body)} chars) ---\n{body[:1500]}")
    return "\n".join(parts)


def _cite_or_block(state: dict, toolset: Toolset) -> tuple[str, str]:
    """Cite-or-block: when web tools were available, every price/figure must be backed
    by a real source URL the loop actually saw. Returns (verifier_rule, evidence) and
    flags citations the worker invented (URLs never returned by web_search/fetch_url)."""
    if not getattr(toolset, "allow_web", False):
        return "", ""
    # Read the deliverable and find the URLs it cites.
    body = ""
    deliv = state.get("deliverable")
    if deliv:
        try:
            body = (toolset.write_dir / deliv).read_text(errors="replace")
        except Exception:
            body = ""
    cited = set(re.findall(r"https?://[^\s)\]>\"']+", body))
    real = toolset.seen_urls
    fabricated = sorted(u for u in cited if u not in real)
    has_prices = bool(re.search(r"[$€£]\s?\d", body))
    rule = (
        "CITE-OR-BLOCK: web search was available, so every price/cost/number MUST be "
        "followed by a real source URL that the loop actually retrieved. BLOCK if any "
        "price lacks a citation, or cites a URL in the FABRICATED list below (a URL the "
        "loop never actually fetched). "
    )
    ev = (
        f"\nCITATION CHECK:\n"
        f"- prices present in report: {has_prices}\n"
        f"- URLs the loop actually retrieved (REAL): {sorted(real)[:12] or 'NONE'}\n"
        f"- URLs cited in the report: {sorted(cited)[:12] or 'NONE'}\n"
        f"- FABRICATED citations (cited but never retrieved): {fabricated[:12] or 'NONE'}\n"
    )
    return rule, ev


@logs.context(phase="loop", component="verifier")
def _verify(spec: LoopSpec, state: dict, toolset: Toolset) -> "Verdict":
    """Adversarial sub-agent: hard pass/block on whether the criterion is truly met.

    Runs at low temperature + high reasoning_effort, sees only the artifact/evidence
    (never the worker's reasoning), and must justify a pass with checked evidence.
    """
    evidence = _gather_evidence(toolset)
    cite_rule, cite_evidence = _cite_or_block(state, toolset)
    system = (
        _sys(spec, "verifier")
        + "\n\nYou are an adversarial verifier. Assume the work is INCOMPLETE until the "
        "evidence proves otherwise. Judge the artifact, not effort or intentions. "
        + cite_rule +
        "Respond with JSON only: "
        '{"passed": bool, "score": 0-10, "blocking_issues": [".."], '
        '"evidence_checked": [".."], "reasoning": ".."}. '
        "Set passed=true ONLY if the success criterion is demonstrably met by the evidence."
    )
    user = (
        f"Topic: {spec.topic}\n"
        f"Deliverable file (must exist and be complete): {state.get('deliverable') or '(unnamed)'}\n"
        f"Success criterion (the contract): {state.get('success_criteria') or '(none stated)'}\n"
        f"Plan steps: {state['plan']}\n"
        f"Steps the worker marked done: {state['done']}\n\n"
        f"EVIDENCE:\n{evidence}\n{cite_evidence}\n"
        "Is the deliverable present AND does its content satisfy every part of the "
        "success criterion? JSON only."
    )
    raw = llm.system_user(
        system, user, temperature=0.0, reasoning_effort=config.VERIFIER_REASONING,
    )
    try:
        return parse_json(raw, Verdict)
    except Exception:
        return Verdict(passed=False, score=0.0,
                       blocking_issues=["verifier output unparseable; treating as not done"],
                       reasoning="parse failure")


# Worker action schema kept here (runtime-local) to avoid cluttering schemas.py.
from pydantic import BaseModel  # noqa: E402


class _WorkerAction(BaseModel):
    thought: str = ""
    tool: str = "run_shell"
    args: Any = ""


def _parse_action(raw: str, allowlist: set[str]) -> _WorkerAction:
    """Parse a worker action from either plain {thought,tool,args} JSON or gpt-oss
    'harmony' tool-call markup, e.g.:

        <|channel|>commentary to=write_file <|constrain|>json<|message|>{"path":..}

    The harmony form names the tool with `to=<name>` and puts the *args* (not an
    envelope) in the message body — earlier this was misread as an empty run_shell.
    """
    import json
    # 1. Harmony tool-call: `to=<tool>` ... `<|message|>{args}`
    m = re.search(r"to=([A-Za-z_][\w.]*)", raw)
    if m:
        tool = m.group(1).split(".")[-1]
        body = raw.split("<|message|>", 1)[1] if "<|message|>" in raw else raw
        body = body.split("<|", 1)[0].strip()        # drop any trailing harmony tokens
        try:
            args: Any = json.loads(schemas._extract_json_blob(body))
        except Exception:
            args = body
        if tool in allowlist:
            return _WorkerAction(thought="", tool=tool, args=args)
    # 2. JSON object: an explicit {tool, args} envelope, or bare args we can infer.
    try:
        blob = json.loads(schemas._extract_json_blob(raw))
    except Exception:
        blob = None
    if isinstance(blob, dict):
        if blob.get("tool"):
            return _WorkerAction(thought=str(blob.get("thought", "")),
                                 tool=str(blob["tool"]),
                                 args=blob.get("args", blob))
        if "content" in blob and "path" in blob:
            return _WorkerAction(tool="write_file", args=blob)
        if "query" in blob and "web_search" in allowlist:
            return _WorkerAction(tool="web_search", args=blob)
    return _WorkerAction(thought="(unparsed)", tool="list_dir", args=".")


def smoke_test(spec: LoopSpec, toolset: Toolset | None = None) -> dict:
    """Run the assembled loop for a few turns against a real Toolset."""
    state = {
        "plan": [], "done": [], "notes": [], "finished": False, "verified": False,
        "summary": "", "critic_checked": False, "success_criteria": "",
        "deliverable": "", "deliverable_started": False, "transcript": [],
    }
    toolset = toolset or Toolset()
    tools = toolset.registry()
    # Worker's allowlist ∩ available tools. If the spec names no usable *action* tool
    # (e.g. a stale spec that only overlaps on "finish"), fall back to the full set.
    declared = set(spec.components["worker"].tool_allowlist)
    usable = declared & set(tools)
    allow = set(tools) if not (usable - {"finish"}) else (usable | {"finish"})
    # Tools the user explicitly unlocked via flags are always authorized.
    allow |= toolset.capability_tools() & set(tools)
    guard = Guardrails(allow)
    state["blocks"] = 0   # times the verifier rejected a "finish"

    for turn in range(1, config.SMOKE_MAX_TURNS + 1):
        try:
            llm.budget.check()
        except llm.BudgetExceeded:
            state["transcript"].append(f"turn {turn}: budget halt")
            break

        route = _route(spec, state)
        steps_remaining = len(state["plan"]) - len(state["done"])
        # Drive progress deterministically so the loop actually reaches the verifier:
        #   no plan -> plan; steps left -> work; steps done -> critic then finish.
        if not state["plan"]:
            route = "planner"
        elif steps_remaining > 0:
            if route in ("finish", "critic"):
                route = "worker"   # don't quit/critique while real work remains
            elif route == "planner":
                route = "worker"   # don't clobber an existing plan
        else:  # all steps done
            route = "critic" if not state["critic_checked"] else "finish"

        # A finish attempt (router says finish, or the worker just called finish) must
        # clear the adversarial verifier before the loop is allowed to stop.
        wants_finish = route == "finish" or toolset.finished
        if wants_finish:
            state["transcript"].append(f"turn {turn}: supervisor -> finish (verifying)")
            if _finish_gate(spec, state, toolset):
                break
            # blocked: keep going so the worker can address the blocking issues
            logs.metric("smoke_turn", turn=turn, route="verifier",
                        detail=f"BLOCKED ({state['blocks']})")
            continue

        state["transcript"].append(f"turn {turn}: supervisor -> {route}")
        if route == "planner":
            plan = _plan(spec, state)
            state["plan"] = plan.steps
            state["success_criteria"] = plan.success_criteria
            state["deliverable"] = plan.deliverable
            detail = (f"{len(plan.steps)} steps -> {plan.deliverable}; "
                      f"goal: {plan.success_criteria[:60]}")
            state["transcript"].append(f"  planner: {detail}")
        elif route == "critic":
            verdict = _criticize(spec, state)
            state["critic_checked"] = True
            detail = verdict[:120]
            state["transcript"].append(f"  critic: {detail}")
        else:  # worker
            obs = _work(spec, state, tools, guard)
            detail = str(obs)[:120]
            state["transcript"].append(f"  worker: {detail}")
        logs.metric("smoke_turn", turn=turn, route=route, detail=detail)

    return state


def _finish_gate(spec: LoopSpec, state: dict, toolset: Toolset) -> bool:
    """Run the adversarial verifier on a finish attempt. Returns True if the loop may
    actually stop (verified done, or blocked too many times), False to keep working."""
    verdict = _verify(spec, state, toolset)
    logs.metric("verify", passed=verdict.passed, score=verdict.score,
                blocks=state["blocks"])
    if verdict.passed:
        state["finished"] = True
        state["verified"] = True
        state["summary"] = toolset.summary or verdict.reasoning
        state["transcript"].append(
            f"  verifier: PASS ({verdict.score}/10) — {verdict.reasoning[:100]}")
        return True

    # Blocked: feed the issues back so the worker can fix them, and let it continue.
    state["blocks"] += 1
    toolset.finished = False
    issues = "; ".join(verdict.blocking_issues) or verdict.reasoning
    state["notes"].append(f"[verifier BLOCKED] {issues}")
    state["transcript"].append(f"  verifier: BLOCK #{state['blocks']} — {issues[:100]}")
    if state["blocks"] >= config.VERIFIER_MAX_BLOCKS:
        state["finished"] = False
        state["verified"] = False
        state["transcript"].append(
            f"  verifier: halting — blocked {state['blocks']}x without meeting the contract")
        return True
    # Reopen work: add a remediation step so the worker runs again to fix the issues.
    state["plan"].append(f"fix what the verifier blocked: {issues[:160]}")
    return False
