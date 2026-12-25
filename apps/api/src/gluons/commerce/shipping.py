"""An order's parcels: rates, labels, handover, delivery and refunds.

This module takes the owner's request, fills in what Gluons already knows from verified receipts,
and hands it to the gateway. It never decides that a parcel shipped: only the carrier's scans do,
read by `connectors.shipping`. An order sent in several parcels has one label and one dispatch
receipt per parcel.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select

from gluons import events, gateway, queue
from gluons.actions import ProviderError
from gluons.authz import Principal
from gluons.connectors import shipping, shippo, shiprocket
from gluons.core import GluonsError, not_found, utcnow
from gluons.db.models import ActionReceipt, Automation, Connection
from gluons.db.session import tenant_tx

SKILL = "outbound_shipping_management"
TITLES = {shippo.SHIPMENT: "Get carrier rates", shippo.LABEL: "Approve this shipping label",
          shippo.LABEL_REFUND: "Approve giving this label back", shiprocket.AWB: "Approve this courier"}
ACTING_MODES = ("supervised", "live")
MAX_PARCELS = 100
CARRIER_PROVIDERS = (shippo.PROVIDER, shiprocket.PROVIDER)
POLL_JOB, POLL_EVERY, MAX_POLLS = "shipping.shiprocket_poll", timedelta(hours=6), 120


def execute(principal: Principal, *, action: str, automation_id: str, connection_id: str, payload: dict[str, Any],
            idempotency_key: str) -> gateway.ActionResult:
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        automation = session.get(Automation, automation_id)
        connection = session.get(Connection, connection_id)
        if automation is None or connection is None or connection.provider not in CARRIER_PROVIDERS:
            raise not_found("Automation or shipping connection")
        mode = automation.mode
    result = _run(principal.tenant_id, principal.actor_id, action, automation_id, connection_id, mode, payload, idempotency_key)
    if action == shiprocket.AWB and result.verified and result.receipt_id and not result.duplicate:
        _poll_later(principal.tenant_id, result.receipt_id, 1)
    return result


def _run(tenant_id: str, actor: str, action: str, automation_id: str | None, connection_id: str | None, mode: str,
         payload: dict[str, Any], key: str) -> gateway.ActionResult:
    return gateway.execute(gateway.ActionRequest(
        tenant_id=tenant_id, automation_id=automation_id, connection_id=connection_id, action=action, input=payload,
        idempotency_key=key, mode=mode, actor=actor, skill_id=SKILL, skill_actions=(action,), title=TITLES.get(action)))


def _label(session: Any, label_receipt_id: str) -> ActionReceipt:
    receipt = session.get(ActionReceipt, label_receipt_id)
    if receipt is None or receipt.action != shippo.LABEL:
        raise not_found("Label receipt")
    return receipt


def _dispatch_payload(label: ActionReceipt) -> dict[str, Any]:
    order_id, known = (label.expected or {}).get("order_id"), label.readback or {}
    if not label.verified or not order_id or not known.get("tracking_number") or not known.get("carrier"):
        raise GluonsError("INSUFFICIENT_EVIDENCE", "This label is not verified yet, or was bought without naming its order.", status=409)
    return {"order_id": order_id, "label_receipt_id": label.id, "carrier": known["carrier"], "tracking_number": known["tracking_number"]}


def _verified(session: Any, action: str, label_receipt_id: str) -> ActionReceipt | None:
    return session.scalar(select(ActionReceipt).where(
        ActionReceipt.action == action, ActionReceipt.verified.is_(True), ActionReceipt.status == "succeeded",
        ActionReceipt.expected["label_receipt_id"].as_string() == label_receipt_id).order_by(ActionReceipt.verified_at).limit(1))


def record(principal: Principal, *, label_receipt_id: str, fact: str) -> gateway.ActionResult:
    """Ask the carrier about one parcel. `fact` is `dispatch` or `delivery`. One receipt per parcel and fact."""
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        label = _label(session, label_receipt_id)
        request = _observation(session, label, fact)
    return _run(principal.tenant_id, principal.actor_id, *request)


def _observation(session: Any, label: ActionReceipt, fact: str) -> tuple[str, str | None, str | None, str, dict[str, Any], str]:
    payload, action = _dispatch_payload(label), shipping.DISPATCH
    if fact == "delivery":
        dispatched = _verified(session, shipping.DISPATCH, label.id)
        if dispatched is None:
            raise GluonsError("INSUFFICIENT_EVIDENCE", "Confirm the handover before the delivery.", status=409)
        payload, action = {**payload, "dispatch_receipt_id": dispatched.id}, shipping.DELIVERY
    return action, label.automation_id, label.connection_id, _mode(session, label), payload, f"{fact}:{label.id}"


def _mode(session: Any, label: ActionReceipt) -> str:
    """The automation may have moved between supervised and live since the label was bought."""
    automation = session.get(Automation, label.automation_id) if label.automation_id else None
    return automation.mode if automation is not None and automation.mode in ACTING_MODES else label.mode


def refund_label(principal: Principal, *, label_receipt_id: str, reason: str) -> gateway.ActionResult:
    """Give an unused label back. A label with a verified handover is refused without asking Shippo."""
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        label = _label(session, label_receipt_id)
        number = (label.readback or {}).get("tracking_number")
        if not label.verified or not number:
            raise GluonsError("INSUFFICIENT_EVIDENCE", "This label is not verified yet.", status=409)
        if _verified(session, shipping.DISPATCH, label.id) is not None:
            raise GluonsError("PARCEL_ALREADY_SENT", "The carrier already has this parcel, so its label cannot be refunded.", status=409)
        automation_id, connection_id, mode = label.automation_id, label.connection_id, _mode(session, label)
        payload = {"transaction_id": label.provider_object_id, "tracking_number": number, "reason": reason}
    return _run(principal.tenant_id, principal.actor_id, shippo.LABEL_REFUND, automation_id, connection_id, mode, payload,
                f"label-refund:{label_receipt_id}")


def order_parcels(principal: Principal, order_id: str) -> dict[str, Any]:
    """What Gluons has verified for each parcel of an order. Reads stored receipts only."""
    principal.require("automations:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        labels = session.scalars(select(ActionReceipt).where(
            ActionReceipt.action == shippo.LABEL, ActionReceipt.expected["order_id"].as_string() == order_id,
            ActionReceipt.status != "preview").order_by(ActionReceipt.created_at).limit(MAX_PARCELS)).all()
        parcels = []
        for label in labels:
            dispatched, delivered = _verified(session, shipping.DISPATCH, label.id), _verified(session, shipping.DELIVERY, label.id)
            refunded = session.scalar(select(ActionReceipt).where(
                ActionReceipt.action == shippo.LABEL_REFUND, ActionReceipt.verified.is_(True),
                ActionReceipt.expected["transaction_id"].as_string() == label.provider_object_id).limit(1)) if label.provider_object_id else None
            known = label.readback or {}
            parcels.append({
                "label_receipt_id": label.id, "environment": label.environment, "label_verified": label.verified,
                "carrier": known.get("carrier"), "tracking_number": known.get("tracking_number"),
                "label_refund_receipt_id": refunded.id if refunded else None,
                "dispatch_receipt_id": dispatched.id if dispatched else None,
                "dispatched_at": _event_time(dispatched, "handover"),
                "delivery_receipt_id": delivered.id if delivered else None,
                "delivered_at": _event_time(delivered, "delivery")})
    return {"order_id": order_id, "parcels": parcels,
            "notice": "A label is not a shipment. Dispatched and delivered appear only after the carrier's own scans were read."}


def _event_time(receipt: ActionReceipt | None, fact: str) -> str | None:
    event = (((receipt.readback or {}).get("facts") or {}).get(fact)) if receipt else None
    return event.get("at") if isinstance(event, dict) else None


def on_tracking_event(tenant_id: str, connection_id: str, summary: dict[str, Any]) -> list[gateway.ActionResult]:
    """A signed tracking update is a prompt to look, never evidence. The carrier is read again through the
    gateway, under the policy of the automation that bought the label. Repeats find the same receipt.

    Raises when the update says the parcel moved but the carrier read does not show it yet, so the job
    tries again later. Tracking pages can lag behind the update they just sent."""
    number, status = summary.get("tracking_number"), summary.get("status")
    if not isinstance(number, str) or status not in shipping.WITH_CARRIER:
        return []
    with tenant_tx(tenant_id) as session:
        labels = session.scalars(select(ActionReceipt).where(
            ActionReceipt.action == shippo.LABEL, ActionReceipt.connection_id == connection_id, ActionReceipt.verified.is_(True),
            ActionReceipt.expected["order_id"].as_string().is_not(None),
            ActionReceipt.readback["tracking_number"].as_string() == number).limit(MAX_PARCELS)).all()
        label_ids = [label.id for label in labels if (label.readback or {}).get("carrier")]
    results = []
    for label_id in label_ids:
        for fact in ("dispatch", "delivery") if status == "DELIVERED" else ("dispatch",):
            with tenant_tx(tenant_id) as session:
                request = _observation(session, _label(session, label_id), fact)
            results.append(_run(tenant_id, "carrier_update", *request))
            if not results[-1].verified:
                break  # Without a handover there is nothing to deliver.
    if any(result.status == "retry" for result in results):
        raise CarrierNotReady("The carrier does not show this update yet.")
    return results


class CarrierNotReady(RuntimeError):
    """The worker's normal backoff applies."""


