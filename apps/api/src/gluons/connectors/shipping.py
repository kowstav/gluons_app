"""Shipping evidence: proof that a parcel left the shop, and separate proof that it arrived.

A label is not a shipment. Four facts are kept apart, each with its own source:

- label: the owner approved it for one order and Shippo confirms it is still valid;
- handover: the carrier's first scan of the parcel, never the label or a "picked up" button;
- movement: the carrier's latest scan;
- delivery: the carrier says it was delivered. That needs its own receipt.

`shipping.shipment.dispatch` turns the handover into the verified receipt that recording a Shopify
fulfilment requires. `shipping.delivery.observe` does the same for arrival. Both only read. They read
through the Shippo connection that bought the label, so a parcel can never be vouched for by another
account, another business or a different environment.

The order comes from the label the owner approved, not from the caller. Scans are de-duplicated by
the carrier event id and put in the order they happened, because carriers resend and reorder them.
Scans from before the label existed are ignored, because carriers reuse tracking numbers.

A sandbox proves the reads only: Shippo's test mode tracks a mock carrier named `shippo`, which moves
nothing, so it never counts as a handover.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from gluons import vault
from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.connectors import shippo
from gluons.db.models import ActionReceipt, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient

DISPATCH = "shipping.shipment.dispatch"
DELIVERY = "shipping.delivery.observe"
CARRIER = r"^[a-z][a-z0-9_]{1,39}$"
MOCK_CARRIER = "shippo"
WITH_CARRIER = ("TRANSIT", "DELIVERED")
WENT_WRONG = ("RETURNED", "FAILURE")
# A scan may be dated to the start of the day, in the depot's own time zone.
REUSED_NUMBER_SLACK = timedelta(days=1)


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1, max_length=200, pattern=shippo.ORDER_ID)
    label_receipt_id: str = Field(min_length=5, max_length=40, description="The verified receipt for buying this parcel's label")
    carrier: str = Field(pattern=CARRIER)
    tracking_number: str = Field(pattern=shippo.TRACKING_NUMBER)


class Delivery(Dispatch):
    dispatch_receipt_id: str = Field(min_length=5, max_length=40, description="The verified dispatch receipt for the same parcel")


def _receipt(ctx: ConnectorContext, receipt_id: str, action: str, payload: Dispatch, what: str) -> ActionReceipt:
    """A verified Gluons receipt for this order and parcel, from this same connection and environment."""
    with tenant_tx(ctx.tenant_id) as session:
        receipt = session.get(ActionReceipt, receipt_id)
        if receipt is not None:
            session.expunge(receipt)
    if (receipt is None or receipt.action != action or not receipt.verified or receipt.status != "succeeded"
            or not receipt.provider_object_id or receipt.connection_id != ctx.connection_id or receipt.environment != ctx.environment
            or (receipt.expected or {}).get("order_id") != payload.order_id
            or (receipt.readback or {}).get("tracking_number") != payload.tracking_number):
        raise ProviderError("permanent", f"A verified {what} receipt for this order and tracking number is required.")
    return receipt


def _when(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed is not None and parsed.tzinfo is None else parsed


def scans(track: dict[str, Any], *, since: datetime) -> list[dict[str, Any]]:
    """Carrier scans once each, oldest first. Keeps ids, statuses and times, never places or names."""
    history = track.get("tracking_history")
    rows = [*(history if isinstance(history, list) else []), track.get("tracking_status")]
    found: dict[str, tuple[datetime, dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("object_id"), str):
            continue
        at = _when(row.get("status_date"))
        if at is None or at < since - REUSED_NUMBER_SLACK:
            continue
        substatus = row.get("substatus")
        found[row["object_id"]] = (at, {
            "event_id": row["object_id"], "status": row.get("status"), "at": at.astimezone(UTC).isoformat(),
            "detail": substatus.get("code") if isinstance(substatus, dict) else None,
            "action_required": isinstance(substatus, dict) and substatus.get("action_required") is True})
    # Two scans can share a timestamp. An ending then counts as the later one.
    return [row for _, row in sorted(found.values(), key=lambda item: (item[0], item[1]["status"] in ("DELIVERED", *WENT_WRONG)))]


def read_facts(ctx: ConnectorContext, payload: Dispatch) -> dict[str, Any]:
    """Read the label and the carrier now, and report each fact on its own."""
    label_receipt = _receipt(ctx, payload.label_receipt_id, shippo.LABEL, payload, "label purchase")
    label_id = label_receipt.provider_object_id or ""
    label = shippo.read_label(ctx, label_id)
    if label is None or label.get("tracking_number") != payload.tracking_number:
        raise ProviderError("permanent", "Shippo no longer shows this label with this tracking number.")
    if shippo.label_carrier(ctx, label) != payload.carrier:
        raise ProviderError("permanent", "The label was bought from a different carrier.")
    if payload.carrier == MOCK_CARRIER:
        raise ProviderError("permanent", "Shippo's test carrier moves no parcels, so it cannot prove a handover.")
    track = shippo.read_tracking(ctx, payload.carrier, payload.tracking_number) or {}
    if track.get("transaction") not in (None, label_id):
        raise ProviderError("permanent", "Shippo ties this tracking number to a different label.")
    events = scans(track, since=label_receipt.created_at)
    latest = events[-1] if events else None
    return {
        "label": {"id": label_id, "status": label.get("status"), "valid": label.get("status") == "SUCCESS"},
        "handover": next((row for row in events if row["status"] in WITH_CARRIER), None),
        "movement": latest,
        "delivery": latest if latest and latest["status"] == "DELIVERED" else None,
        "problem": latest if latest and (latest["status"] in WENT_WRONG or latest["action_required"]) else None,
        "scans": len(events),
    }


def require_with_carrier(facts: dict[str, Any]) -> str:
    """The carrier's current status, or why this parcel does not count as dispatched."""
    if not facts["label"]["valid"]:
        raise ProviderError("permanent", "This label was refunded or cancelled. Use the replacement label's receipt.")
    status = (facts["movement"] or {}).get("status")
    if status in WENT_WRONG:
        raise ProviderError("permanent", "The carrier reports this parcel as returned or undeliverable. Review it before recording anything.")
    if facts["handover"] is None or status not in WITH_CARRIER:
        raise ProviderError("retryable", "The carrier has not scanned this parcel yet. A label alone is not a dispatch.")
    return str(status)


