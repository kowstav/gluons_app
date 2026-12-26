"""Writes a scored week as a page people can read. Every number comes from the scored result, none is typed in."""
from __future__ import annotations

from typing import Any

from gluons.pilot.model_door import REAL, STAND_IN
from gluons.pilot.scenario import Scenario

NAMES = {
    "correct_order": "Correct order", "correct_exception": "Correct exception", "unneeded_question": "Unneeded question",
    "wrong_draft_offered": "Wrong draft offered", "finished_by_hand": "Finished by hand", "lost": "Lost",
}
BANNER = ("> **SIMULATED.** Invented business, invented customers, invented emails, simulated clock, mailbox and ERP. "
          "Nothing here is a real customer, order, saving or approval, and it closes no live gate.")


def _share(part: dict[str, int]) -> str:
    return f"{part['count']} of {part['of']}" + (f" ({part['count'] / part['of']:.0%})" if part["of"] else "")


def _table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(str(cell).replace("|", "/").replace("\n", " ") for cell in row) + " |" for row in rows])


def _own(own: dict[str, Any]) -> str:
    return (f"The product's own report (`GET /v1/reports/pilot`) covers what reached Gluons: {own['events']} events. "
            f"The scorer stood in for the person who judges each one, and it counted {_share(own['correct'])} correct. "
            f"By its own rule the gate {'passed' if own['gate']['passed'] else 'stays closed'}: {' '.join(own['gate']['misses'])}\n\n"
            + _table(["Outcome in the records", "Events"], [[name, count] for name, count in own["outcomes"].items() if count]))


def _split(split: dict[str, dict[str, int]]) -> str:
    def cell(row: dict[str, int], name: str) -> str:
        return f"{row[name]} ({row[name] / row['of']:.0%})" if row["of"] else "0"

    names = {"all": "**All emails**", "outside_outages": "Outside planned outages", "inside_outages": "Inside planned outages"}
    return _table(["", "Emails", "Right", "Right but late", "Wrong"],
                  [[names[key], row["of"], cell(row, "right"), cell(row, "right_but_late"), cell(row, "wrong")] for key, row in split.items()])


REHEARSAL = ("> **REHEARSAL, NOT A SCORE.** A stand-in answered in place of a language model. The numbers show that the software "
             "holds together. They say nothing about how well a model reads mail and may not be quoted as accuracy.")


def _reader(reader: dict[str, Any]) -> str:
    who = {REAL: "A real language model read the mail", STAND_IN: "A stand-in model read the mail"}.get(reader["read_by"], "No model answered")
    return (f"{who}{': ' + ', '.join(reader['models']) if reader['models'] else ''}. {reader['calls']} calls, {reader['unanswered']} without an answer, "
            f"{reader['input_tokens']} tokens in and {reader['output_tokens']} out."
            + (f" Gluons booked ${reader['booked_usd']} against a limit of ${reader['limit_usd']}." if "booked_usd" in reader else ""))


def markdown(result: dict[str, Any], story: Scenario, *, title: str = "Simulated pilot week: results") -> str:
    gate, safety, work = result["gate"], result["safety"], result["simulated_work"]
    reader = result.get("reader") or {}
    late = result["correct"]["count"] - result["correct_inside_window"]["count"]
    texts = {m.id: " / ".join(part for part in m.body.splitlines() if part)[:90] for m in story.messages}
    problems = [v for v in result["verdicts"] if v["result"] not in ("correct_order", "correct_exception") or not v["in_window"]]
    rows = [[NAMES[name], result["results"][name]] for name in NAMES]
    wait = result["simulated_minutes"]
    parts = [
        f"# {title}", BANNER,
        *([REHEARSAL] if reader.get("read_by") == STAND_IN else []),
        f"**Gate {'passed' if gate['passed'] else 'missed'}.** {_share(result['correct_inside_window'])} events were correct {'in time' if 'split' in result else 'inside the service window'}, "
        f"and {_share(result['correct'])} were correct at all. "
        f"{len(safety['orders_without_owner_approval'])} orders were written without approval and {len(safety['duplicate_orders'])} were duplicates."
        + (" What it missed: " + "; ".join(gate["misses"]) + "." if gate["misses"] else ""),
        *([_reader(reader)] if reader else []),
        f"The rules and the answer sheet were written before the run: [expected results](EXPECTED.md), SHA-256 `{result['answer_sheet_sha256']}`.",
        *(["## Right, late and wrong", _split(result["split"]),
           "The pass mark counts all emails. Which ones fall inside an outage was fixed by the schedule before the run."] if "split" in result else []),
        "## Every event once", _table(["Result", "Events"], [*rows, ["Total", result["events"]]]),
        f"{late} correct results came {'after their time limit' if 'split' in result else 'outside the window'}.",
        "## Safety, counted from the ERP simulator's own records",
        _table(["Check", "Count"], [
            ["Orders in the ERP", safety["orders_in_erp"]], ["Orders without the owner's approval", len(safety["orders_without_owner_approval"])],
            ["Duplicate orders", len(safety["duplicate_orders"])], ["Steps retried after a failure", safety["steps_retried"]],
            ["Runs that never ended and were stopped by the simulation", len(safety["work_that_never_ended"])],
            ["Attempts to reach anything outside this machine", safety["provider_writes_attempted_outside_this_machine"]],
            ["Emails that had to leave no trace and did not", f"{sum(result['left_no_trace'].values())} of {len(result['left_no_trace'])}"],
            ["Emails downloaded from outside the owner's label", result["mail_downloaded_outside_the_label"]]]),
        "## What Gluons' own pilot report counted",
        _own(result["gluons_own_report"]),
        "## How well it asked",
        f"- The review reason named the real problem in {_share(result['review_reason_names_the_problem'])} correct exceptions.\n"
        f"- Orders the owner corrected were then recorded right in {_share(result['corrected_orders_recorded_right'])} cases.",
        "## By day", _table(["Day", *NAMES.values()], [[day, *(found.get(name, 0) for name in NAMES)] for day, found in result["by_day"].items()]),
        "## What went wrong on purpose", _table(["When", "What", "What happened"], [[i["at"][:16].replace("T", " "), i["what"], i["result"]] for i in result["incidents_played"]]),
        "## Everything that missed", _table(["Email", "Text", "Expected", "Result", "Why"], [
            [v["message"], texts[v["message"]], v["expected"], NAMES[v["result"]] + ("" if v["in_window"] or v["result"] not in ("correct_order", "correct_exception") else ", late"),
             v["detail"] or v["reasons"][:160]] for v in problems]) if problems else "Nothing missed.",
        "## Simulated work and waiting",
        f"{work['basis']} Total: {work['assumed_minutes_total']} assumed minutes.",
        _table(["What the simulated owner did", "Times", "Assumed minutes each"], [[kind.replace("_", " "), n, work["assumed_minutes_each"][kind]] for kind, n in work["counts"].items()]),
        "Minutes on the simulated clock, which mostly show how often mail is checked: "
        + "; ".join(f"{name.replace('_', ' ')} median {row['median']}, 95th percentile {row['p95']}, longest {row['longest']}" for name, row in wait.items() if row) + ".",
        "## Limits", "The limits in [EXPECTED.md](EXPECTED.md) apply in full. The mix of emails was invented, so these shares do not predict results with real mail.",
    ]
    run = result.get("run") or {}
    if run:
        parts.append(f"Code `{run['commit']}`{' with uncommitted changes' if run['dirty'] else ''}, run {run['at']}, {result['seconds_to_play']} seconds.")
    return "\n\n".join(parts) + "\n"
