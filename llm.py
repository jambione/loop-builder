"""LM Studio chat client + a global Budget guardrail.

The Budget is the cost-control half of "Guardrails": every call is metered, and
once a hard ceiling is crossed the build halts gracefully instead of running off a
cliff. Iteration caps (in config) are the other half.
"""
from __future__ import annotations

import time

import requests

import config
import logs


class BudgetExceeded(Exception):
    """Raised when the global call/token ceiling is hit. Callers catch this and
    finalize partial state rather than crash."""


class Budget:
    def __init__(self, max_calls: int, max_tokens: int) -> None:
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.calls = 0
        self.tokens = 0  # estimated (chars / 4)

    def check(self) -> None:
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"call ceiling reached ({self.calls}/{self.max_calls})")
        if self.tokens >= self.max_tokens:
            raise BudgetExceeded(f"token ceiling reached (~{self.tokens}/{self.max_tokens})")

    def nearly_exhausted(self, headroom_calls: int = 4) -> bool:
        """Used by loops to stop early while there is still budget to finalize."""
        return self.calls >= (self.max_calls - headroom_calls)

    def record(self, prompt_chars: int, completion_chars: int) -> None:
        self.calls += 1
        self.tokens += (prompt_chars + completion_chars) // 4

    def record_tokens(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.calls += 1
        self.tokens += prompt_tokens + completion_tokens

    def summary(self) -> str:
        return f"{self.calls} calls / ~{self.tokens} tokens"


# Module-level budget shared across the whole build invocation.
budget = Budget(config.MAX_CALLS, config.MAX_TOKENS)


def chat(
    messages: list[dict],
    temperature: float = config.DEFAULT_TEMPERATURE,
    max_tokens: int = config.DEFAULT_MAX_TOKENS,
    reasoning_effort: str | None = None,
) -> str:
    """Single chat completion against LM Studio. Meters the global budget.

    `reasoning_effort` overrides the global default for this call — the adversarial
    verifier uses "high" so it reasons harder than the maker that produced the work.
    """
    budget.check()

    # Thinking-capable Qwen3 models burn the token budget on hidden reasoning before any
    # content — bad for fast, structured agentic calls. The /no_think token disables it
    # per-turn. But the *Instruct* variants (e.g. ...-2507) have no thinking mode and
    # treat /no_think as literal text, corrupting the prompt — so skip those.
    _name = config.MODEL_NAME.lower()
    _thinks = "qwen3" in _name and ("2507" not in _name or "thinking" in _name)
    if _thinks:
        messages = [dict(m) for m in messages]
        for m in reversed(messages):
            if m.get("role") == "user":
                m["content"] = (m.get("content", "").rstrip() + " /no_think").strip()
                break

    payload = {
        "model": config.MODEL_NAME,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    # reasoning_effort is gpt-oss-specific; only send it for those models so other
    # models (Qwen, Mistral, …) aren't tripped up by an unknown parameter.
    if "gpt-oss" in config.MODEL_NAME.lower():
        payload["reasoning_effort"] = reasoning_effort or config.REASONING_EFFORT
    t0 = time.perf_counter()
    resp = requests.post(
        config.LM_STUDIO_URL, json=payload, timeout=config.TIMEOUT_SECONDS
    )
    latency_ms = (time.perf_counter() - t0) * 1000
    # 400 from LM Studio means KV cache pressure (context + max_tokens exceeds budget).
    # Sleep briefly to let the server recover, then retry with a halved output cap.
    if resp.status_code == 400:
        time.sleep(3)
        payload["max_tokens"] = max(256, payload.get("max_tokens", 512) // 2)
        resp = requests.post(
            config.LM_STUDIO_URL, json=payload, timeout=config.TIMEOUT_SECONDS
        )
        latency_ms = (time.perf_counter() - t0) * 1000
    resp.raise_for_status()
    data = resp.json()
    content = (data["choices"][0]["message"].get("content") or "").strip()

    # Prefer the server's real token accounting; fall back to a char estimate.
    usage = data.get("usage") or {}
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        ptok = usage.get("prompt_tokens", 0)
        ctok = usage.get("completion_tokens", 0)
        budget.record_tokens(ptok, ctok)
    else:
        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        ptok = prompt_chars // 4
        ctok = len(content) // 4
        budget.record(prompt_chars, len(content))

    logs.llm_call(messages, content, ptok, ctok, latency_ms)
    return content


def system_user(system: str, user: str, **kw) -> str:
    """Convenience for the common system+user shape."""
    return chat(
        [{"role": "system", "content": system}, {"role": "user", "content": user}], **kw
    )
