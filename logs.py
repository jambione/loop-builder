"""Logs & reports for loops — both building one and running one.

Two levels, per the request:
  - DETAILED logs: every LLM call (full prompt, full response, tokens, latency) plus
    every milestone/metric, streamed to logs/<label>-detailed.jsonl and rendered to
    logs/<label>-detailed.md.
  - SUMMARY report: report-<label>.md — outcome, per-phase and per-component
    aggregates (calls / tokens / latency), scores, and a milestone timeline.

`llm.chat` auto-feeds every call here; callers add attribution with `logs.context(...)`.
A LoopLogger is bound to one output directory; `current` is the active one (or None,
in which case every helper is a safe no-op).
"""
from __future__ import annotations

import contextlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

current: "LoopLogger | None" = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _trunc(s: str, n: int = 600) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + f" …[+{len(s) - n} chars]"


class LoopLogger:
    def __init__(self, out_dir, label: str = "build", topic: str = "") -> None:
        self.dir = Path(out_dir)
        self.logs_dir = self.dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.label = label
        self.topic = topic
        self.seq = 0
        self.events: list[dict] = []
        self._ctx: dict = {}
        self.started_wall = _now()
        self.started_perf = time.perf_counter()
        self.jsonl_path = self.logs_dir / f"{label}-detailed.jsonl"
        self._jsonl = open(self.jsonl_path, "w")
        # Concise, always-overwritten heartbeat: "is a loop running and on what step".
        self.status_path = self.logs_dir / f"{label}-status.txt"
        self._step: dict = {}     # rolling phase/component/iteration/turn
        self._write_status("RUNNING", "starting")

    # --- attribution context --------------------------------------------------
    @contextlib.contextmanager
    def context(self, **kw):
        prev = self._ctx
        self._ctx = {**prev, **{k: v for k, v in kw.items() if v is not None}}
        try:
            yield
        finally:
            self._ctx = prev

    # --- recording ------------------------------------------------------------
    def _emit(self, kind: str, **data) -> dict:
        self.seq += 1
        ev = {"seq": self.seq, "ts": _now(), "kind": kind, **data}
        self.events.append(ev)
        self._jsonl.write(json.dumps(ev) + "\n")
        self._jsonl.flush()
        self._update_step(ev)
        return ev

    def _update_step(self, ev: dict) -> None:
        """Refresh the live status file from the latest event."""
        for k in ("phase", "component", "iteration", "turn"):
            if k in ev and ev[k] is not None:
                self._step[k] = ev[k]
        kind = ev["kind"]
        if kind == "llm":
            tag = "/".join(str(ev[k]) for k in ("phase", "component", "iteration") if k in ev)
            last = f"[llm] {tag or '—'} · {ev.get('prompt_tokens',0)+ev.get('completion_tokens',0)} tok · {ev.get('latency_ms',0):.0f}ms"
        elif kind == "event":
            last = ev.get("message", "")
        elif kind == "smoke_turn":
            last = f"turn {ev.get('turn')} → {ev.get('route')}: {str(ev.get('detail',''))[:60]}"
        elif kind == "component_done":
            last = f"{ev.get('component')} built · score {ev.get('score')}"
        elif kind == "smoke_result":
            last = f"smoke pass {ev.get('outer')} scored {ev.get('score')} (weakest {ev.get('weakest')})"
        elif kind == "verify":
            last = f"verifier {'PASS' if ev.get('passed') else 'BLOCK'} · score {ev.get('score')}"
        else:
            last = kind
        self._write_status("RUNNING", last)

    def _write_status(self, state: str, last: str) -> None:
        elapsed = time.perf_counter() - self.started_perf
        step = " · ".join(f"{k}={v}" for k, v in self._step.items()) or "—"
        try:
            from llm import budget          # lazy: avoid import cycle at module load
            cost = budget.summary()
        except Exception:
            cost = "—"
        body = (
            f"{state} · {self.label} · {self.topic}\n"
            f"step:    {step}\n"
            f"last:    {last}\n"
            f"elapsed: {elapsed:.0f}s · budget: {cost} · events: {self.seq}\n"
            f"updated: {_now()}\n"
        )
        self.status_path.write_text(body, encoding="utf-8")

    def llm(self, messages, response, prompt_tokens, completion_tokens, latency_ms):
        user_msg = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"), ""
        )
        return self._emit(
            "llm",
            **self._ctx,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=round(latency_ms, 1),
            prompt_preview=_trunc(user_msg),
            response_preview=_trunc(response),
            messages=messages,          # full record lives in the jsonl
            response=response,
        )

    def event(self, message: str, **data) -> dict:
        return self._emit("event", message=message, **{**self._ctx, **data})

    def metric(self, kind: str, **data) -> dict:
        return self._emit(kind, **{**self._ctx, **data})

    # --- reporting ------------------------------------------------------------
    def _llm_events(self) -> list[dict]:
        return [e for e in self.events if e["kind"] == "llm"]

    def _aggregate(self, key: str) -> dict:
        agg: dict[str, dict] = {}
        for e in self._llm_events():
            k = e.get(key, "—") or "—"
            a = agg.setdefault(k, {"calls": 0, "tokens": 0, "latency_ms": 0.0})
            a["calls"] += 1
            a["tokens"] += e.get("prompt_tokens", 0) + e.get("completion_tokens", 0)
            a["latency_ms"] += e.get("latency_ms", 0.0)
        return agg

    def _totals(self) -> dict:
        ev = self._llm_events()
        return {
            "calls": len(ev),
            "tokens": sum(e.get("prompt_tokens", 0) + e.get("completion_tokens", 0) for e in ev),
            "latency_ms": sum(e.get("latency_ms", 0.0) for e in ev),
            "wall_s": round(time.perf_counter() - self.started_perf, 1),
        }

    def harvest(self) -> dict:
        """Structured build summary for the knowledgebase: per-component score / iters /
        passed (from `component_done` metrics) joined with token cost (from the per-call
        aggregate), plus build totals. Pure read of already-recorded events — no new
        measurement. Mirrors what `_write_report_md` renders, but as data."""
        comp_done = {e["component"]: e for e in self.events if e["kind"] == "component_done"}
        comp_agg = self._aggregate("component")
        components: dict[str, dict] = {}
        for c in sorted(set(comp_done) | set(comp_agg)):
            d = comp_done.get(c, {})
            a = comp_agg.get(c, {"calls": 0, "tokens": 0})
            components[c] = {
                "score": d.get("score"),
                "iterations": d.get("iterations"),
                "passed": bool(d.get("passed")),
                "calls": a["calls"],
                "tokens": a["tokens"],
            }
        return {"topic": self.topic, "components": components, "totals": self._totals()}

    def _write_detailed_md(self) -> None:
        lines = [
            f"# Detailed log · {self.label} · {self.topic}",
            f"_started {self.started_wall} · {len(self._llm_events())} LLM calls_",
            "",
        ]
        for e in self.events:
            if e["kind"] == "llm":
                tag = " / ".join(
                    str(e[k]) for k in ("phase", "component", "iteration") if k in e
                ) or "—"
                lines += [
                    f"## #{e['seq']} · LLM · {tag}",
                    f"_{e['ts']} · {e['prompt_tokens']}+{e['completion_tokens']} tok · "
                    f"{e['latency_ms']} ms_",
                    "",
                    "**prompt:**", "```", e["prompt_preview"], "```",
                    "**response:**", "```", e["response_preview"], "```",
                    "",
                ]
            elif e["kind"] == "event":
                lines.append(f"- `#{e['seq']}` {e.get('message', '')}")
            else:
                extra = {k: v for k, v in e.items() if k not in ("seq", "ts", "kind")}
                lines.append(f"- `#{e['seq']}` **{e['kind']}** · {json.dumps(extra)}")
        (self.logs_dir / f"{self.label}-detailed.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def _write_report_md(self, status: str, budget_summary: str, notes: str = "") -> None:
        t = self._totals()
        avg = round(t["latency_ms"] / t["calls"], 1) if t["calls"] else 0
        lines = [
            f"# Report · {self.label} · {self.topic}",
            "",
            f"- **Status:** {status}",
            f"- **Finished:** {_now()}",
            f"- **Wall time:** {t['wall_s']} s",
            f"- **LLM calls:** {t['calls']}  ·  **tokens:** {t['tokens']:,}  ·  "
            f"**avg latency:** {avg} ms",
            f"- **Budget:** {budget_summary}",
        ]
        if notes:
            lines += ["", "## Notes", notes]

        # Per-phase
        phase_agg = self._aggregate("phase")
        if phase_agg:
            lines += ["", "## By phase", "", "| phase | calls | tokens | latency (s) |",
                      "|---|--:|--:|--:|"]
            for k, a in sorted(phase_agg.items(), key=lambda x: -x[1]["tokens"]):
                lines.append(f"| {k} | {a['calls']} | {a['tokens']:,} | "
                             f"{a['latency_ms']/1000:.1f} |")

        # Per-component (built scores from metrics, plus token cost)
        comp_done = {e["component"]: e for e in self.events if e["kind"] == "component_done"}
        comp_agg = self._aggregate("component")
        comps = sorted(set(comp_done) | set(comp_agg))
        if comps:
            lines += ["", "## By component", "",
                      "| component | score | iters | passed | calls | tokens | tok/accept |",
                      "|---|--:|--:|:--:|--:|--:|--:|"]
            for c in comps:
                d = comp_done.get(c, {})
                a = comp_agg.get(c, {"calls": 0, "tokens": 0})
                score = d.get("score", "—")
                iters = d.get("iterations", "—")
                passed = "✅" if d.get("passed") else ("⚠️" if d else "—")
                # cost-per-accepted-change: the token cost only counts if the piece
                # actually passed; an unaccepted component's tokens bought nothing.
                accept = f"{a['tokens']:,}" if d.get("passed") else "—"
                lines.append(f"| {c} | {score} | {iters} | {passed} | "
                             f"{a['calls']} | {a['tokens']:,} | {accept} |")

        # Smoke / outer-loop results
        smoke = [e for e in self.events if e["kind"] == "smoke_result"]
        if smoke:
            lines += ["", "## Smoke-test results", "",
                      "| outer pass | score | weakest | passed |", "|--:|--:|---|:--:|"]
            for e in smoke:
                lines.append(f"| {e.get('outer','—')} | {e.get('score','—')} | "
                             f"{e.get('weakest','—')} | "
                             f"{'✅' if e.get('passed') else '⚠️'} |")

        # Run turns (for run reports)
        turns = [e for e in self.events if e["kind"] == "smoke_turn"]
        if turns:
            lines += ["", "## Run turns", ""]
            for e in turns:
                lines.append(f"- turn {e.get('turn')}: → {e.get('route')} · "
                             f"{e.get('detail','')}")

        # Milestone timeline
        msgs = [e for e in self.events if e["kind"] == "event"]
        if msgs:
            lines += ["", "## Timeline", ""]
            for e in msgs:
                lines.append(f"- {e['ts']} · {e.get('message','')}")

        lines.append("")
        (self.dir / f"report-{self.label}.md").write_text(
            "\n".join(lines), encoding="utf-8")

    def close(self, status: str = "complete", budget_summary: str = "", notes: str = "") -> dict:
        self._write_detailed_md()
        self._write_report_md(status, budget_summary, notes)
        self._write_status(f"DONE ({status})", "finished")
        self._jsonl.close()
        return {
            "report": str(self.dir / f"report-{self.label}.md"),
            "detailed": str(self.logs_dir / f"{self.label}-detailed.md"),
            "jsonl": str(self.jsonl_path),
            "status": str(self.status_path),
        }


# --- module-level helpers (safe no-ops when no logger is active) --------------
@contextlib.contextmanager
def context(**kw):
    if current is None:
        yield
        return
    with current.context(**kw):
        yield


def llm_call(messages, response, prompt_tokens, completion_tokens, latency_ms):
    if current is not None:
        current.llm(messages, response, prompt_tokens, completion_tokens, latency_ms)


def event(message: str, **data):
    if current is not None:
        current.event(message, **data)


def metric(kind: str, **data):
    if current is not None:
        current.metric(kind, **data)
