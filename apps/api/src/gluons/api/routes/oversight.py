"""Approvals, audit, incidents, notifications and spending."""
from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gluons import approvals, audit, billing, recovery, tasks
from gluons import orders as order_records
from gluons.api.deps import PrincipalDep
from gluons.core import not_found, utcnow
from gluons.db.models import ActionReceipt, Approval, ApprovalDecision, AuditEvent, ChannelMessage, Incident, Order
from gluons.db.session import tenant_tx

router = APIRouter(prefix="/v1", tags=["oversight"])


class CorrectedLine(BaseModel):
    item_text: str = Field(min_length=1, max_length=300)
    quantity: int = Field(ge=1, le=1_000_000)
    unit: str | None = Field(default=None, min_length=1, max_length=40)
    raw: str | None = Field(default=None, max_length=1000)


class ReviewAnswer(BaseModel):
    """What a reviewer corrected. Skills may read other keys, so those pass through."""
    model_config = ConfigDict(extra="allow")
    lines: list[CorrectedLine] | None = Field(default=None, min_length=1, max_length=200)
    delivery_date: date | None = None


class Decide(BaseModel):
    decision: Literal["approve", "deny"]
    reason: str | None = Field(default=None, max_length=2000)
    resolution: ReviewAnswer | None = None
    expected_version: int | None = None


