"""Durable memory for a build: STATE.md (human handoff) + build_state.json (machine).

"The agent forgets, the file does not." Everything the build learns is appended here
so a crash or budget halt leaves a readable note on the desk at 9am, not a wall of
logs. This is the Memory component of the builder itself.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import logs


def slugify(topic: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    return (s or "loop")[:60]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class Memory:
    def __init__(self, topic: str, base_dir: str = "output") -> None:
        self.topic = topic
        self.dir = Path(base_dir) / slugify(topic)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_md = self.dir / "STATE.md"
        self.state_json = self.dir / "build_state.json"
        self.log: list[str] = []          # chronological event log
        self.components: dict = {}         # name -> {score, iterations, passed}
        self.started = _now()

    def event(self, msg: str) -> None:
        line = f"{_now()} · {msg}"
        self.log.append(line)
        print(f"  · {msg}")
        logs.event(msg)

    def record_component(self, name: str, score: float, iters: int, passed: bool) -> None:
        self.components[name] = {
            "score": round(score, 2),
            "iterations": iters,
            "passed": passed,
        }

    # --- persistence ----------------------------------------------------------
    def save_json(self, extra: dict | None = None) -> None:
        data = {
            "topic": self.topic,
            "started": self.started,
            "updated": _now(),
            "components": self.components,
            "log": self.log,
        }
        if extra:
            data.update(extra)
        self.state_json.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def write_handoff(self, status: str, budget_summary: str, notes: str = "") -> None:
        lines = [
            f"# Loop build · {self.topic}",
            "",
            f"_Status: **{status}** · {_now()} · budget: {budget_summary}_",
            "",
            "## Components (maker score, graded by separate critic)",
        ]
        for name in self.components:
            c = self.components[name]
            mark = "✅" if c["passed"] else "⚠️"
            lines.append(
                f"- {mark} **{name}** — score {c['score']}/10 over {c['iterations']} "
                f"refinement pass(es)"
            )
        if notes:
            lines += ["", "## Notes", notes]
        lines += ["", "## Build log"]
        lines += [f"- {e}" for e in self.log]
        lines += [""]
        self.state_md.write_text("\n".join(lines), encoding="utf-8")

    def persist(self, status: str, budget_summary: str, notes: str = "") -> None:
        self.save_json()
        self.write_handoff(status, budget_summary, notes)
