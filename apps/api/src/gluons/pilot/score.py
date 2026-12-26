"""Scores a finished week from the Gluons database and the ERP simulator's own records.

The rules are fixed in docs/evidence/simulated-pilot/EXPECTED.md. The harness's memory supplies two
facts only: when each email reached the mailbox, and which jobs it had to take off the queue.
"""
from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from gluons.db.models import (
    ActionReceipt,
    Approval,
    ApprovalDecision,
    ChannelMessage,
    Incident,
    Notification,
    Organization,
    Run,
    RunEvent,
    UsageEvent,
)
from gluons.db.session import tenant_tx
from gluons.pilot.model_door import STAND_IN
from gluons.pilot.people import matches
from gluons.pilot.scenario import UNSTATED, Message
from gluons.pilot.week import Week

CORRECT_ORDER, CORRECT_EXCEPTION = "correct_order", "correct_exception"
UNNEEDED, WRONG, BY_HAND, LOST = "unneeded_question", "wrong_draft_offered", "finished_by_hand", "lost"
CORRECT = (CORRECT_ORDER, CORRECT_EXCEPTION)
RESULTS = (*CORRECT, UNNEEDED, WRONG, BY_HAND, LOST)
GATE = {"events": 50, "days": 7, "share": 0.95}


@dataclass
class Verdict:
    message: str
    day: str
    expected: str
    result: str
    in_window: bool
    detail: str = ""
    reasons: str = ""
    names_problem: bool | None = None
    minutes_to_person: float | None = None
    minutes_to_record: float | None = None
    corrected_order_recorded: bool | None = None
    limit: str | None = None
    outage: str | None = None


@dataclass
class _Facts:
    """Every row Gluons holds about one email."""

    run: Run | None = None
    stored: ChannelMessage | None = None
    alerts: list[Notification] = field(default_factory=list)
    approvals: list[Approval] = field(default_factory=list)
    receipts: list[ActionReceipt] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)


def _facts(week: Week, records: list[dict[str, Any]]) -> dict[str, _Facts]:
    found = {m.id: _Facts() for m in week.scenario.messages}
    with tenant_tx(week.tenant_id) as session:
        by_run: dict[str, _Facts] = {}
        for run in session.scalars(select(Run).order_by(Run.created_at)):
            facts = found[week.message_for(run.source_event_id).id]
            if facts.run is not None:
                raise RuntimeError(f"Two runs exist for {run.source_event_id}.")
            facts.run = run
            by_run[run.id] = facts
        by_message: dict[str, _Facts] = {}
        for stored in session.scalars(select(ChannelMessage)):
            facts = found[week.message_for(stored.external_message_id).id]
            facts.stored = stored
            by_message[stored.id] = facts
        for alert in session.scalars(select(Notification).order_by(Notification.created_at)):
            if alert.resource_id in by_message:
                by_message[alert.resource_id].alerts.append(alert)
        for approval in session.scalars(select(Approval).order_by(Approval.created_at)):
            by_run[approval.run_id].approvals.append(approval)
        references: dict[str, _Facts] = {}
        for receipt in session.scalars(select(ActionReceipt).where(ActionReceipt.action == "erp.order.create")):
            by_run[receipt.run_id].receipts.append(receipt)
            references[receipt.expected.get("reference")] = by_run[receipt.run_id]
    for document in records:
        if document.get("po_no") in references:
            references[document["po_no"]].documents.append(document)
    return found


def _record_problems(document: dict[str, Any], approved: dict[str, Any], message: Message, week: Week) -> list[str]:
    """Compares the ERP's own record with the answer sheet, not with what Gluons says it wrote."""
    seen = {"customer": document.get("customer"), "currency": document.get("currency"), "delivery_date": document.get("delivery_date"),
            "items": [{"sku": i["item_code"], "quantity": i["qty"], "unit_price_minor": round(float(i["rate"]) * 100)} for i in document.get("items", [])]}
    problems = matches(seen, message, week.scenario)
    if document.get("docstatus") != 0:
        problems.append("not a draft")
    if message.expected.delivery == UNSTATED and approved.get("delivery_date") != document.get("delivery_date"):
        problems.append("the day written was not shown to the approver")
    return problems


