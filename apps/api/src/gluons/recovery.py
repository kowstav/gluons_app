"""Ways out for work that stopped: an account that lapsed, a write nobody could confirm, a job that gave up.

A check only reads. It opens no write permit, so looking twice can never create a second order. Sending
a write again after an uncertain one is a separate, owner-only decision, made after a check found nothing.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import audit, gateway, queue, run_log
from gluons.actions import ProviderError, get_action, get_connector
from gluons.authz import Principal
from gluons.billing import month_start
from gluons.core import GluonsError, conflict, not_found, utcnow
from gluons.db.models import ActionReceipt, Automation, Connection, Incident, Job, Run, StepRun
from gluons.db.session import operation_lock, system_tx, tenant_tx
from gluons.net import SideEffectBlocked
from gluons.runtime.state import TERMINAL_RUN_STATES, transition_run

UNRESOLVED = ("pending", "uncertain", "mismatch")
ACTION_INCIDENTS = ("reconciliation_required", "stale_action", "readback_mismatch", "run_failed")
MAX_AUTOMATIC_CHECKS = 6
CHECKS_PER_SWEEP = 5
RESEND_AFTER_CHECK = timedelta(minutes=15)
# Every one of these can run twice without doing its work twice. A new kind stays out until that is true of it.
RETRYABLE_JOBS = frozenset({"run.advance", "gmail.sync", "gmail.ingest", "whatsapp.process", "automation.finalize_cancel"})


# ---- Waiting on an account or a budget ----------------------------------------------------


def wake_waiting(session: Session, tenant_id: str, *, reason: str, connection_id: str | None = None,
                 automation_id: str | None = None, budget: bool = False) -> int:
    """Continues the runs that stopped on one account, or on a budget. Each picks up at the step it stopped on."""
    query = (select(Run, StepRun.error, Automation).join(Automation, Automation.id == Run.automation_id)
             .join(StepRun, (StepRun.run_id == Run.id) & (StepRun.node_id == Run.cursor))
             .where(Run.status == "waiting_external", Automation.status != "waiting_external"))
    if automation_id:
        query = query.where(Run.automation_id == automation_id)
    woken = 0
    for run, error, automation in session.execute(query.order_by(Run.created_at)).all():
        if budget != (error == "BUDGET_EXCEEDED"):
            continue
        if connection_id is not None:
            bound = set((automation.config.get("connections") or {}).values()) | set(automation.source_connections or [])
            if connection_id not in bound:
                continue
        run_log.append(session, tenant_id, run.id, "run.resumed", {"reason": reason})
        queue.wake_run(session, tenant_id, run.id)
        woken += 1
    return woken


def wake_new_month(tenant_id: str) -> int:
    """A monthly limit starts over with the month, and so does the work that waited on it."""
    with tenant_tx(tenant_id) as session:
        stopped = session.execute(select(StepRun.started_at).join(Run, (Run.id == StepRun.run_id) & (Run.cursor == StepRun.node_id)).where(
            Run.status == "waiting_external", StepRun.error == "BUDGET_EXCEEDED").order_by(StepRun.started_at).limit(1)).scalar_one_or_none()
        if stopped is None or stopped >= month_start():
            return 0
        return wake_waiting(session, tenant_id, reason="new_month", budget=True)


# ---- Writes nobody could confirm ----------------------------------------------------------


def unresolved(principal: Principal) -> list[dict[str, Any]]:
    principal.require("tasks:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(
            select(ActionReceipt, Run, Automation.name, Connection.account_display)
            .outerjoin(Run, Run.id == ActionReceipt.run_id).outerjoin(Automation, Automation.id == ActionReceipt.automation_id)
            .outerjoin(Connection, Connection.id == ActionReceipt.connection_id)
            .where(_open_receipt()).order_by(ActionReceipt.updated_at.desc()).limit(100)).all()
        return [_view(receipt, run, name, account) for receipt, run, name, account in rows]


def _open_receipt():  # type: ignore[no-untyped-def]
    landed_unconfirmed = (ActionReceipt.status == "succeeded") & ActionReceipt.verified.is_(False)
    return ActionReceipt.status.in_(UNRESOLVED) | landed_unconfirmed


def is_unresolved(session: Session, run_id: str, step_id: str) -> bool:
    return session.execute(select(ActionReceipt.id).where(
        ActionReceipt.run_id == run_id, ActionReceipt.step_id == step_id, _open_receipt()).limit(1)).first() is not None


def _view(receipt: ActionReceipt, run: Run | None, automation: str | None, account: str | None) -> dict[str, Any]:
    spec = get_action(receipt.action)
    check = (receipt.readback or {}).get("check") or {}
    differs = receipt.status == "mismatch"
    return {
        "receipt_id": receipt.id, "action": receipt.action, "title": spec.description if spec else receipt.action,
        "status": receipt.status, "provider": receipt.provider, "account": account, "environment": receipt.environment,
        "approved": receipt.expected, "provider_object_id": receipt.provider_object_id,
        "differences": list(receipt.warnings) if differs else [],
        "run_id": receipt.run_id, "automation_id": receipt.automation_id, "automation": automation,
        "run_status": run.status if run else None, "since": receipt.created_at.isoformat(), "last_check": check or None,
        "explanation": ("The record exists, but it doesn't match what was approved. Correct it there, then check again."
                        if differs else "Gluons sent this and never got a clear answer. It may or may not exist."),
    }


def _load(session: Session, receipt_id: str, *, lock: bool = False) -> ActionReceipt:
    receipt = session.get(ActionReceipt, receipt_id, with_for_update=lock)
    if receipt is None:
        raise not_found("Action")
    return receipt


def _require_open(receipt: ActionReceipt) -> None:
    if receipt.status not in UNRESOLVED and not (receipt.status == "succeeded" and not receipt.verified):
        raise conflict("This action is already settled.")


def check_action(principal: Principal, receipt_id: str) -> dict[str, Any]:
    """Looks the record up at the provider and compares every approved field. Writes nothing there."""
    principal.require("tasks:control")
    return _check(principal.tenant_id, receipt_id, principal)


def _check(tenant_id: str, receipt_id: str, actor: Principal | str) -> dict[str, Any]:
    with tenant_tx(tenant_id) as session:
        receipt = _load(session, receipt_id)
        _require_open(receipt)
        action, key, connection_id = receipt.action, receipt.idempotency_key, receipt.connection_id
        known = receipt.provider_object_id
    with operation_lock(f"action:{tenant_id}:{action}:{key}") as acquired:
        if not acquired:
            raise conflict("Gluons is working on this action right now. Check again shortly.")
        found, readback, note = _look(tenant_id, action, key, connection_id, receipt.expected or {}, known, receipt.receipt or {})
        return _record_check(tenant_id, receipt_id, actor, found, readback, note)


def _look(tenant_id: str, action: str, key: str, connection_id: str | None, expected: dict[str, Any], known: str | None,
          provider_receipt: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str]:
    from gluons.actions import ProviderResult

    spec = get_action(action)
    request = gateway.ActionRequest(tenant_id=tenant_id, action=action, input=expected, idempotency_key=key, mode="supervised",
                                    connection_id=connection_id)
    context = gateway.connector_context(request)
    connector = get_connector(context.provider, action) if context.provider else None
    if spec is None or connector is None:
        return "unavailable", None, "Gluons has no way to look this up."
    try:
        payload = spec.input_model.model_validate(expected)
        result = ProviderResult(known, provider_receipt) if known else connector.lookup(context, payload, key)
        if result is None:
            return "not_found", None, "No matching record was found."
        seen = connector.verify(context, payload, result)
    except ProviderError as exc:
        kind = "account_needs_reconnecting" if exc.kind == "auth" else "not_found" if exc.looked_and_absent else "unavailable"
        return kind, None, str(exc)
    except (ValidationError, SideEffectBlocked, GluonsError) as exc:
        return "unavailable", None, getattr(exc, "message", None) or "This provider can't be checked without writing."
    record = {"provider_object_id": result.provider_object_id, "receipt": result.receipt, "record": seen.record, "mismatches": list(seen.mismatches)}
    if not seen.found:
        return "not_found", None, "The record isn't there any more."
    return ("matches" if seen.matches else "differs"), record, "The record matches what was approved." if seen.matches else "; ".join(seen.mismatches)


def _record_check(tenant_id: str, receipt_id: str, actor: Principal | str, found: str, readback: dict[str, Any] | None, note: str) -> dict[str, Any]:
    now = utcnow()
    user = actor.user_id if isinstance(actor, Principal) else None
    with tenant_tx(tenant_id, user) as session:
        receipt = _load(session, receipt_id, lock=True)
        _require_open(receipt)
        run = session.get(Run, receipt.run_id, with_for_update=True) if receipt.run_id else None
        check = {"result": found, "note": note[:500], "at": now.isoformat(), "by": "person" if isinstance(actor, Principal) else "gluons"}
        if readback is not None:
            receipt.provider_object_id = readback["provider_object_id"]
            receipt.receipt = {**(receipt.receipt or {}), **readback["receipt"]}
        receipt.readback = {**((readback or {}).get("record") or {}), "check": check}
        if found == "matches":
            receipt.status, receipt.verified, receipt.verified_at, receipt.warnings = "succeeded", True, now, []
            _continue(session, run, "action_confirmed")
            _settle_incidents(session, receipt, actor, now)
        elif found == "differs":
            receipt.status, receipt.warnings = "mismatch", readback["mismatches"] if readback else []
        receipt.updated_at = now
        audit.record(session, tenant_id=tenant_id, category="action", event_type="action.checked", actor=actor, resource_type="action_receipt",
                     resource_id=receipt_id, decision=found, data={"action": receipt.action, "note": note[:500], "run_id": receipt.run_id})
        if run is not None:
            run_log.append(session, tenant_id, run.id, "action.checked", {"receipt_id": receipt_id, "result": found})
        return {**_view(receipt, run, None, None), "result": found, "note": note}


def _continue(session: Session, run: Run | None, reason: str) -> None:
    if run is None or run.status in TERMINAL_RUN_STATES:
        return
    if run.status == "reconciliation_required":
        transition_run(run, "running")
        run.error = None
    step = session.execute(select(StepRun).where(StepRun.run_id == run.id, StepRun.node_id == run.cursor).with_for_update()).scalar_one_or_none()
    if step is not None and step.status != "completed":
        step.attempts = 1  # A person or a provider answered, so the earlier failures no longer count.
    run_log.append(session, run.tenant_id, run.id, "run.resumed", {"reason": reason})
    queue.wake_run(session, run.tenant_id, run.id)


def _settle_incidents(session: Session, receipt: ActionReceipt, actor: Principal | str, now: datetime) -> None:
    for incident in session.execute(select(Incident).where(
            Incident.status == "open", Incident.kind.in_(ACTION_INCIDENTS),
            (Incident.diagnosis["receipt_id"].as_string() == receipt.id)
            | (Incident.diagnosis["output"]["receipt_id"].as_string() == receipt.id)).with_for_update()).scalars():
        incident.status, incident.resolved_at = "resolved", now
        incident.resolved_by = actor.actor_id if isinstance(actor, Principal) else actor


def _owner_web(principal: Principal) -> None:
    principal.require("approvals:decide")
    if principal.kind != "user" or not principal.session_id:
        raise GluonsError("OWNER_WEB_REQUIRED", "Decide this in Gluons Web.", status=403)


def send_again(principal: Principal, receipt_id: str, *, note: str) -> dict[str, Any]:
    """A person looked, it isn't there, and they want it written. Uses the approval the write already had."""
    _owner_web(principal)
    now = utcnow()
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        receipt = _load(session, receipt_id, lock=True)
        _require_open(receipt)
        check = (receipt.readback or {}).get("check") or {}
        if receipt.status == "mismatch" or receipt.provider_object_id:
            raise conflict("The record exists at the provider. Correct it there instead of sending it again.")
        if check.get("result") != "not_found" or datetime.fromisoformat(check["at"]) < now - RESEND_AFTER_CHECK:
            raise conflict("Check for the record first. Sending again is possible for 15 minutes after a check finds nothing.")
        run = session.get(Run, receipt.run_id, with_for_update=True) if receipt.run_id else None
        if run is None or run.status in TERMINAL_RUN_STATES:
            raise conflict("The task that made this write has ended. Submit the work again instead.")
        receipt.status, receipt.updated_at = "not_applied", now
        _continue(session, run, "send_again")
        _settle_incidents(session, receipt, principal, now)
        audit.record(session, tenant_id=principal.tenant_id, category="action", event_type="action.send_again", actor=principal,
                     resource_type="action_receipt", resource_id=receipt_id, data={"action": receipt.action, "note": note, "run_id": run.id})
        return {"receipt_id": receipt_id, "status": "sending_again", "run_id": run.id}


