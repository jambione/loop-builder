#!/usr/bin/env python3
"""CLI entrypoint — build the best main loop for a topic.

Usage:
    python build_loop.py "build a CI failure triage agent"

Writes output/<slug>/ with spec.json, prompts/<component>.md, STATE.md, build_state.json.
"""
from __future__ import annotations

import sys

import providers
from builder import build


def main() -> int:
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print('usage: python build_loop.py "<topic>"')
        return 2
    topic = " ".join(sys.argv[1:]).strip()

    print(f"\n=== Loop Builder: building a loop for ===\n  {topic}")
    print(f"  backend: {providers.describe()}\n")
    result = build(topic)
    print(
        f"\n=== {result['status']} ===\n"
        f"artifacts: {result['dir']}/  (spec.json, prompts/, STATE.md)\n"
        f"budget used: {result['budget']}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