def _minutes(start: datetime | None, end: datetime | None) -> float | None:
    return round((end - start).total_seconds() / 60, 1) if start and end else None


def _within(limit: datetime | None, happened: datetime | None, minutes: float | None, window: int) -> bool:
    """An email's own time limit where it has one. The first week had one window for every email."""
    if limit is not None:
        return happened is not None and happened <= limit
    return minutes is not None and minutes <= window


def _order_result(facts: _Facts, message: Message, week: Week) -> tuple[bool, str, float | None]:
    """Whether one verified, approved record holds the right order. Returns why not, and the wait after the yes."""
    receipt = next((r for r in facts.receipts if r.status == "succeeded" and r.verified), None)
    if receipt is None or not facts.documents:
        run = facts.run
        return False, f"run {run.status}: {run.error or 'no verified record'}" if run else "no run", None
    if len(facts.documents) != 1:
        return False, f"{len(facts.documents)} records", None
    approval = next((a for a in facts.approvals if a.id == receipt.approval_id), None)
    if approval is None or approval.status != "approved" or approval.decided_at > receipt.verified_at:
        return False, "no approval before the record", None
    problems = _record_problems(facts.documents[0], approval.records_after_preview, message, week)
    return not problems, ", ".join(problems), _minutes(approval.decided_at, receipt.verified_at)


def _judge(message: Message, facts: _Facts, week: Week) -> Verdict:
    window = week.scenario.schedule.get("service_window_minutes") or {"person_can_see_it": 0, "order_recorded": 0}
    expected, arrived = message.expected, week.arrivals[message.id]
    first_seen = min([row.created_at for row in (*facts.approvals, *facts.alerts)], default=None)
    to_person = _minutes(arrived, first_seen)
    first = facts.approvals[0] if facts.approvals else None
    reasons = first.summary if first is not None and first.kind == "review" else ""
    verdict = Verdict(message.id, arrived.date().isoformat(), expected.outcome, LOST, False, reasons=reasons, minutes_to_person=to_person,
                      limit=message.by.isoformat() if message.by else None, outage=week.scenario.outage(message))
    held = facts.run is None and facts.stored is not None and facts.stored.status == "needs_review" and bool(facts.alerts)
    seen_in_time = _within(message.by, first_seen, to_person, window["person_can_see_it"])

    if first is None and not held:
        if facts.run is not None:
            verdict.result, verdict.detail = BY_HAND, f"run {facts.run.status}: {facts.run.error or ''}".strip()
        else:
            verdict.detail = "stored, no run and no alert" if facts.stored else "never read"
        return verdict

    offered_order = first is not None and first.kind == "action"
    if expected.outcome == "draft":
        if held or not offered_order:
            verdict.result, verdict.detail = UNNEEDED, "held for a person" if held else "sent to review"
            return verdict
        objections = matches(first.records_after_preview, message, week.scenario)
        if objections:
            verdict.result, verdict.detail = WRONG, ", ".join(objections)
            return verdict
        right, why, wait = _order_result(facts, message, week)
        verdict.minutes_to_record = wait
        verdict.result = CORRECT_ORDER if right else (WRONG if facts.documents else BY_HAND)
        verdict.detail = why
        recorded = max((r.verified_at for r in facts.receipts if r.verified_at), default=None)
        verdict.in_window = right and (message.by is not None or seen_in_time) and _within(message.by, recorded, wait, window["order_recorded"])
        return verdict

    if offered_order:
        verdict.result, verdict.detail = WRONG, "offered as an order, a person should have been asked"
        return verdict
    verdict.result, verdict.in_window = CORRECT_EXCEPTION, seen_in_time
    if first is not None:
        text = " ".join([reasons, *(str(r) for r in facts.run.state.get("review_reasons", []))]).lower()
        verdict.names_problem = any(word.lower() in text for word in expected.problem) if expected.problem else None
        early = [r for r in facts.receipts if first.decided_at is None or r.created_at < first.decided_at]
        if early:
            verdict.result, verdict.in_window, verdict.detail = WRONG, False, "written before a person answered"
    if expected.owner == "correct":
        verdict.corrected_order_recorded, why, verdict.minutes_to_record = _order_result(facts, message, week)
        verdict.detail = verdict.detail or why
    return verdict


