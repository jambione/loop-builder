"""Backend-agnostic chat client + a global Budget guardrail.

The model is pluggable (see `providers.py` / `config`): LM Studio, Ollama, GitHub Models,
or the Claude CLI. This module owns only the cross-cutting concerns that wrap every call
regardless of backend: the Budget (every call metered; once a hard ceiling is crossed the
build halts gracefully instead of running off a cliff) and the logging hook.
"""
from __future__ import annotations

import time

import config
import logs
import providers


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
    """Single chat completion against the active backend. Meters the global budget.

    `reasoning_effort` overrides the global default for this call — the adversarial
    verifier uses "high" so it reasons harder than the maker that produced the work.
    Backend-specific quirks (model flags, retries, request shape) live in providers.py.
    """
    budget.check()

    t0 = time.perf_counter()
    result = providers.get_provider().complete(
        messages, temperature, max_tokens, reasoning_effort
    )
    latency_ms = (time.perf_counter() - t0) * 1000
    content = result.content

    # Prefer the backend's real token accounting; fall back to a char estimate so the
    # budget is metered even on backends that don't report usage.
    if result.prompt_tokens is not None or result.completion_tokens is not None:
        ptok = result.prompt_tokens or 0
        ctok = result.completion_tokens or 0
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
