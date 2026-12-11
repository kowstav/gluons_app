"""Webhook contracts for Printify, Shippo and Loop Returns.

The rules match the other contracts: an event's id, type and account come from signed content only,
and the summary keeps ids, statuses and amounts, never names, emails, addresses or label links.

- Printify's secret is chosen when the webhook is created, so Gluons issues it.
- Shippo issues its HMAC secret on request, and Loop shows its secret in Loop Admin; the owner
  pastes either one.
- One Printify token can reach several shops, so the shop is recorded, not matched.
- A Loop API key belongs to one shop, so Loop deliveries must name the connected shop.
- Shiprocket has no contract: no readable source documents its payload or token header.

Sources are recorded in docs/research/provider_connectors_current.md.
"""
# ruff: noqa: S106  (secret_source and secret_pattern name where a secret comes from and its format, not a secret)
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from gluons.providers.webhook_specs import _dict, _sim_id
from gluons.providers.webhook_specs_tier3 import _keep, _text
from gluons.providers.webhooks import WebhookSpec, register

# --- Printify ----------------------------------------------------------------------------------


def _printify_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    resource = _dict(payload.get("resource"))
    data = _dict(resource.get("data"))
    summary = {"object": str(resource.get("type") or event_type.partition(":")[0]),
               **_keep(resource, id="id"), **_keep(data, shop_id="shop_id", status="status")}
    carrier = _dict(data.get("carrier"))
    return {**summary, **_keep(carrier, carrier="code", tracking_number="tracking_number")}


def _printify_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    data = {key: value for key, value in obj.items() if key != "id"}
    data.setdefault("shop_id", 815256)
    return {"id": _sim_id("evt", event_type, obj), "type": event_type,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S+00:00"),
            "resource": {"id": str(obj.get("id", "5a96f649b2439217d070f507")), "type": event_type.partition(":")[0],
                         "data": data}}, {}


register(WebhookSpec(
    provider="printify", scheme="printify", secret_source="gluons",
    event_type=lambda payload, headers: str(payload.get("type", "")),
    event_id=lambda payload, headers: _text(payload.get("id")),
    summarize=_printify_summary,
    recommended_events=("order:updated", "order:sent-to-production", "order:shipment:created", "order:shipment:delivered",
                        "order:line-item:canceled", "shop:disconnected"),
    instructions="Printify's docs create webhooks through its API: POST /v1/shops/{shop_id}/webhooks.json with each topic, "
                 "this URL and the secret shown once below. Add one webhook for each listed topic.",
    notes=("Printify retries a failed delivery up to 3 times, then blocks the webhook for an hour.",
           "One Printify token can reach several shops, so the shop is recorded with each event rather than matched."),
    sample=_printify_sample,
))


# --- Shippo ------------------------------------------------------------------------------------

def _shippo_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    summary: dict[str, Any] = {"test_mode": bool(payload.get("test"))}
    if not isinstance(data, dict):
        # Batch events carry only a sentence.
        return {"object": "batch", **summary}
    if event_type == "track_updated":
        status = _dict(data.get("tracking_status"))
        return {"object": "track", **_keep(data, carrier="carrier", tracking_number="tracking_number"),
                **_keep(status, status="status", substatus="substatus"), **summary}
    if event_type.startswith("transaction_"):
        return {"object": "transaction", **_keep(data, id="object_id", state="object_state", status="status",
                                                  tracking_number="tracking_number", tracking_status="tracking_status"),
                **summary}
    return {"object": event_type, **_keep(data, request_id="request_id", status="status", shipment_id="shipment_id",
                                          transaction_id="transaction_id", tracking_number="tracking_number",
                                          dry_run="dry_run"), **summary}


def _shippo_event_id(payload: dict[str, Any], headers: Mapping[str, str]) -> str | None:
    """Only automated label results carry an id Shippo tells you to deduplicate on; others use the body hash."""
    if payload.get("event") == "automations_label_resolved":
        return _text(_dict(payload.get("data")).get("request_id"))
    return None