# --- Shiprocket --------------------------------------------------------------------------------------
# Shiprocket documents no webhook Gluons could verify, so its parcels are looked up a limited number of times.

def _poll_later(tenant_id: str, awb_receipt_id: str, number: int) -> None:
    with tenant_tx(tenant_id) as session:
        queue.enqueue(session, POLL_JOB, {"awb_receipt_id": awb_receipt_id, "number": number}, tenant_id=tenant_id,
                      run_at=utcnow() + POLL_EVERY, dedupe_key=f"{POLL_JOB}:{awb_receipt_id}:{number}")


def poll(tenant_id: str, awb_receipt_id: str, number: int) -> str:
    """One look. Ends at delivery, at a problem, when the account is gone, or after 30 days."""
    with tenant_tx(tenant_id) as session:
        awb = session.get(ActionReceipt, awb_receipt_id)
        if awb is None:
            return "stopped"
        mode, automation_id, connection_id = _mode(session, awb), awb.automation_id, awb.connection_id
    try:
        ctx = shipping.connection_context(tenant_id, connection_id, provider=shiprocket.PROVIDER, account="Shiprocket account")
        _, state, _ = shiprocket.read_parcel(ctx, awb_receipt_id)
    except ProviderError as exc:
        if exc.kind in ("auth", "permanent"):
            _stopped(tenant_id, awb_receipt_id, "Gluons can no longer read this parcel at Shiprocket. Check the connection, or follow it there.")
            return "stopped"
        state = None
    if state is not None:
        _run(tenant_id, "carrier_poll", shiprocket.TRACK, automation_id, connection_id, mode, {"awb_receipt_id": awb_receipt_id, "state": state},
             f"track:{awb_receipt_id}:{state}")
    if state == "problem":
        _stopped(tenant_id, awb_receipt_id, "The courier reports this parcel as returned, lost or undelivered. Follow it at Shiprocket.")
    if state in ("delivered", "problem"):
        return state
    if number >= MAX_POLLS:
        _stopped(tenant_id, awb_receipt_id, "The courier showed no delivery for 30 days, so Gluons stopped looking.")
        return "stopped"
    _poll_later(tenant_id, awb_receipt_id, number + 1)
    return state or "unknown"


def _stopped(tenant_id: str, awb_receipt_id: str, body: str) -> None:
    with tenant_tx(tenant_id) as session:
        events.notify(session, tenant_id, kind="parcel_needs_you", severity="action", link="/connections", title="A parcel needs a look", body=body,
                      resource_type="action_receipt", resource_id=awb_receipt_id)
