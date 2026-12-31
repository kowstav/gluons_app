"""Read models for tasks, runs and evidence. REST and MCP share these."""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select, tuple_
from sqlalchemy.orm import Session

from gluons import audit, events
from gluons.archetypes import storefront
from gluons.authz import Principal, Role
from gluons.core import conflict, not_found, utcnow
from gluons.db.models import (
    ActionReceipt,
    Approval,
    Automation,
    Incident,
    LaunchPlan,
    Notification,
    Run,
    RunEvent,
    StepRun,
)
from gluons.db.session import tenant_tx
from gluons.runtime.lifecycle import TRIAL_HANDOFF_SOURCE


def _environments(session: Session, run_ids: list[str]) -> dict[str, str]:
    """Where each task's writes went. Production wins, so a real write is never described as practice."""
    found: dict[str, str] = {}
    for run_id, environment in session.execute(select(ActionReceipt.run_id, ActionReceipt.environment).where(ActionReceipt.run_id.in_(run_ids)).distinct()):
        if found.get(run_id) != "production":
            found[run_id] = environment
    return found


def serialize_run(run: Run, environment: str | None = None) -> dict[str, Any]:
    return {
        "id": run.id,
        "automation_id": run.automation_id,
        "skill_id": run.skill_id,
        "mode": run.mode,
        "environment": environment,
        "status": run.status,
        "source": run.source,
        "source_event_id": run.source_event_id,
        "source_trial_run_id": run.state.get("source_trial_run_id") if run.source == TRIAL_HANDOFF_SOURCE else None,
        "cursor": run.cursor,
        "outcome": run.outcome,
        "error": run.error,
        "cost_usd": str(run.cost_usd),
        "created_at": run.created_at.isoformat(),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "version": run.version,
    }


def serialize_receipt(r: ActionReceipt) -> dict[str, Any]:
    return {
        "id": r.id,
        "action": r.action,
        "mode": r.mode,
        "environment": r.environment,
        "provider": r.provider,
        "status": r.status,
        "verified": r.verified,
        "verified_at": r.verified_at.isoformat() if r.verified_at else None,
        "provider_object_id": r.provider_object_id,
        "provider_request_id": r.provider_request_id,
        "readback": r.readback,
        "warnings": r.warnings,
        "irreversible": r.irreversible,
        "amount_minor": r.amount_minor,
        "approval_id": r.approval_id,
        "cost_usd": str(r.cost_usd) if r.cost_usd is not None else None,
        "latency_ms": r.latency_ms,
        "attempts": r.attempts,
        "created_at": r.created_at.isoformat(),
    }


def list_runs(principal: Principal, automation_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        query = select(Run).order_by(Run.created_at.desc()).limit(limit)
        if automation_id:
            query = query.where(Run.automation_id == automation_id)
        runs = session.execute(query).scalars().all()
        places = _environments(session, [r.id for r in runs])
        return [serialize_run(r, places.get(r.id)) for r in runs]


def get_run(principal: Principal, run_id: str, *, details: bool = True) -> dict[str, Any]:
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        run = session.get(Run, run_id)
        if run is None:
            raise not_found("Run")
        place = _environments(session, [run_id]).get(run_id)
        if not details:
            return serialize_run(run, place)
        steps = session.execute(select(StepRun).where(StepRun.run_id == run_id).order_by(StepRun.started_at)).scalars()
        events = session.execute(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)).scalars()
        receipts = session.execute(select(ActionReceipt).where(ActionReceipt.run_id == run_id)).scalars()
        return {
            **serialize_run(run, place),
            "steps": [
                {
                    "node_id": s.node_id,
                    "primitive": s.primitive,
                    "status": s.status,
                    "attempts": s.attempts,
                    "error": s.error,
                    "output": s.output,
                    "model_identifier": s.model_identifier,
                }
                for s in steps
            ],
            "events": [
                {"seq": e.seq, "type": e.event_type, "engine": e.engine, "data": e.data, "at": e.created_at.isoformat()}
                for e in events
            ],
            "receipts": [serialize_receipt(r) for r in receipts],
        }


def task_status(principal: Principal, automation_id: str) -> dict[str, Any]:
    """One view of a task, identical from the web app and from any assistant."""
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            raise not_found("Task")
        runs = session.execute(select(Run).where(Run.automation_id == automation_id)).scalars().all()
        counts: dict[str, int] = {}
        for run in runs:
            counts[run.status] = counts.get(run.status, 0) + 1
        pending = session.execute(
            select(Approval).where(Approval.automation_id == automation_id, Approval.status == "pending")
        ).scalars().all()
        from gluons.runtime.lifecycle import serialize

        return {
            **serialize(automation),
            "run_counts": counts,
            "pending_approvals": [{"id": a.id, "title": a.title, "risk_tier": a.risk_tier} for a in pending],
        }


def evidence(principal: Principal, automation_id: str) -> dict[str, Any]:
    """Every receipt with its environment label. Nothing here is summarised by a model."""
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            raise not_found("Task")
        receipts = session.execute(
            select(ActionReceipt)
            .where(ActionReceipt.automation_id == automation_id)
            .order_by(ActionReceipt.created_at.desc())
        ).scalars().all()
        verified = [r for r in receipts if r.verified]
        return {
            "task_id": automation_id,
            "receipts": [serialize_receipt(r) for r in receipts],
            "verified_count": len(verified),
            "previews": sum(1 for r in receipts if r.status == "preview"),
            "environments": sorted({r.environment for r in verified}),
        }