class ResolveIncident(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class SettleAction(BaseModel):
    """Why the person is sure. It goes into the audit trail."""
    note: str = Field(min_length=3, max_length=1000)


@router.get("/messages")
def messages(principal: PrincipalDep) -> dict[str, Any]:
    """Message text is untrusted customer input, labelled so no reader treats it as an instruction."""
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(select(ChannelMessage).order_by(ChannelMessage.created_at.desc()).limit(100)).scalars()
        return {"trust": "untrusted_customer_input",
                "messages": [{"id": m.id, "thread_id": m.thread_id, "channel": m.channel, "direction": m.direction, "sender": m.sender, "recipient": m.recipient,
                              "subject": m.subject, "body": m.body, "status": m.status, "attachments": len(m.attachments), "created_at": m.created_at.isoformat()} for m in rows]}


@router.get("/orders")
def orders(principal: PrincipalDep) -> dict[str, Any]:
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(select(Order, ActionReceipt.environment).outerjoin(ActionReceipt, ActionReceipt.id == Order.receipt_id)
                               .order_by(Order.created_at.desc()).limit(100)).all()
        return {"orders": [{"id": o.id, "channel": o.channel, "status": o.status, "is_test": o.is_test, "lines": o.lines, "total_minor": o.total_minor, "currency": o.currency,
                            "external_order_id": o.external_order_id, "receipt_id": o.receipt_id, "environment": environment, "run_id": o.run_id, "review_reasons": o.review_reasons,
                            "created_at": o.created_at.isoformat()} for o, environment in rows]}


@router.get("/approvals")
def list_approvals(principal: PrincipalDep, status: str = "pending") -> dict[str, Any]:
    principal.require("approvals:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(
            select(Approval).where(Approval.status == status).order_by(Approval.created_at.desc()).limit(200)
        ).scalars()
        return {"approvals": [approvals.serialize(a) for a in rows]}


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: str, principal: PrincipalDep) -> dict[str, Any]:
    principal.require("approvals:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        approval = session.get(Approval, approval_id)
        if approval is None:
            raise not_found("Approval")
        decisions = session.execute(
            select(ApprovalDecision).where(ApprovalDecision.approval_id == approval_id)
        ).scalars().all()
        return approvals.serialize(approval, include_decisions=list(decisions))


@router.get("/approvals/{approval_id}/order")
def order_under_review(approval_id: str, principal: PrincipalDep) -> dict[str, Any]:
    """The customer's own words beside what was read, for the person who has to settle the difference."""
    principal.require("approvals:decide")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return order_records.under_review(session, approval_id)


@router.post("/approvals/{approval_id}/decide")
@router.post("/approvals/{approval_id}/decision")
def decide(approval_id: str, body: Decide, principal: PrincipalDep) -> dict[str, Any]:
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        approval = approvals.decide(
            session,
            principal,
            approval_id,
            body.decision,
            reason=body.reason,
            resolution=body.resolution.model_dump(mode="json", exclude_none=True) if body.resolution else None,
            expected_version=body.expected_version,
        )
        return approvals.serialize(approval)


def _audit_rows(principal: PrincipalDep, category: str | None, limit: int) -> list[dict[str, Any]]:
    principal.require("audit:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        query = select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(limit)
        if category:
            query = query.where(AuditEvent.category == category)
        return [
            {
                "seq": e.seq,
                "category": e.category,
                "event_type": e.event_type,
                "actor_kind": e.actor_kind,
                "actor_id": e.actor_id,
                "binding_id": e.binding_id,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "decision": e.decision,
                "data": e.data,
                "hash": e.hash,
                "created_at": e.created_at.isoformat(),
            }
            for e in session.execute(query).scalars()
        ]


@router.get("/audit/events")
def audit_events(principal: PrincipalDep, category: str | None = None, limit: int = 200) -> dict[str, Any]:
    return {"events": _audit_rows(principal, category, min(limit, 1000))}


@router.get("/audit/permission-events")
def permission_events(principal: PrincipalDep, limit: int = 200) -> dict[str, Any]:
    return {"events": _audit_rows(principal, "permission", min(limit, 1000))}


@router.get("/audit/verify")
def audit_verify(principal: PrincipalDep) -> dict[str, Any]:
    principal.require("audit:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return audit.verify_chain(session, principal.tenant_id)


@router.post("/audit/export")
def audit_export(principal: PrincipalDep) -> dict[str, Any]:
    principal.require("audit:export")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="data",
            event_type="audit.exported",
            actor=principal,
            resource_type="organization",
            resource_id=principal.tenant_id,
        )
        chain = audit.verify_chain(session, principal.tenant_id)
    return {"chain": chain, "events": _audit_rows(principal, None, 1000), "exported_at": utcnow().isoformat()}


@router.get("/incidents")
def incidents(principal: PrincipalDep, status: str | None = "open") -> dict[str, Any]:
    return {"incidents": tasks.list_incidents(principal, status=status)}


@router.post("/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: str, body: ResolveIncident, principal: PrincipalDep) -> dict[str, str]:
    principal.require("tasks:control")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        incident = session.get(Incident, incident_id, with_for_update=True)
        if incident is None:
            raise not_found("Incident")
        incident.status = "resolved"
        incident.resolved_by = principal.actor_id
        incident.resolved_at = utcnow()
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="run",
            event_type="incident.resolved",
            actor=principal,
            resource_type="incident",
            resource_id=incident_id,
            data={"note": body.note},
        )
    return {"status": "resolved"}


@router.post("/incidents/{incident_id}/retry")
def retry_stopped_job(incident_id: str, principal: PrincipalDep) -> dict[str, Any]:
    return recovery.retry_job(principal, incident_id)


@router.get("/actions/unresolved")
def unresolved_actions(principal: PrincipalDep) -> dict[str, Any]:
    return {"actions": recovery.unresolved(principal)}


@router.post("/actions/{receipt_id}/check")
def check_action(receipt_id: str, principal: PrincipalDep) -> dict[str, Any]:
    return recovery.check_action(principal, receipt_id)


@router.post("/actions/{receipt_id}/send-again")
def send_action_again(receipt_id: str, body: SettleAction, principal: PrincipalDep) -> dict[str, Any]:
    return recovery.send_again(principal, receipt_id, note=body.note)


@router.post("/actions/{receipt_id}/close")
def close_action(receipt_id: str, body: SettleAction, principal: PrincipalDep) -> dict[str, Any]:
    return recovery.close_action(principal, receipt_id, note=body.note)


@router.get("/notifications")
def notifications(principal: PrincipalDep, unread_only: bool = False,
                  before: str | None = Query(default=None, min_length=1, max_length=64)) -> dict[str, Any]:
    return tasks.notification_page(principal, unread_only=unread_only, before=before)


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: str, principal: PrincipalDep) -> dict[str, str]:
    return tasks.mark_notification_read(principal, notification_id)


@router.post("/notifications/{notification_id}/acknowledge")
def acknowledge(notification_id: str, principal: PrincipalDep) -> dict[str, Any]:
    return tasks.acknowledge_notification(principal, notification_id)


class Choice(BaseModel):
    choice: str = Field(min_length=1, max_length=40)


@router.post("/notifications/{notification_id}/choose")
def choose(notification_id: str, body: Choice, principal: PrincipalDep) -> dict[str, Any]:
    return tasks.choose_notification_option(principal, notification_id, body.choice)


@router.get("/billing/usage")
def billing_usage(principal: PrincipalDep) -> dict[str, Any]:
    principal.require("billing:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return billing.spending_summary(session, principal.tenant_id)
