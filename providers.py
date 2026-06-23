"""Pluggable LLM backends. The rest of the builder calls `llm.chat`; this is the only
module that knows *which* model is answering.

Two kinds, selected in `config` (LLM_PROVIDER + per-run env overrides):
  - OpenAICompatProvider — any server speaking the OpenAI /chat/completions shape:
    LM Studio and Ollama (local, keyless) and GitHub Models (hosted, Bearer token).
  - ClaudeCLIProvider — the Claude Code CLI in headless print mode (`claude -p`).

Each returns a ChatResult(content, prompt_tokens, completion_tokens). Token counts are the
backend's real usage when it reports them, else None — the caller (llm.chat) then falls
back to a char-based estimate for budgeting, so metering still works on any backend.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import NamedTuple, Optional

import requests

import config


class ChatResult(NamedTuple):
    content: str
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]


# --- OpenAI-compatible HTTP: LM Studio / Ollama / GitHub Models ----------------
class OpenAICompatProvider:
    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 timeout: int = config.TIMEOUT_SECONDS) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def complete(self, messages, temperature, max_tokens, reasoning_effort) -> ChatResult:
        name = (self.model or "").lower()
        # Thinking-capable Qwen3 models burn the budget on hidden reasoning before any
        # content; /no_think disables it per-turn. The *Instruct* variants (…-2507) have no
        # thinking mode and treat /no_think as literal text, so skip those.
        thinks = "qwen3" in name and ("2507" not in name or "thinking" in name)
        if thinks:
            messages = [dict(m) for m in messages]
            for m in reversed(messages):
                if m.get("role") == "user":
                    m["content"] = (m.get("content", "").rstrip() + " /no_think").strip()
                    break

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        # reasoning_effort is gpt-oss-specific; only send it to those models so other
        # models (Qwen, Llama, GPT-4.x, …) aren't tripped up by an unknown parameter.
        if "gpt-oss" in name:
            payload["reasoning_effort"] = reasoning_effort or config.REASONING_EFFORT

        resp = requests.post(self.url, json=payload, headers=self._headers(),
                             timeout=self.timeout)
        # A 400 from a local server usually means KV-cache/context pressure (prompt +
        # max_tokens exceeds the budget). Back off briefly and retry once with a smaller
        # output cap.
        if resp.status_code == 400:
            time.sleep(3)
            payload["max_tokens"] = max(256, int(payload.get("max_tokens", 512)) // 2)
            resp = requests.post(self.url, json=payload, headers=self._headers(),
                                 timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        content = (data["choices"][0]["message"].get("content") or "").strip()
        usage = data.get("usage") or {}
        return ChatResult(content, usage.get("prompt_tokens"), usage.get("completion_tokens"))


# --- Claude Code CLI (headless) -----------------------------------------------
class ClaudeCLIProvider:
    """Claude Code CLI in headless mode. System messages replace the default agent prompt
    (`--system-prompt`) so the component's own instructions drive behavior; the user text is
    piped on stdin; one turn, JSON out so we can read real token usage.

    temperature/max_tokens have no CLI equivalent and are ignored; `reasoning_effort` maps
    to `--effort` when it is one of the CLI's accepted levels.
    """
    _EFFORTS = {"low", "medium", "high", "xhigh", "max"}
    # The CLI refuses to launch nested inside a Claude Code session; since this provider
    # is meant to be driven programmatically, strip the markers so it runs either way.
    _NESTED_GUARDS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID",
                      "CLAUDE_CODE_CHILD_SESSION")

    def __init__(self, model: str, timeout: int = config.TIMEOUT_SECONDS) -> None:
        self.model = model
        self.timeout = timeout
        self.bin = shutil.which(os.environ.get("CLAUDE_BIN", "claude"))

    def complete(self, messages, temperature, max_tokens, reasoning_effort) -> ChatResult:
        if not self.bin:
            raise RuntimeError(
                "Claude CLI not found on PATH. Install Claude Code, set CLAUDE_BIN to its "
                "path, or pick another backend with LLM_PROVIDER."
            )
        system = "\n\n".join(
            m.get("content", "") for m in messages if m.get("role") == "system"
        )
        convo = [m for m in messages if m.get("role") != "system"]
        if len(convo) == 1:
            user = convo[0].get("content", "")
        else:
            user = "\n\n".join(f"{m.get('role')}: {m.get('content','')}" for m in convo)

        # --max-turns 1 forces a single completion (no tool loop). (--bare would skip
        # auto-discovery for cheaper calls, but it isn't in older CLI builds, so omit it.)
        cmd = [self.bin, "-p", "--output-format", "json",
               "--model", self.model, "--max-turns", "1"]
        if system:
            cmd += ["--system-prompt", system]
        eff = (reasoning_effort or "").lower()
        if eff in self._EFFORTS:
            cmd += ["--effort", eff]

        env = {k: v for k, v in os.environ.items() if k not in self._NESTED_GUARDS}
        proc = subprocess.run(cmd, input=user, capture_output=True, text=True,
                              timeout=self.timeout, env=env)
        if proc.returncode != 0:
            raise RuntimeError(
                f"claude CLI failed ({proc.returncode}): "
                f"{(proc.stderr or proc.stdout or '').strip()[:500]}"
            )
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            # Unexpected non-JSON; treat raw stdout as the answer and estimate tokens.
            return ChatResult(proc.stdout.strip(), None, None)
        if data.get("is_error"):
            raise RuntimeError(f"claude CLI error: {str(data.get('result', ''))[:500]}")
        content = (data.get("result") or "").strip()
        usage = data.get("usage") or {}
        # Bill the full prompt context: fresh input + cache read + cache creation. The bare
        # input_tokens field alone (often ~0 on a cache hit) would badly undercount cost.
        if usage:
            ptok = ((usage.get("input_tokens") or 0)
                    + (usage.get("cache_read_input_tokens") or 0)
                    + (usage.get("cache_creation_input_tokens") or 0))
            ctok = usage.get("output_tokens") or 0
        else:
            ptok = ctok = None
        return ChatResult(content, ptok, ctok)


# --- selection ----------------------------------------------------------------
_provider = None


def get_provider():
    """Build the active provider from config (cached for the process)."""
    global _provider
    if _provider is None:
        a = config.ACTIVE
        if a["kind"] == "claude_cli":
            _provider = ClaudeCLIProvider(model=a["model"])
        else:
            _provider = OpenAICompatProvider(
                base_url=a["base_url"], model=a["model"], api_key=a.get("api_key")
            )
    return _provider


def describe() -> str:
    a = config.ACTIVE
    return f"{a['name']} · {a['model']} · {a.get('base_url') or 'claude CLI'}"
