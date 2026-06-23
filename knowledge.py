"""A live learning knowledgebase for the loop-builder.

Modeled on the "institutional memory" of github.com/jambione/team-building: each build
is a mission that, at close, writes a readable journal and distills reusable lessons; at
the start of the next build the relevant lessons (and the best prior prompt for each
component) are surfaced again so the builder doesn't start cold. "The agent forgets, the
file does not" — applied one level up, to the builder itself.

Three tiers under `knowledge_base/`:
  - sessions/<ts>-<slug>.md   one readable journal per build (the mission-close record)
  - lessons/<role>.jsonl/.md  rolling, distilled lessons per component role (+ winning prompt)
  - builds.jsonl              machine metrics ledger — tokens_per_build / per_accepted_component

Design constraints that make this a *token-efficiency* tool rather than a token sink:
  - retrieval is MECHANICAL (keyword + role match) — zero added LLM calls;
  - what gets injected back into a prompt is RELEVANCE-RANKED and CHAR-BUDGETED, so the KB
    can only earn its keep by cutting refinement iterations, not by bloating prompts.

The API (`capture` / `retrieve` / `summary`) is deliberately generic and LLM-free so a
running loop can reuse the same store later, not just the builder.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

KB_DIR = Path(__file__).resolve().parent / "knowledge_base"
SESSIONS_DIR = KB_DIR / "sessions"
LESSONS_DIR = KB_DIR / "lessons"
LEDGER = KB_DIR / "builds.jsonl"

# How much KB text may be injected per component. Bounds the prompt-token cost so the
# knowledgebase has to pay for itself in fewer iterations, not just add overhead.
LESSON_CHAR_BUDGET = 1200      # combined length of surfaced lessons
SEED_CHAR_BUDGET = 1600        # length of the surfaced prior prompt
MAX_LESSONS = 5

_STOP = {
    "a", "an", "the", "and", "or", "for", "to", "of", "in", "on", "with", "build",
    "builds", "agent", "loop", "that", "this", "your", "make", "create", "into", "from",
    "it", "is", "be", "as", "at", "by", "you",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _ts_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return (s or "loop")[:60]


def _keywords(topic: str) -> set[str]:
    toks = re.findall(r"[a-z0-9]+", (topic or "").lower())
    return {t for t in toks if len(t) > 2 and t not in _STOP}


def _ensure_dirs() -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    LESSONS_DIR.mkdir(parents=True, exist_ok=True)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


# --- capture (mission close) --------------------------------------------------
def _lesson_from(crit, passed: bool) -> str:
    """Distill one reusable lesson from a component's best critique, mechanically.

    A passing component's strengths describe what made the prompt good (reuse it); a
    component that fell short leaves its fixes/weaknesses as a caution for next time.
    """
    strengths = list(getattr(crit, "strengths", []) or []) if crit else []
    fixes = list(getattr(crit, "actionable_fixes", []) or []) if crit else []
    weaknesses = list(getattr(crit, "weaknesses", []) or []) if crit else []
    if passed and strengths:
        return "What worked: " + "; ".join(strengths[:2])
    pts = fixes or weaknesses
    if pts:
        return "Watch out: " + "; ".join(pts[:2])
    return ""


def _render_lessons_md(role: str, entries: list[dict]) -> None:
    """Re-render the human-readable lessons/<role>.md from its jsonl (newest first)."""
    lines = [f"# Lessons · {role}", "", f"_{len(entries)} entries · updated {_now()}_", ""]
    for e in reversed(entries[-50:]):
        mark = "✅" if e.get("passed") else "⚠️"
        score = e.get("score", "—")
        topic = e.get("topic", "")
        lesson = e.get("lesson") or "(no lesson distilled)"
        prompt = " · winning prompt stored" if e.get("prompt") else ""
        lines.append(f"- {mark} **{score}/10** · _{topic}_ — {lesson}{prompt}")
    (LESSONS_DIR / f"{role}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _append_lesson(role: str, entry: dict) -> None:
    path = LESSONS_DIR / f"{role}.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    _render_lessons_md(role, _read_jsonl(path))


def _write_session(ts: str, topic: str, status: str, comps: dict,
                   totals: dict, tpac) -> None:
    lines = [
        f"# Session · {topic}",
        "",
        f"_Status: **{status}** · {_now()}_",
        "",
        f"- total tokens: **{totals.get('tokens', 0):,}** · calls: {totals.get('calls', 0)}",
        f"- tokens per accepted component: **{tpac if tpac is not None else '—'}**",
        "",
        "## Components",
        "",
        "| component | score | iters | passed | tokens |",
        "|---|--:|--:|:--:|--:|",
    ]
    for name, c in comps.items():
        mark = "✅" if c.get("passed") else "⚠️"
        lines.append(
            f"| {name} | {c.get('score', '—')} | {c.get('iterations', '—')} | "
            f"{mark} | {c.get('tokens', 0):,} |"
        )
    lines.append("")
    (SESSIONS_DIR / f"{ts}-{_slug(topic)}.md").write_text("\n".join(lines), encoding="utf-8")


def capture(topic: str, harvest: dict | None, specs: dict, crits: dict,
            status: str) -> dict:
    """Record one build into the knowledgebase (the mission-close step).

    `harvest` is `LoopLogger.harvest()`; `specs` maps role -> ComponentSpec (winning
    prompts); `crits` maps role -> the best Critique seen for that role. Returns the
    metrics row that was appended (handy for tests/logs).
    """
    _ensure_dirs()
    harvest = harvest or {"components": {}, "totals": {}}
    comps: dict = harvest.get("components", {}) or {}
    totals: dict = harvest.get("totals", {}) or {}
    kw = sorted(_keywords(topic))

    total_tokens = int(totals.get("tokens", 0) or 0)
    n_accepted = sum(1 for c in comps.values() if c.get("passed"))
    tpac = round(total_tokens / n_accepted, 1) if n_accepted else None

    row = {
        "ts": _now(),
        "topic": topic,
        "slug": _slug(topic),
        "status": status,
        "keywords": kw,
        "components": comps,
        "totals": totals,
        "tokens_per_build": total_tokens,
        "tokens_per_accepted_component": tpac,
        "accepted_components": n_accepted,
    }
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")

    for name, c in comps.items():
        crit = crits.get(name)
        spec = specs.get(name)
        _append_lesson(name, {
            "ts": _now(),
            "topic": topic,
            "keywords": kw,
            "score": c.get("score"),
            "passed": bool(c.get("passed")),
            "iterations": c.get("iterations"),
            "tokens": c.get("tokens"),
            "lesson": _lesson_from(crit, bool(c.get("passed"))),
            # store the winning prompt only when the component actually passed
            "prompt": (getattr(spec, "system_prompt", "") if (spec and c.get("passed")) else ""),
        })

    _write_session(_ts_compact(), topic, status, comps, totals, tpac)
    return row


# --- retrieve (mission start) -------------------------------------------------
def retrieve(role: str, topic: str, *, lesson_budget: int = LESSON_CHAR_BUDGET,
             seed_budget: int = SEED_CHAR_BUDGET) -> dict:
    """Mechanically surface prior knowledge for one component, char-budgeted.

    Returns {"seed_prompt", "lessons", "injected_chars"}. Pure file read, no LLM call.
    On an empty/cold KB returns empties so the caller behaves exactly as before.
    """
    entries = _read_jsonl(LESSONS_DIR / f"{role}.jsonl")
    if not entries:
        return {"seed_prompt": "", "lessons": [], "injected_chars": 0}

    kw = _keywords(topic)

    def overlap(e: dict) -> int:
        return len(kw & set(e.get("keywords", []) or []))

    # Best prior prompt: passed + has a stored prompt; highest score, fewest tokens.
    cands = [e for e in entries if e.get("passed") and e.get("prompt")]
    seed = ""
    if cands:
        best = sorted(cands, key=lambda e: (-(e.get("score") or 0), e.get("tokens") or 10**9))[0]
        seed = (best.get("prompt") or "")[:seed_budget]

    # Lessons: rank by topic-keyword overlap then score; dedupe; fill the char budget.
    ranked = sorted(entries, key=lambda e: (-overlap(e), -(e.get("score") or 0)))
    lessons: list[str] = []
    seen: set[str] = set()
    used = 0
    for e in ranked:
        text = (e.get("lesson") or "").strip()
        if not text or text in seen:
            continue
        if used + len(text) > lesson_budget:
            break
        lessons.append(text)
        seen.add(text)
        used += len(text)
        if len(lessons) >= MAX_LESSONS:
            break

    return {"seed_prompt": seed, "lessons": lessons, "injected_chars": len(seed) + used}


# --- summary (CLI) ------------------------------------------------------------
def summary() -> str:
    builds = _read_jsonl(LEDGER)
    if not builds:
        return f"Knowledgebase empty (no builds recorded at {LEDGER})."

    lines = ["# Knowledgebase summary", ""]
    tokens = [b.get("tokens_per_build", 0) for b in builds]
    lines.append(f"- builds recorded: **{len(builds)}**")
    lines.append(f"- tokens/build: first {tokens[0]:,} -> latest {tokens[-1]:,} "
                 f"(avg {sum(tokens)//len(tokens):,})")
    tpacs = [b["tokens_per_accepted_component"] for b in builds
             if b.get("tokens_per_accepted_component") is not None]
    if tpacs:
        lines.append(f"- tokens/accepted-component: first {tpacs[0]:,} -> latest {tpacs[-1]:,}")

    lines += ["", "## Builds", "", "| when | topic | status | tokens | tok/accept |",
              "|---|---|---|--:|--:|"]
    for b in builds[-15:]:
        tpac = b.get("tokens_per_accepted_component")
        lines.append(
            f"| {b.get('ts','')} | {b.get('topic','')} | {b.get('status','')} | "
            f"{b.get('tokens_per_build',0):,} | {tpac if tpac is not None else '—'} |"
        )

    # Per-role learning depth (how much the KB has accumulated for each component).
    role_files = sorted(LESSONS_DIR.glob("*.jsonl")) if LESSONS_DIR.exists() else []
    if role_files:
        lines += ["", "## Lessons by role", "",
                  "| role | entries | avg score | avg iters | avg tokens |",
                  "|---|--:|--:|--:|--:|"]
        for rf in role_files:
            es = _read_jsonl(rf)
            if not es:
                continue
            scores = [e["score"] for e in es if e.get("score") is not None]
            iters = [e["iterations"] for e in es if e.get("iterations") is not None]
            toks = [e["tokens"] for e in es if e.get("tokens") is not None]
            avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else "—"
            lines.append(f"| {rf.stem} | {len(es)} | {avg(scores)} | {avg(iters)} | "
                         f"{avg(toks)} |")

    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(summary())