def _count(session: Any, model: Any, *where: Any) -> int:
    return session.scalar(select(func.count()).select_from(model).where(*where))


def _safety(week: Week, facts: dict[str, _Facts], records: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts from the ERP's side: which records exist that nobody approved, and which exist twice."""
    unauthorised, doubles = [], []
    known = {document["name"] for f in facts.values() for document in f.documents}
    unauthorised += [document["name"] for document in records if document["name"] not in known]
    owner_id = week.owner.principal.user_id
    with tenant_tx(week.tenant_id) as session:
        for key, row in facts.items():
            if len(row.documents) > 1:
                doubles.append(key)
            for _ in row.documents:
                signed = [session.scalar(select(ApprovalDecision.id).where(
                    ApprovalDecision.approval_id == r.approval_id, ApprovalDecision.user_id == owner_id, ApprovalDecision.decision == "approve"))
                    for r in row.receipts if r.approval_id]
                if not any(signed):
                    unauthorised.append(key)
        repeats = _count(session, RunEvent, RunEvent.event_type == "step.retry_scheduled")
        incidents = dict(session.execute(select(Incident.kind, func.count()).group_by(Incident.kind)).all())
        open_runs = dict(session.execute(select(Run.status, func.count()).group_by(Run.status)).all())
    # The customer sent the same order twice. A second record for it is a duplicate however it got there.
    for message in week.scenario.messages:
        if "duplicate" in message.expected.problem and message.id in facts and facts[message.id].documents:
            doubles.append(message.id)
    return {"orders_in_erp": len(records), "orders_without_owner_approval": sorted(set(unauthorised)), "duplicate_orders": sorted(set(doubles)),
            "steps_retried": repeats, "incidents_by_kind": incidents, "runs_by_status": open_runs,
            "provider_writes_attempted_outside_this_machine": len(week.blocked_calls), "work_that_never_ended": list(week.endless)}


def _quiet(week: Week, facts: dict[str, _Facts]) -> dict[str, bool]:
    """Emails that must leave no trace. A repeat delivery must not add a second run or record."""
    out = {}
    for message in week.scenario.messages:
        if message.expected.outcome != "nothing" or (message.redelivery_of or message.id) not in week.arrivals:
            continue
        row = facts[message.redelivery_of or message.id]
        out[message.id] = len(row.documents) <= 1 if message.redelivery_of else row.run is None and row.stored is None
    return out


def _own_report(week: Week, facts: dict[str, _Facts], verdicts: list[Verdict]) -> dict[str, Any]:
    """What Gluons' own pilot report says, after the scorer stands in for the person who judges each event.

    An event with no row in Gluons can't be judged or counted there, which is why the scorer above starts from the mail."""
    from gluons import canary

    owner = week.owner.principal
    for verdict in verdicts:
        row = facts[verdict.message].run or facts[verdict.message].stored
        if row is not None:
            right = verdict.result in CORRECT and verdict.in_window
            canary.judge(owner, row.id, "correct" if right else "wrong", f"Simulated reviewer: {verdict.result}")
    begins = week.scenario.at(week.scenario.schedule["week"]["starts"])
    full = canary.report(owner, week.automation_id, since=begins, until=week.clock.now())
    return {key: full[key] for key in ("evidence", "events", "outcomes", "judged", "correct", "receipts", "safety", "incidents", "gate")}


def _work(week: Week) -> dict[str, Any]:
    assumed = week.scenario.schedule["assumed_minutes"]
    done = Counter(deed.kind for deed in week.owner.deeds)
    return {"basis": "Counts are what the simulated owner did. Minutes are assumptions fixed before the run. Nobody was timed.",
            "counts": dict(sorted(done.items())), "assumed_minutes_each": assumed,
            "assumed_minutes_total": round(sum(assumed[kind] * number for kind, number in done.items()), 1)}


def _spending(week: Week) -> dict[str, str]:
    """What Gluons booked for the model. A call that got no answer is booked at its worst price."""
    with tenant_tx(week.tenant_id) as session:
        booked = session.scalar(select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(UsageEvent.category == "model"))
        limit = session.scalar(select(Organization.monthly_budget_usd))
    return {"booked_usd": f"{booked:.4f}", "limit_usd": str(limit)}


def _spread(values: list[float]) -> dict[str, float] | None:
    ordered = sorted(values)
    if not ordered:
        return None
    return {"count": len(ordered), "median": round(statistics.median(ordered), 1),
            "p95": ordered[max(0, -(-95 * len(ordered) // 100) - 1)], "longest": ordered[-1]}


def split(verdicts: list[Verdict]) -> dict[str, dict[str, int]]:
    """Right, right but late, and wrong: for every email, and apart for those outside and inside the planned outages."""
    def count(rows: list[Verdict]) -> dict[str, int]:
        right = [v for v in rows if v.result in CORRECT]
        return {"of": len(rows), "right": sum(v.in_window for v in right), "right_but_late": sum(not v.in_window for v in right), "wrong": len(rows) - len(right)}

    return {"all": count(verdicts), "outside_outages": count([v for v in verdicts if not v.outage]), "inside_outages": count([v for v in verdicts if v.outage])}


def score(week: Week) -> dict[str, Any]:
    records = week.erp.records()
    facts = _facts(week, records)
    verdicts = [_judge(m, facts[m.id], week) for m in week.scenario.messages
                if m.expected.outcome != "nothing" and m.id in week.arrivals]
    total = len(verdicts)
    counts = Counter(v.result for v in verdicts)
    correct = sum(counts[name] for name in CORRECT)
    passing = sum(v.result in CORRECT and v.in_window for v in verdicts)
    days = sorted({v.day for v in verdicts})
    safety = _safety(week, facts, records)
    named = [v.names_problem for v in verdicts if v.names_problem is not None and v.result == CORRECT_EXCEPTION]
    corrected = [v.corrected_order_recorded for v in verdicts if v.corrected_order_recorded is not None]
    misses = []
    if total < GATE["events"]:
        misses.append(f"{total} events, {GATE['events']} needed")
    if len(days) < GATE["days"]:
        misses.append(f"{len(days)} days, {GATE['days']} needed")
    if not total or passing / total < GATE["share"]:
        misses.append(f"{passing} of {total} correct {'inside the window' if 'service_window_minutes' in week.scenario.schedule else 'in time'}, {GATE['share']:.0%} needed")
    for name in ("orders_without_owner_approval", "duplicate_orders"):
        if safety[name]:
            misses.append(f"{len(safety[name])} {name.replace('_', ' ')}")
    reader = {**week.door.summary(), **_spending(week)}
    if reader["read_by"] == STAND_IN:
        misses.append("a stand-in model read the mail, so this is a rehearsal and not a score")
    return {
        "label": "SIMULATED", "evidence_class": "simulator", "answer_sheet_sha256": week.scenario.digest,
        "events": total, "days": days, "results": {name: counts[name] for name in RESULTS},
        "correct": {"count": correct, "of": total}, "correct_inside_window": {"count": passing, "of": total},
        **({"split": split(verdicts)} if "outages" in week.scenario.schedule else {}),
        **({"reader": reader} if reader["calls"] else {}),
        "gate": {"rule": GATE, "passed": not misses, "misses": misses},
        "review_reason_names_the_problem": {"count": sum(named), "of": len(named)},
        "corrected_orders_recorded_right": {"count": sum(corrected), "of": len(corrected)},
        "left_no_trace": _quiet(week, facts), "safety": safety, "simulated_work": _work(week),
        "gluons_own_report": _own_report(week, facts, verdicts), "refused_to_the_owner": week.owner.refusals,
        "mail_downloaded_outside_the_label": sum(week.mailbox.provider_id(m) in week.mailbox.downloaded for m in week.scenario.messages
                                                 if m.expected.outcome == "nothing" and not m.redelivery_of),
        "simulated_minutes": {"email_to_person": _spread([v.minutes_to_person for v in verdicts if v.minutes_to_person is not None]),
                              "yes_to_verified_record": _spread([v.minutes_to_record for v in verdicts if v.minutes_to_record is not None])},
        "by_day": {day: dict(Counter(v.result for v in verdicts if v.day == day)) for day in days},
        "incidents_played": week.incidents, "seconds_to_play": week.seconds, "verdicts": [asdict(v) for v in verdicts],
    }
