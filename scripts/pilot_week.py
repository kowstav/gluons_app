"""Plays the SIMULATED pilot week and writes its results.

    python scripts/pilot_week.py --out docs/evidence/simulated-pilot/results

It starts a throwaway PostgreSQL cluster and the labelled ERP simulator on this machine, contacts nothing
else and deletes both at the end. A week takes a few minutes. See docs/evidence/simulated-pilot/EXPECTED.md.
"""
from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603, S607


def main() -> int:
    parser = argparse.ArgumentParser(description="Play the simulated pilot week.")
    parser.add_argument("--out", type=Path, required=True, help="folder for results.json and RESULTS.md")
    parser.add_argument("--days", type=int, default=7, choices=range(1, 8))
    parser.add_argument("--title", default="Simulated pilot week: results")
    options = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)

    from gluons.pilot import report, scenario, score, week

    started = {"commit": _git("rev-parse", "HEAD"), "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
               "at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")}
    with week.simulate(days=options.days) as finished:
        result = {**score.score(finished), "run": started}
    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / "results.json").write_text(json.dumps(result, indent=1, default=str) + "\n", encoding="utf-8")
    (options.out / "RESULTS.md").write_text(report.markdown(result, scenario.load(), title=options.title), encoding="utf-8")
    counted = result["correct_inside_window"]
    print(f"SIMULATED: {counted['count']} of {counted['of']} correct inside the window. Gate {'passed' if result['gate']['passed'] else 'missed'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
