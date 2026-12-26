"""Plays the SIMULATED pilot week and writes its results.

    python scripts/pilot_week.py --out docs/evidence/simulated-pilot

It starts a throwaway PostgreSQL cluster and the labelled ERP simulator on this machine, contacts nothing
else and deletes both at the end. A week takes a few minutes. With --plan a stand-in model reads the mail
as well. With --live-model the real provider does: it receives the invented emails and charges for them.
See docs/evidence/simulated-pilot/EXPECTED.md.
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
    return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="Play the simulated pilot week.")
    parser.add_argument("--out", type=Path, help="folder for results.json and RESULTS.md")
    parser.add_argument("--days", type=int, default=7, choices=range(1, 8))
    parser.add_argument("--title", default="Simulated pilot week: results")
    parser.add_argument("--data", type=Path, default=None, help="folder with another week's business, messages and schedule")
    parser.add_argument("--live-model", action="store_true", help="let a real model provider read the invented emails, at its price")
    parser.add_argument("--plan", type=Path, default=None, help="the model's price, held-out result and spending limit. Alone, a stand-in model reads the mail")
    parser.add_argument("--price", action="store_true", help="only print the most a week with this plan can cost")
    parser.add_argument("--gcloud-sign-in", action="store_true", help="with --live-model: call Google as the person signed in to gcloud")
    options = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)

    from gluons.pilot import model_plan, report, scenario, score, week

    plan = model_plan.load(options.plan) if options.plan else None
    if options.price:
        if plan is None:
            parser.error("--price needs --plan")
        print(json.dumps(model_plan.most_it_can_cost(scenario.load(options.data or scenario.DATA), plan), indent=1))
        return 0
    if options.gcloud_sign_in:
        model_plan.sign_in_with_gcloud()
    if options.out is None:
        parser.error("--out is needed to play a week")

    started = {"commit": _git("rev-parse", "HEAD"), "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
               "at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")}
    with week.simulate(days=options.days, data=options.data or scenario.DATA, plan=plan, live_model=options.live_model) as finished:
        result = {**score.score(finished), "run": started}
    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / "results.json").write_text(json.dumps(result, indent=1, default=str) + "\n", encoding="utf-8")
    (options.out / "RESULTS.md").write_text(report.markdown(result, scenario.load(options.data or scenario.DATA), title=options.title), encoding="utf-8")
    counted = result["correct_inside_window"]
    print(f"SIMULATED: {counted['count']} of {counted['of']} correct inside the window. Gate {'passed' if result['gate']['passed'] else 'missed'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
