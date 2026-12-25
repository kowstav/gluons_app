"""What a supervised pilot actually did, counted from the database.

Each event appears once, under the outcome the records show. Whether an outcome was *right* is a person's
judgement, so the report never fills that in: an event nobody judged keeps the gate open. The report also
names its evidence, and a run against a simulator can never pass as a live pilot.
"""
from __future__ import annotations

import statistics
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from gluons import audit
from gluons.authz import Principal
from gluons.core import GluonsError, forbidden, not_found, utcnow, validation_failed
from gluons.db.models import (
    ActionReceipt,
    Approval,
    ApprovalDecision,
    AuditEvent,
    Automation,
    ChannelMessage,
    Incident,
    Organization,
    Run,
    UsageEvent,
)
from gluons.db.session import tenant_tx

GATE = {"events": 50, "days": 7, "correct_share": Decimal("0.95")}
VERDICT, SUPPORT = "canary.event_judged", "canary.support_recorded"
OUTCOMES = ("autonomous", "approved", "corrected", "exception", "duplicate", "unreadable", "failed", "unresolved", "waiting")
SETTLED_BADLY = ("failed", "unresolved", "waiting")
WROTE = ("succeeded", "mismatch", "uncertain", "pending", "closed_unverified")


def _outcome(run: Run, receipts: list[ActionReceipt], approvals: list[Approval]) -> str:
    reviews = [a for a in approvals if a.kind == "review"]
    if run.status == "reconciliation_required" or any(r.status in ("mismatch", "uncertain", "closed_unverified") for r in receipts):
        return "unresolved"
    if any(r.status == "succeeded" and r.verified for r in receipts) and run.status == "completed":
        if any((a.resolution or {}).get("lines") for a in reviews if a.status == "approved"):
            return "corrected"
        return "approved" if any(r.approval_id for r in receipts) else "autonomous"
    if run.state.get("duplicate_of"):
        return "duplicate"
    if reviews or run.outcome.get("outcome") == "escalated_to_human":
        return "exception"  # A person was asked. An expired or refused review still reached them.
    if run.status in ("failed", "cancelled"):
        return "failed"
    return "waiting"