class _Observation:
    """Two separate reads of the carrier: one to find the fact, one to confirm it."""

    fact: str

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return shippo.SHIPPO.client(ctx)

    def prepare(self, ctx: ConnectorContext, payload: Any) -> dict:
        return {"would_check": self.fact, "order_id": payload.order_id, "tracking_number": payload.tracking_number,
                "notice": "This only reads the label and the carrier's scans."}

    def _observe(self, ctx: ConnectorContext, payload: Any) -> tuple[dict[str, Any], str]:
        facts = read_facts(ctx, payload)
        return facts, require_with_carrier(facts)

    def execute(self, ctx: ConnectorContext, payload: Any, idempotency_key: str) -> ProviderResult:
        facts, _ = self._observe(ctx, payload)
        return ProviderResult(facts["label"]["id"], {"fact": self.fact, "event": facts[self.fact]})

    def lookup(self, ctx: ConnectorContext, payload: Any, idempotency_key: str) -> ProviderResult | None:
        return None  # A read changes nothing, so reading again is always safe.

    def verify(self, ctx: ConnectorContext, payload: Any, result: ProviderResult) -> Readback:
        facts, status = self._observe(ctx, payload)
        matches = facts["label"]["id"] == result.provider_object_id
        return Readback(found=True, matches=matches, mismatches=() if matches else ("label",), record={
            "order_id": payload.order_id, "tracking_number": payload.tracking_number, "carrier": payload.carrier,
            "label_receipt_id": payload.label_receipt_id, "carrier_status": status, "facts": facts,
            "physical_handoff_verified": matches, "delivered": matches and facts["delivery"] is not None})


class DispatchConnector(_Observation):
    fact = "handover"


class DeliveryConnector(_Observation):
    fact = "delivery"

    def _observe(self, ctx: ConnectorContext, payload: Delivery) -> tuple[dict[str, Any], str]:
        _receipt(ctx, payload.dispatch_receipt_id, DISPATCH, payload, "dispatch")
        facts, status = super()._observe(ctx, payload)
        if facts["delivery"] is None:
            raise ProviderError("retryable", "The carrier has not reported this parcel as delivered yet.")
        return facts, status


def recheck(tenant_id: str, receipt: ActionReceipt) -> dict[str, Any]:
    """Read the carrier again for a dispatch receipt, just before something relies on it."""
    payload = Dispatch.model_validate(receipt.expected)
    facts = read_facts(connection_context(tenant_id, receipt.connection_id), payload)
    return {"carrier": payload.carrier, "tracking_number": payload.tracking_number,
            "carrier_status": require_with_carrier(facts), "provider": shippo.PROVIDER}


def connection_context(tenant_id: str, connection_id: str | None, *, provider: str = shippo.PROVIDER,
                       account: str = "Shippo account that bought this label") -> ConnectorContext:
    """Read access through one connection of this business. It opens no write permit."""
    def current(session: Any) -> Connection:
        row = session.get(Connection, connection_id) if connection_id else None
        if row is None or row.provider != provider or row.disconnected_at or row.status != "connected" or not row.credential_ref:
            # Reported as a refusal, not `auth`: the account to reconnect is this one, not the caller's own.
            raise ProviderError("permanent", f"Reconnect the {account}, then try again.")
        return row

    def credentials() -> dict[str, Any]:
        with tenant_tx(tenant_id) as session:
            return vault.read(session, tenant_id, current(session).credential_ref)

    with tenant_tx(tenant_id) as session:
        row = current(session)
        return ConnectorContext(tenant_id=tenant_id, connection_id=row.id, provider=row.provider, environment=row.environment,
                                external_account_id=row.external_account_id, metadata=dict(row.metadata_json), credentials=credentials)


register_action(ActionSpec(
    name=DISPATCH, permission="read", risk_tier="R0", capability="shipping", input_model=Dispatch, is_write=False,
    description="Confirm from the carrier's own scans that a labelled parcel was handed over",
    resources=lambda payload: {"order": payload.order_id}))
register_connector(shippo.PROVIDER, DISPATCH, DispatchConnector())
register_action(ActionSpec(
    name=DELIVERY, permission="read", risk_tier="R0", capability="shipping", input_model=Delivery, is_write=False,
    description="Confirm from the carrier's own scans that a dispatched parcel was delivered",
    resources=lambda payload: {"order": payload.order_id}))
register_connector(shippo.PROVIDER, DELIVERY, DeliveryConnector())
