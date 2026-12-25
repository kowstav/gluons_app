"""What the simulated owner does about stopped work, using only functions the product offers a signed-in owner.

Where the product offers no way on, the order is counted as entered by hand and never worked around.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from gluons import recovery
from gluons.connections import service
from gluons.core import GluonsError
from gluons.db.models import Incident, Run
from gluons.db.session import tenant_tx

if TYPE_CHECKING:
    from gluons.pilot.people import Owner

Clock = Callable[[], datetime]


def look(owner: Owner, now: Clock) -> None:
    _settle_uncertain_writes(owner, now)
    with tenant_tx(owner.tenant_id) as session:
        rows = session.execute(select(Incident, Run).outerjoin(Run, Run.id == Incident.run_id)
                               .where(Incident.status == "open").order_by(Incident.created_at)).all()
    for incident, run in rows:
        if incident.kind == "dead_letter":
            _retry_job(owner, incident, now)
        elif run is not None and _ended_without_a_record(run):
            leave_to_hand(owner, run, str(incident.diagnosis.get("error") or incident.diagnosis.get("reasons") or incident.kind), now)


def _ended_without_a_record(run: Run) -> bool:
    return run.status in ("failed", "cancelled") or (run.status == "completed" and run.outcome.get("outcome") == "escalated_to_human")


def leave_to_hand(owner: Owner, run: Run, why: str, now: Clock) -> None:
    message = owner.message_for(run.source_event_id)
    if message is not None and message.expected.lines and message.expected.owner != "reject":
        owner.by_hand(now(), message.id, why[:200])


def _settle_uncertain_writes(owner: Owner, now: Clock) -> None:
    """Looks the record up first. Sends again only when it isn't there, and closes only what can't go on."""
    for action in recovery.unresolved(owner.principal):
        with tenant_tx(owner.tenant_id) as session:
            run = session.get(Run, action["run_id"])
        owner.note(now(), "close_an_uncertain_write", owner.message_for(run.source_event_id).id)
        try:
            found = recovery.check_action(owner.principal, action["receipt_id"])["result"]
        except GluonsError:
            continue  # Gluons is still working on it, or it settled a moment ago.
        if found == "not_found":
            try:
                recovery.send_again(owner.principal, action["receipt_id"], note="Simulated owner: checked, it is not in the ERP.")
                continue
            except GluonsError:
                found = "cannot_go_on"
        if found in ("differs", "cannot_go_on"):
            recovery.close_action(owner.principal, action["receipt_id"], note="Simulated owner: finishing this by hand.")
            leave_to_hand(owner, run, f"an uncertain write: {found}", now)


def _retry_job(owner: Owner, incident: Incident, now: Clock) -> None:
    try:
        recovery.retry_job(owner.principal, incident.id)
    except GluonsError as refusal:
        owner.refusals.append(f"{incident.diagnosis.get('kind')}: {refusal.message}")
        return
    owner.note(now(), "retry_a_stopped_job", None, str(incident.diagnosis.get("kind")))


def replace_erp_key(owner: Owner, connection_id: str, credentials: dict[str, str], now: Clock) -> str:
    """The same account with a new key, through the setup page's own steps, then the owner's confirmation."""
    owner.note(now(), "replace_a_key", None)
    try:
        begun = service.begin_session(owner.principal, "erpnext", capabilities=[])
        done = service.authorize_erpnext(owner.principal, begun["session_id"], **credentials)
        if done["connection_id"] != connection_id:
            return "Gluons made a second account instead of taking the new key."
        resumed = service.confirm_account(owner.principal, connection_id)["resumed_tasks"]
    except GluonsError as refusal:
        return f"Gluons refused: {refusal.message}"
    return f"Gluons took the new key for the same account and continued {resumed} waiting orders."