def close_action(principal: Principal, receipt_id: str, *, note: str) -> dict[str, Any]:
    """A person dealt with it outside Gluons. The write is never marked verified, because Gluons didn't see it."""
    _owner_web(principal)
    now = utcnow()
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        receipt = _load(session, receipt_id, lock=True)
        _require_open(receipt)
        run = session.get(Run, receipt.run_id, with_for_update=True) if receipt.run_id else None
        receipt.status, receipt.updated_at = "closed_unverified", now
        receipt.warnings = [*receipt.warnings, "Closed by a person. Gluons never confirmed this write."]
        if run is not None and run.status not in TERMINAL_RUN_STATES:
            transition_run(run, "cancelled")
            run.finished_at, run.cursor = now, None
            run.outcome = {"outcome": "closed_by_person", "verified": False, "receipt_id": receipt_id}
            run_log.append(session, principal.tenant_id, run.id, "run.closed_by_person", {"receipt_id": receipt_id})
        _settle_incidents(session, receipt, principal, now)
        audit.record(session, tenant_id=principal.tenant_id, category="action", event_type="action.closed_unverified", actor=principal,
                     resource_type="action_receipt", resource_id=receipt_id, data={"action": receipt.action, "note": note, "run_id": receipt.run_id})
        return {"receipt_id": receipt_id, "status": "closed_unverified", "run_id": receipt.run_id}


