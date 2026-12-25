"""Webhook contracts for the Tier 1 providers: money, tax, booking and messaging.

Each contract reads an event's id, type and account from the signed body only. A header outside
the signature (Razorpay's event id, Lemon Squeezy's event name, Klaviyo's webhook id) is never
used: a replayed body with a new header would otherwise count as a new event. Without a signed
event id, the body hash is the event's key. Each contract keeps only a minimal summary (object, id, status, amount, currency, mode). Names, emails, addresses and
message content stay out of the summary and out of any run that the event starts. Payload
shapes come from each provider's documentation; see docs/research/provider_connectors_current.md.
"""
# ruff: noqa: S106  (secret_source and secret_pattern name where a secret comes from and its format, not a secret)
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from gluons.providers.webhooks import WebhookSpec, register

_SUMMARY_KEYS = ("object", "id", "status", "amount", "amount_total", "total", "currency", "livemode", "test_mode")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _scalar(value: Any) -> Any:
    if isinstance(value, bool | int | float) or value is None:
        return value
    return str(value)[:120]


def _pick(source: dict[str, Any], **renames: str) -> dict[str, Any]:
    """Copy whitelisted scalar fields only."""
    out: dict[str, Any] = {}
    for key in _SUMMARY_KEYS:
        if key in source and not isinstance(source[key], dict | list):
            out[key] = _scalar(source[key])
    for target, key in renames.items():
        value = source.get(key)
        if value is not None and not isinstance(value, dict | list):
            out[target] = _scalar(value)
    return out


def _sim_id(prefix: str, event_type: str, obj: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps([event_type, obj], sort_keys=True).encode()).hexdigest()[:24]
    return f"{prefix}_sim{digest}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


# --- Stripe ----------------------------------------------------------------------------------

def _stripe_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    obj = _dict(_dict(payload.get("data")).get("object"))
    return {**_pick(obj, payment="payment_intent"), "livemode": bool(payload.get("livemode"))}


register(WebhookSpec(
    provider="stripe", scheme="stripe", secret_source="provider", secret_pattern=r"^whsec_[A-Za-z0-9]{16,200}$",
    event_type=lambda payload, headers: str(payload.get("type", "")),
    event_id=lambda payload, headers: payload.get("id"),
    account_id=lambda payload, headers: payload.get("account"),
    summarize=_stripe_summary,
    recommended_events=("checkout.session.completed", "payment_intent.succeeded", "payment_intent.payment_failed",
                        "invoice.payment_failed", "charge.refunded", "charge.dispute.created", "charge.dispute.closed",
                        "customer.subscription.updated", "customer.subscription.deleted"),
    instructions="In Stripe Workbench, add this URL as an event destination for the listed events, then paste its whsec_ signing secret here.",
    sample=lambda event_type, obj: ({"id": _sim_id("evt", event_type, obj), "object": "event", "type": event_type,
                                     "livemode": False, "created": int(datetime.now(UTC).timestamp()),
                                     "data": {"object": obj}}, {}),
))


# --- Paddle Billing --------------------------------------------------------------------------

def _paddle_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = _dict(payload.get("data"))
    totals = _dict(_dict(data.get("details")).get("totals"))
    summary = _pick(data, currency="currency_code", payment="transaction_id")
    if "total" in totals:
        summary["amount"] = _scalar(totals["total"])
    return summary


register(WebhookSpec(
    provider="paddle", scheme="paddle", secret_source="provider", secret_pattern=r"^pdl_ntfset_[A-Za-z0-9_]{10,200}$",
    event_type=lambda payload, headers: str(payload.get("event_type", "")),
    event_id=lambda payload, headers: payload.get("event_id"),
    summarize=_paddle_summary,
    recommended_events=("transaction.completed", "transaction.payment_failed", "subscription.updated",
                        "subscription.past_due", "subscription.canceled", "adjustment.created", "adjustment.updated"),
    instructions="In Paddle, create a notification destination with this URL for the listed events, then paste its secret key here.",
    sample=lambda event_type, obj: ({"event_id": _sim_id("evt", event_type, obj), "event_type": event_type,
                                     "occurred_at": _now(), "notification_id": _sim_id("ntf", event_type, obj),
                                     "data": obj}, {}),
))


# --- Lemon Squeezy ---------------------------------------------------------------------------