def _shippo_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    if event_type.startswith("batch_"):
        return {"event": event_type, "test": True, "data": "batch # created"}, {}
    if event_type == "track_updated":
        # Same input, same body: a repeated simulation is a retry, not a new tracking update.
        status = {"object_id": _sim_id("trk", event_type, obj), "status": obj.get("status", "TRANSIT"),
                  **({"status_date": obj["status_date"]} if "status_date" in obj else {})}
        data = {"carrier": obj.get("carrier", "usps"), "tracking_number": obj.get("tracking_number", "SHIPPO_TRANSIT"),
                "tracking_status": status, "address_to": obj.get("address_to", {})}
        return {"event": event_type, "test": True, "data": data}, {}
    return {"event": event_type, "test": True, "data": obj}, {}


register(WebhookSpec(
    provider="shippo", scheme="shippo", secret_source="provider", secret_pattern=r"^[\x21-\x7e]{8,256}$",
    event_type=lambda payload, headers: str(payload.get("event", "")),
    event_id=_shippo_event_id,
    summarize=_shippo_summary,
    recommended_events=("track_updated", "transaction_created", "transaction_updated"),
    instructions="Ask Shippo for HMAC webhook signing (your account manager or Shippo sales). Shippo's docs say it can take up "
                 "to 10 business days. Then add this URL for the listed events under Settings > API > Webhooks, in the same "
                 "mode as this connection, and paste the secret Shippo sends you.",
    notes=("Shippo's docs show the signature only as the variable HTTP_SHIPPO_AUTH_SIGNATURE; Gluons reads the "
           "Shippo-Auth-Signature header. Confirm with a real delivery.",
           "Shippo retries only twice and states no timestamp tolerance; Gluons allows 300 seconds, so reconcile missed "
           "tracking from Shippo's API.",
           "Each event records whether Shippo sent it in test mode."),
    sample=_shippo_sample,
))


# --- Loop Returns ------------------------------------------------------------------------------

def _loop_type(payload: dict[str, Any], headers: Mapping[str, str]) -> str:
    trigger, topic = payload.get("trigger"), payload.get("topic")
    if isinstance(trigger, str) and trigger:
        return trigger
    return topic if isinstance(topic, str) else ""


def _loop_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"object": str(payload.get("topic") or event_type.partition(".")[0]),
            **_keep(payload, id="id", state="state", status="status", currency="currency", total="total", refund="refund",
                    shop_id="shop_id")}


def _loop_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    topic = "return.processing" if event_type == "return.processing.failed" else event_type.rpartition(".")[0]
    return {"topic": topic, "trigger": event_type, "shop_id": obj.get("shop_id", 41001), "id": str(obj.get("id", "1673")),
            **{key: value for key, value in obj.items() if key not in ("id", "shop_id")}}, {}


register(WebhookSpec(
    provider="loop_returns", scheme="loop_returns", secret_source="provider", secret_pattern=r"^[\x21-\x7e]{16,256}$",
    event_type=_loop_type,
    account_id=lambda payload, headers: _text(payload.get("shop_id")),
    summarize=_loop_summary,
    recommended_events=("return.created", "return.updated", "return.closed", "return.processing.failed"),
    instructions="In Loop Admin, open Settings > Developers, add this URL for each listed trigger and set it Active, then paste "
                 "the webhook secret shown on the Developer Tools page here.",
    notes=("Loop sends no event id, so the body hash deduplicates Loop's at-least-once retries.",
           "When Loop's secret is rotated, Loop keeps signing with the older secret until it expires; before then, add a "
           "new Gluons endpoint with the new secret and point Loop's webhooks at its URL.",
           "Loop's return-topic page mentions escaping slashes before hashing, while its validation page hashes the raw "
           "body; Gluons verifies the raw body. Confirm with a real delivery."),
    sample=_loop_sample,
))