def list_incidents(principal: Principal, *, status: str | None = "open") -> list[dict[str, Any]]:
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        query = select(Incident).order_by(Incident.created_at.desc()).limit(100)
        if status:
            query = query.where(Incident.status == status)
        return [
            {
                "id": i.id,
                "kind": i.kind,
                "severity": i.severity,
                "run_id": i.run_id,
                "automation_id": i.automation_id,
                "summary": i.summary,
                "diagnosis": i.diagnosis,
                "status": i.status,
                "created_at": i.created_at.isoformat(),
            }
            for i in session.execute(query).scalars()
        ]


def _visible_notifications(principal: Principal):
    query = select(Notification)
    if principal.role != Role.OWNER:
        query = query.where(or_(Notification.recipient_role.is_(None), Notification.recipient_role == principal.role))
    return query


def list_notifications(principal: Principal, *, unread_only: bool = False) -> list[dict[str, Any]]:
    return notification_page(principal, unread_only=unread_only)["notifications"]


def notification_page(principal: Principal, *, unread_only: bool = False, before: str | None = None) -> dict[str, Any]:
    """Page by the last visible record so inserts cannot shift the next page."""
    principal.require("org:read")
    limit = 100
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        visible = _visible_notifications(principal)
        query = visible.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit + 1)
        if before is not None:
            last = session.scalar(visible.where(Notification.id == before))
            if last is None:
                raise not_found("Notification")
            query = query.where(tuple_(Notification.created_at, Notification.id) < (last.created_at, last.id))
        if unread_only:
            query = query.where(Notification.read_at.is_(None))
        rows = session.scalars(query).all()
        return {"next_cursor": rows[limit - 1].id if len(rows) > limit else None, "notifications": [
            {
                "id": n.id,
                "kind": n.kind,
                "severity": n.severity,
                "title": n.title,
                "body": n.body,
                "link": n.link,
                "read": n.read_at is not None,
                "recipient_role": n.recipient_role,
                "acknowledged": n.acknowledged_at is not None,
                "escalated": n.escalated_at is not None,
                "email": events.email_state(n),
                "sample": bool(n.facts.get("sample")),
                "designs": n.facts.get("designs", []),
                "choices": [{"id": c["id"], "label": c["label"]} for c in n.facts.get("choices", [])],
                "outcome": next((c["done"] for c in n.facts.get("choices", []) if c["id"] == n.chosen), None),
                "created_at": n.created_at.isoformat(),
            }
            for n in rows[:limit]
        ]}


def mark_notification_read(principal: Principal, notification_id: str) -> dict[str, str]:
    principal.require("org:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.scalar(_visible_notifications(principal).where(Notification.id == notification_id))
        if row is None:
            raise not_found("Notification")
        row.read_at = utcnow()
    return {"status": "read"}


def acknowledge_notification(principal: Principal, notification_id: str) -> dict[str, Any]:
    principal.require("alerts:acknowledge")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.scalar(_visible_notifications(principal).where(
            Notification.id == notification_id, Notification.severity == "action",
        ).with_for_update())
        if row is None:
            raise not_found("Notification")
        if row.acknowledged_at is None:
            row.acknowledged_at = utcnow()
            row.acknowledged_by = principal.user_id
            audit.record(session, tenant_id=principal.tenant_id, category="run",
                         event_type="notification.acknowledged", actor=principal,
                         resource_type="notification", resource_id=row.id)
        return {"id": row.id, "acknowledged_at": row.acknowledged_at.isoformat()}


def choose_notification_option(principal: Principal, notification_id: str, choice_id: str) -> dict[str, Any]:
    """Record the owner's answer to a post that offered choices, and apply what that answer changes in their plan.

    A choice can only change a draft. Anything a provider would see still goes through the gateway and an approval.
    """
    principal.require("alerts:acknowledge")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.scalar(_visible_notifications(principal).where(Notification.id == notification_id).with_for_update())
        choice = next((c for c in row.facts.get("choices", []) if c["id"] == choice_id), None) if row is not None else None
        if row is None or choice is None:
            raise not_found("Choice")
        if row.chosen == choice_id:
            return {"id": row.id, "chosen": row.chosen, "outcome": choice["done"]}
        if row.chosen is not None or row.acknowledged_at is not None:
            raise conflict("This was already decided.")
        if price := choice.get("sets_price"):
            principal.require("launch:write")
            plan = session.scalar(select(LaunchPlan).where(LaunchPlan.id == price["launch_plan_id"]).with_for_update())
            if plan is None or plan.stage == "CANCELLED" or plan.branch_status == "CANCELLED":
                raise conflict("The plan this was about is no longer open.")
            storefront.set_price(plan, price["product"], price["amount"])
            plan.version += 1
            plan.updated_at = utcnow()
        row.chosen = choice_id
        row.acknowledged_at = row.read_at = utcnow()
        row.acknowledged_by = principal.user_id
        audit.record(session, tenant_id=principal.tenant_id, category="run", event_type="notification.chosen", actor=principal,
                     resource_type="notification", resource_id=row.id, data={"choice": choice_id, "sets_price": choice.get("sets_price")})
        return {"id": row.id, "chosen": row.chosen, "outcome": choice["done"]}
