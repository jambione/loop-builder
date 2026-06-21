"""Central configuration for the loop-builder.

Connection info per the user's environment, plus the caps/thresholds that act as
the global guardrails the context docs insist on ("every loop gets a cap").
"""

# ==========================================
# CONFIGURATION
# ==========================================
LM_STUDIO_URL = "http://localhost:1234/v1/chat/completions"
MODEL_NAME = "gpt-oss-20b-turboquant-mlx"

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

# Global budget ceiling for a single `build_loop.py` invocation.
MAX_CALLS = 200            # total LLM calls before BudgetExceeded
MAX_TOKENS = 400_000       # estimated total tokens (chars/4) before BudgetExceeded

# Default sampling. NOTE: gpt-oss spends part of max_tokens on a hidden reasoning
# channel before emitting content, so keep this generous or completions come back
# empty. reasoning_effort=low trims that overhead.
DEFAULT_TEMPERATURE = 0.4
DEFAULT_MAX_TOKENS = 3000
REASONING_EFFORT = "low"