def sweep(tenant_id: str) -> dict[str, int]:
    """Checks a few stale writes by itself, further apart each time, then leaves the rest to a person."""
    counts = {"checked": 0, "confirmed": 0}
    now = utcnow()
    with tenant_tx(tenant_id) as session:
        due = []
        for incident in session.execute(select(Incident).where(
                Incident.kind == "stale_action", Incident.status == "open").order_by(Incident.created_at).with_for_update()).scalars():
            done = int(incident.diagnosis.get("checks", 0))
            last = incident.diagnosis.get("last_checked_at")
            if done >= MAX_AUTOMATIC_CHECKS or (last and datetime.fromisoformat(last) > now - timedelta(minutes=5 * 2 ** done)):
                continue
            incident.diagnosis = {**incident.diagnosis, "checks": done + 1, "last_checked_at": now.isoformat()}
            due.append(incident.diagnosis["receipt_id"])
            if len(due) >= CHECKS_PER_SWEEP:
                break
    for receipt_id in due:
        try:
            result = _check(tenant_id, receipt_id, "reconciliation")["result"]
        except GluonsError:
            continue  # Settled or busy since the list was read.
        counts["checked"] += 1
        counts["confirmed"] += result == "matches"
    return counts


# ---- Jobs that gave up --------------------------------------------------------------------