def _minutes(values: list[timedelta]) -> dict[str, Any] | None:
    if not values:
        return None
    minutes = sorted(round(v.total_seconds() / 60, 1) for v in values)
    return {"events": len(minutes), "median": statistics.median(minutes), "p95": minutes[max(0, -(-95 * len(minutes) // 100) - 1)], "longest": minutes[-1]}


def report(principal: Principal, automation_id: str, *, since: datetime, until: datetime | None = None) -> dict[str, Any]:
    """Counts one automation over a period, with every numerator beside its denominator."""
    principal.require("reports:read")
    end = until or utcnow()
    if since.tzinfo is None or end.tzinfo is None or since >= end:
        raise validation_failed("Give a start before the end, both with a time zone.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            raise not_found("Automation")
        zone = ZoneInfo(session.execute(select(Organization.timezone).where(Organization.id == principal.tenant_id)).scalar_one())
        runs = list(session.scalars(select(Run).where(Run.automation_id == automation_id, Run.created_at >= since, Run.created_at < end,
                                                      Run.mode.in_(("supervised", "live"))).order_by(Run.created_at)))
        ids = [run.id for run in runs]
        receipts = _by_run(session.scalars(select(ActionReceipt).where(ActionReceipt.run_id.in_(ids), ActionReceipt.status != "preview")))
        approvals = _by_run(session.scalars(select(Approval).where(Approval.run_id.in_(ids)).order_by(Approval.created_at)))
        decisions = dict(session.execute(select(ApprovalDecision.approval_id, func.min(ApprovalDecision.decided_at)).group_by(ApprovalDecision.approval_id)).all())
        connection = (automation.config.get("connections") or {}).get("email")
        held = [] if connection is None else list(session.scalars(select(ChannelMessage).where(
            ChannelMessage.channel == "email", ChannelMessage.external_message_id.startswith(f"{connection}:", autoescape=True),
            ChannelMessage.created_at >= since, ChannelMessage.created_at < end,
            ChannelMessage.metadata_json["attachment_review_required"].as_boolean().is_(True))))
        verdicts = _latest(session, VERDICT, [*ids, *(m.id for m in held)])
        support = [row.data for row in session.scalars(select(AuditEvent).where(
            AuditEvent.event_type == SUPPORT, AuditEvent.resource_id == automation_id, AuditEvent.created_at >= since, AuditEvent.created_at < end))]
        costs = session.execute(select(UsageEvent.cost_basis, func.sum(UsageEvent.cost_usd)).where(
            UsageEvent.automation_id == automation_id, UsageEvent.occurred_at >= since, UsageEvent.occurred_at < end).group_by(UsageEvent.cost_basis)).all()
        incidents = session.execute(select(Incident.kind, Incident.status, func.count()).where(
            Incident.created_at >= since, Incident.created_at < end, (Incident.automation_id == automation_id) | Incident.run_id.in_(ids))
            .group_by(Incident.kind, Incident.status)).all()

    events = [{"id": run.id, "at": run.created_at, "outcome": _outcome(run, receipts.get(run.id, []), approvals.get(run.id, [])),
               "message": run.input.get("text"), "result": run.state.get("order_summary"),
               "record": next((r.provider_object_id for r in receipts.get(run.id, []) if r.provider_object_id), None)} for run in runs]
    events += [{"id": message.id, "at": message.created_at, "outcome": "unreadable", "message": message.body,
                "result": "Held for a person, because of an attachment", "record": None} for message in held]
    for event in events:
        event["verdict"] = verdicts.get(event["id"])
    total = len(events)
    outcomes = Counter(event["outcome"] for event in events)
    judged = [event for event in events if event["verdict"]]
    correct = [event for event in judged if event["verdict"] == "correct" and event["outcome"] not in SETTLED_BADLY]
    writes = [r for rows in receipts.values() for r in rows if r.status in WROTE]
    days = sorted({event["at"].astimezone(zone).date() for event in events})
    environments = sorted({r.environment for r in writes})
    evidence = "live" if environments == ["live"] else "none" if not environments else "simulated or sandbox"
    safety = {
        "writes_without_policy": sum(1 for r in writes if not r.policy_id),
        "supervised_writes_without_approval": sum(1 for r in writes if r.mode == "supervised" and not r.approval_id),
        "repeated_records": _repeated(writes),
    }
    share = Decimal(len(correct)) / total if total else None
    misses = _misses(total, days, judged, share, outcomes, safety, evidence)
    waits = [(event, run) for event, run in zip(events, runs, strict=False)]
    return {
        "automation_id": automation_id, "since": since.isoformat(), "until": end.isoformat(), "basis": "measured_database_records",
        "evidence": evidence, "environments": environments,
        "events": total, "days_with_events": len(days), "first_day": days[0].isoformat() if days else None, "last_day": days[-1].isoformat() if days else None,
        "outcomes": {name: outcomes.get(name, 0) for name in OUTCOMES},
        "judged": {"count": len(judged), "of": total}, "correct": {"count": len(correct), "of": total, "share": str(round(share, 4)) if share is not None else None},
        "receipts": {"confirmed_by_readback": sum(1 for r in writes if r.verified), "of": len(writes)},
        "safety": safety,
        "minutes_to_first_question": _minutes([min(a.created_at for a in approvals[run.id]) - event["at"] for event, run in waits if approvals.get(run.id)]),
        "minutes_to_confirmed_record": _minutes([min(r.verified_at for r in receipts[run.id] if r.verified_at) - event["at"]
                                                 for event, run in waits if any(r.verified_at for r in receipts.get(run.id, []))]),
        "minutes_people_took_to_decide": _minutes([decisions[a.id] - a.created_at for rows in approvals.values() for a in rows if a.id in decisions]),
        "support_minutes": {"recorded": sum(int(row["minutes"]) for row in support), "entries": len(support)},
        "costs_usd_by_basis": {basis: str(amount) for basis, amount in costs},
        "incidents": [{"kind": kind, "status": status, "count": count} for kind, status, count in incidents],
        "gate": {"passed": not misses, "misses": misses, "requires": {**GATE, "correct_share": str(GATE["correct_share"])}},
        # Newest first. Only someone who can judge an event sees what the customer wrote.
        "recent_events": [{"id": e["id"], "at": e["at"].isoformat(), "outcome": e["outcome"], "verdict": e["verdict"],
                           **({"message": str(e["message"] or "")[:1000], "result": e["result"], "record": e["record"]}
                              if principal.can("approvals:decide") else {})}
                          for e in sorted(events, key=lambda e: e["at"], reverse=True)[:200]],
        "not_judged": [event["id"] for event in events if not event["verdict"]][:200],
    }


def _by_run(rows: Any) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {}
    for row in rows:
        grouped.setdefault(row.run_id, []).append(row)
    return grouped


def _latest(session: Any, event_type: str, ids: list[str]) -> dict[str, str]:
    """Verdicts live in the audit trail, so a changed mind adds a line and never rewrites one."""
    rows = session.execute(select(AuditEvent.resource_id, AuditEvent.decision).where(
        AuditEvent.event_type == event_type, AuditEvent.resource_id.in_(ids)).order_by(AuditEvent.seq)).all()
    return {resource: decision for resource, decision in rows}


def _repeated(writes: list[ActionReceipt]) -> int:
    records = Counter((r.action, r.connection_id, r.provider_object_id) for r in writes if r.provider_object_id)
    return sum(count - 1 for count in records.values())


def _misses(total: int, days: list[Any], judged: list[Any], share: Decimal | None, outcomes: Counter, safety: dict[str, int], evidence: str) -> list[str]:
    span = (days[-1] - days[0]).days + 1 if days else 0
    misses = []
    if evidence != "live":
        misses.append("The records are not from live accounts, so this rehearses the gate and cannot pass it.")
    if total < GATE["events"]:
        misses.append(f"{total} of at least {GATE['events']} events.")
    if span < GATE["days"]:
        misses.append(f"{span} of at least {GATE['days']} days.")
    if len(judged) < total:
        misses.append(f"{total - len(judged)} events have not been judged by a person.")
    if share is not None and share < GATE["correct_share"]:
        misses.append(f"{share:.1%} judged correct, below {GATE['correct_share']:.0%}.")
    unsettled = outcomes["unresolved"] + outcomes["waiting"]
    if unsettled:
        misses.append(f"{unsettled} events are not settled.")
    misses += [f"{count} {name.replace('_', ' ')}." for name, count in safety.items() if count]
    return misses


def judge(principal: Principal, event_id: str, verdict: str, note: str) -> dict[str, str]:
    """A person who can see the original message says whether Gluons did the right thing with it."""
    _reviewer(principal)
    if verdict not in ("correct", "wrong"):
        raise validation_failed("Judge the event as correct or wrong.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        kind = "run" if session.get(Run, event_id) is not None else "channel_message" if session.get(ChannelMessage, event_id) is not None else None
        if kind is None:
            raise not_found("Event")
        audit.record(session, tenant_id=principal.tenant_id, category="run", event_type=VERDICT, actor=principal, resource_type=kind,
                     resource_id=event_id, decision=verdict, data={"note": note})
    return {"event_id": event_id, "verdict": verdict}


def record_support(principal: Principal, automation_id: str, minutes: int, note: str) -> dict[str, Any]:
    _reviewer(principal)
    if not 1 <= minutes <= 1440:
        raise validation_failed("Record between 1 and 1,440 minutes.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        if session.get(Automation, automation_id) is None:
            raise not_found("Automation")
        audit.record(session, tenant_id=principal.tenant_id, category="run", event_type=SUPPORT, actor=principal, resource_type="automation",
                     resource_id=automation_id, data={"minutes": minutes, "note": note})
    return {"automation_id": automation_id, "minutes": minutes}


def _reviewer(principal: Principal) -> None:
    if principal.kind != "user" or not principal.session_id:
        raise GluonsError("OWNER_WEB_REQUIRED", "A person records this in Gluons Web.", status=403)
    if not principal.can("approvals:decide"):
        raise forbidden("Only someone who can approve work can judge it.")
