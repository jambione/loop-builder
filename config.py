"""Central configuration for the loop-builder.

Connection info per the user's environment, plus the caps/thresholds that act as
the global guardrails the context docs insist on ("every loop gets a cap").
"""
import os as _os
from pathlib import Path as _Path


def _load_dotenv() -> None:
    """Tiny dependency-free .env loader: KEY=VALUE lines populate the environment
    (without overriding anything already set). Used for web-search API keys."""
    env = _Path(__file__).resolve().parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and key not in _os.environ:
            _os.environ[key] = val


_load_dotenv()

# ==========================================
# LLM PROVIDER (modular: the model does not always come from LM Studio)
# ==========================================
# Pick a backend with LLM_PROVIDER; override the model / endpoint / key per run with
# LLM_MODEL / LLM_BASE_URL / LLM_API_KEY without editing this file. All HTTP backends speak
# the OpenAI /chat/completions shape; "claude" shells out to the Claude Code CLI headless.
PROVIDERS = {
    # OpenAI-compatible local server (LM Studio). No API key.
    "lmstudio": {
        "kind": "openai",
        "base_url": "http://localhost:1234/v1",
        "api_key_env": None,
        "model": "qwen/qwen3-30b-a3b-2507",
    },
    # Ollama's OpenAI-compatible endpoint. No API key; `ollama serve` must be running.
    "ollama": {
        "kind": "openai",
        "base_url": "http://localhost:11434/v1",
        "api_key_env": None,
        "model": "llama3.1",
    },
    # GitHub Models (hosted, OpenAI-compatible). Needs a token with `models: read`.
    "github": {
        "kind": "openai",
        "base_url": "https://models.github.ai/inference",
        "api_key_env": "GITHUB_TOKEN",
        "model": "openai/gpt-4.1",
    },
    # Claude Code CLI in headless mode (`claude -p --output-format json`).
    "claude": {
        "kind": "claude_cli",
        "base_url": None,
        "api_key_env": None,
        "model": "sonnet",
    },
}

LLM_PROVIDER = _os.environ.get("LLM_PROVIDER", "lmstudio").lower()


def _active_provider() -> dict:
    """Resolve the active backend: a preset, overlaid with per-run env overrides."""
    name = LLM_PROVIDER if LLM_PROVIDER in PROVIDERS else "lmstudio"
    p = dict(PROVIDERS[name])
    p["name"] = name
    p["model"] = _os.environ.get("LLM_MODEL", p.get("model"))
    if p.get("base_url"):
        p["base_url"] = _os.environ.get("LLM_BASE_URL", p["base_url"])
    key = _os.environ.get("LLM_API_KEY")
    if not key and p.get("api_key_env"):
        key = _os.environ.get(p["api_key_env"])
    p["api_key"] = key
    return p


ACTIVE = _active_provider()
PROVIDER_KIND = ACTIVE["kind"]
MODEL_NAME = ACTIVE["model"]      # kept for callers + model-specific request quirks

TIMEOUT_SECONDS = 200

# --- Guardrails: hard stops ---------------------------------------------------
# A loop that cannot stop is "a money fire with a verifier on top". Every loop in
# this project is bounded by an iteration cap AND the global Budget below.
INNER_MAX_ITERS = 4        # per-component refinement passes
OUTER_MAX_ITERS = 3        # whole-loop assemble -> smoke-test -> improve passes
SMOKE_MAX_TURNS = 14       # main-loop turns during a run (enough to reach finish+verify)

PASS_THRESHOLD = 8.0       # critic score (0-10) at/above which a piece is "good enough"

# Adversarial verifier: how many times it may block a "finish" before the loop
# halts as "blocked" (prevents an endless block/retry spin).
VERIFIER_MAX_BLOCKS = 2
VERIFIER_REASONING = "high"   # the verifier reasons harder than the maker

# Global budget ceiling for a single `build_loop.py` invocation. Overridable per run with
# LLM_MAX_CALLS / LLM_MAX_TOKENS — handy to cap spend on metered backends (e.g. a quick,
# cheap test run) without editing this file. Hosted models carry a large cached context per
# call, so the call cap is usually the more meaningful bound there.
MAX_CALLS = int(_os.environ.get("LLM_MAX_CALLS", 200))     # total LLM calls before BudgetExceeded
MAX_TOKENS = int(_os.environ.get("LLM_MAX_TOKENS", 400_000))  # total tokens before BudgetExceeded

# Web tools (Gate: --allow-web). Backend auto-selects: Tavily if TAVILY_API_KEY,
# else Brave if BRAVE_API_KEY, else keyless DuckDuckGo HTML.
WEB_MAX_RESULTS = 5
WEB_TIMEOUT = 12
WEB_FETCH_MAX_CHARS = 4000

# Default sampling. NOTE: gpt-oss spends part of max_tokens on a hidden reasoning
# channel before emitting content, so keep this generous or completions come back
# empty. reasoning_effort=low trims that overhead.
DEFAULT_TEMPERATURE = 0.4
DEFAULT_MAX_TOKENS = 3000
REASONING_EFFORT = "low"