def retry_job(principal: Principal, incident_id: str) -> dict[str, Any]:
    """Runs a stopped background job again, once per incident. If it stops again, that is a new incident."""
    principal.require("tasks:control")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        incident = session.get(Incident, incident_id, with_for_update=True)
        if incident is None or incident.kind != "dead_letter":
            raise not_found("Stopped job")
        if incident.status != "open" or incident.diagnosis.get("retried_at"):
            raise conflict("This job was already sent again.")
        kind = incident.diagnosis.get("kind")
        if kind not in RETRYABLE_JOBS:
            raise conflict("This job can't be repeated safely. Resolve the incident with a note instead.")
        with system_tx() as system:
            job = system.get(Job, incident.diagnosis.get("job_id"))
            payload = dict(job.payload) if job is not None and job.tenant_id == principal.tenant_id else None
            dedupe = job.dedupe_key if job is not None else None
        if payload is None:
            raise conflict("The record of this job is gone. Submit the work again.")
        if kind == "run.advance":
            run = session.get(Run, payload["run_id"])
            if run is None or run.status in TERMINAL_RUN_STATES:
                raise conflict("The task behind this job has already ended.")
            queue.wake_run(session, principal.tenant_id, run.id)
        else:
            queue.enqueue(session, kind, payload, tenant_id=principal.tenant_id, dedupe_key=dedupe)
        now = utcnow()
        incident.diagnosis = {**incident.diagnosis, "retried_at": now.isoformat()}
        incident.status, incident.resolved_by, incident.resolved_at = "resolved", principal.actor_id, now
        audit.record(session, tenant_id=principal.tenant_id, category="run", event_type="job.retried", actor=principal,
                     resource_type="incident", resource_id=incident_id, data={"kind": kind})
        return {"incident_id": incident_id, "status": "queued", "kind": kind}