def _lemon_type(payload: dict[str, Any], headers: Mapping[str, str]) -> str:
    return str(_dict(payload.get("meta")).get("event_name") or "")


def _lemon_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = _dict(payload.get("data"))
    summary = _pick(_dict(data.get("attributes")))
    summary.update(object=_scalar(data.get("type")), id=_scalar(data.get("id")),
                   test_mode=bool(_dict(payload.get("meta")).get("test_mode")))
    return summary


register(WebhookSpec(
    provider="lemon_squeezy", scheme="lemon_squeezy", secret_source="gluons",
    event_type=_lemon_type,
    summarize=_lemon_summary,
    recommended_events=("order_created", "order_refunded", "subscription_payment_failed", "subscription_updated",
                        "subscription_cancelled", "license_key_created", "license_key_updated"),
    instructions="In Lemon Squeezy, add a webhook with this URL and the signing secret shown once below, for the listed events.",
    sample=lambda event_type, obj: ({"meta": {"event_name": event_type, "test_mode": True},
                                     "data": {"type": obj.get("type", "orders"), "id": str(obj.get("id", "1")),
                                              "attributes": {k: v for k, v in obj.items() if k not in ("type", "id")}}}, {}),
))


# --- Razorpay --------------------------------------------------------------------------------

_RAZORPAY_ENTITIES = ("payment_link", "refund", "dispute", "subscription", "payment", "order", "settlement")


def _razorpay_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    inner = _dict(payload.get("payload"))
    for key in _RAZORPAY_ENTITIES:
        entity = _dict(_dict(inner.get(key)).get("entity"))
        if entity:
            return {**_pick(entity, payment="payment_id"), "object": key}
    return {}


register(WebhookSpec(
    provider="razorpay", scheme="razorpay", secret_source="gluons",
    event_type=lambda payload, headers: str(payload.get("event", "")),
    account_id=lambda payload, headers: payload.get("account_id"),
    summarize=_razorpay_summary,
    recommended_events=("payment.captured", "payment.failed", "payment_link.paid", "refund.processed", "payment.dispute.created", "payment.dispute.lost",
                        "subscription.charged", "subscription.halted", "settlement.processed"),
    instructions="In the Razorpay Dashboard, add a webhook with this URL and the secret shown once below, for the listed events.",
    sample=lambda event_type, obj: ({"entity": "event", "event": event_type, "contains": [event_type.split(".")[0]],
                                     "created_at": int(datetime.now(UTC).timestamp()),
                                     "payload": {event_type.split(".")[0]: {"entity": obj}}},
                                    {"X-Razorpay-Event-Id": _sim_id("evt", event_type, obj)}),
))


# --- Cal.com ---------------------------------------------------------------------------------

def _calcom_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    booking = _dict(payload.get("payload"))
    return {"object": "booking", **_pick(booking, id="uid", event_type_id="eventTypeId")}


register(WebhookSpec(
    provider="calcom", scheme="calcom", secret_source="gluons",
    event_type=lambda payload, headers: str(payload.get("triggerEvent", "")),
    summarize=_calcom_summary,
    recommended_events=("BOOKING_CREATED", "BOOKING_RESCHEDULED", "BOOKING_CANCELLED", "BOOKING_PAID"),
    instructions="In Cal.com settings, add a webhook with this URL and the secret shown once below. A webhook without a secret is rejected.",
    sample=lambda event_type, obj: ({"triggerEvent": event_type, "createdAt": _now(), "payload": obj}, {}),
))


# --- Klaviyo ---------------------------------------------------------------------------------

def _klaviyo_item(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    return _dict(data[0]) if isinstance(data, list) and data else _dict(data)


register(WebhookSpec(
    provider="klaviyo", scheme="klaviyo", secret_source="gluons",
    event_type=lambda payload, headers: str(_klaviyo_item(payload).get("type") or "klaviyo.event"),
    summarize=lambda event_type, payload: {"object": _scalar(_klaviyo_item(payload).get("type")),
                                           "id": _scalar(_klaviyo_item(payload).get("id"))},
    instructions="Klaviyo system webhooks need Advanced KDP or an app partnership. Create one through the Webhooks API with this URL and the secret shown once below.",
    notes=("Klaviyo's documented signing text and sample code disagree; confirm with a real delivery before relying on it.",),
    sample=lambda event_type, obj: ({"data": [{"type": event_type, "id": str(obj.get("id", "1")), "attributes": {}}]}, {}),
))
