#!/usr/bin/env python3
"""Show whether a loop is running and what step it's on.

Each build/run writes a concise, always-overwritten status file
(`output/<slug>/logs/<label>-status.txt`). This finds the most recently updated one
and prints it. Add a slug substring to target a specific loop.

Usage:
    python status.py                 # most recently active loop
    python status.py retirement      # most recent loop whose path matches "retirement"
    python status.py --all           # one-line summary of every loop's status
    watch -n1 python status.py       # live dashboard
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

OUT = Path("output")


def _status_files(needle: str = "") -> list[Path]:
    files = sorted(OUT.glob("**/logs/*-status.txt"), key=lambda p: p.stat().st_mtime,
                   reverse=True)
    if needle:
        files = [p for p in files if needle.lower() in str(p).lower()]
    return files


def _age_s(p: Path) -> float:
    return time.time() - p.stat().st_mtime


def main() -> int:
    args = [a for a in sys.argv[1:] if a]
    show_all = "--all" in args
    needle = next((a for a in args if not a.startswith("-")), "")

    files = _status_files(needle)
    if not files:
        print("no loop status found under output/ (nothing has run yet)")
        return 1

    if show_all:
        for p in files:
            first = p.read_text().splitlines()[0] if p.read_text().strip() else "—"
            age = _age_s(p)
            live = "live" if age < 30 and first.startswith("RUNNING") else f"{age:.0f}s ago"
            print(f"[{live:>9}] {first}")
        return 0

    p = files[0]
    body = p.read_text()
    age = _age_s(p)
    print(body, end="")
    # A loop that says RUNNING but hasn't updated recently is probably dead (dead-man).
    if body.startswith("RUNNING") and age > 45:
        print(f"\n⚠️  no update for {age:.0f}s — the loop may have stalled or crashed.")
    print(f"\n(source: {p})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
