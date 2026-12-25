"""Webhook contracts for CJdropshipping, beehiiv, Ghost, Etsy and TikTok Shop.

The same rules as the Tier 1 contracts apply: an event's id, type and account come from signed
content only, and the summary keeps ids, statuses and amounts, never names, emails or addresses.
Etsy's `webhook-id` header is part of what Etsy signs, so it can serve as the event id. Ghost puts
no event name in a delivery, so the type is derived from what changed in the body. Etsy and TikTok
Shop name the shop in every delivery and are checked against the connected shop, because one app
secret can sign deliveries for several shops. Sources are recorded in
docs/research/provider_connectors_current.md.
"""
# ruff: noqa: S106  (secret_source and secret_pattern name where a secret comes from and its format, not a secret)
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from gluons.providers.webhook_specs import _dict, _scalar, _sim_id
from gluons.providers.webhooks import WebhookSpec, register

_WHSEC = r"^whsec_[A-Za-z0-9+/=]{20,200}$"
# beehiiv's docs never show the secret, so a bare base64 Svix secret is accepted too.
_SVIX_KEY_FORMAT = r"^(whsec_)?[A-Za-z0-9+/=]{20,200}$"


def _keep(source: dict[str, Any], **fields: str) -> dict[str, Any]:
    """Copy the named scalar fields under new names."""
    out: dict[str, Any] = {}
    for target, key in fields.items():
        value = source.get(key)
        if value is not None and not isinstance(value, dict | list):
            out[target] = _scalar(value)
    return out


def _epoch() -> int:
    return int(datetime.now(UTC).timestamp())


# --- CJdropshipping ----------------------------------------------------------------------------

_CJ_FIELDS: dict[str, dict[str, str]] = {
    "order": {"id": "cjOrderId", "reference": "orderNumber", "status": "orderStatus"},
    "logistic": {"id": "orderId", "status": "trackingStatus", "carrier": "trackingProvider", "tracking_number": "trackingNumber"},
    "product": {"id": "pid", "status": "productStatus"},
    "variant": {"id": "vid", "status": "variantStatus"},
    "ordersplit": {"id": "originalOrderId"},
    "makeup": {"id": "orderId", "status": "status", "amount": "amount"},
    "private_order": {"id": "orderId", "status": "status"},
    "wallet": {"id": "id", "order_id": "orderId", "status": "status", "amount": "amount", "currency": "currency"},
    "undelivered_order": {"id": "cjOrderCode", "status": "resendParcelState", "amount": "amount"},
    "dispute_info": {"id": "id", "status": "status"},
}


def _cj_type(payload: dict[str, Any], headers: Mapping[str, str]) -> str:
    kind, action = payload.get("type"), payload.get("messageType")
    if not isinstance(kind, str) or not isinstance(action, str):
        return ""
    return f"{kind.lower()}.{action.lower()}"


def _cj_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    kind = event_type.partition(".")[0]
    params = _dict(payload.get("params"))
    if kind == "stock":
        # Stock messages are keyed by variant id; the count is enough to know what to re-read.
        return {"object": "stock", "variants": len(params)}
    return {"object": kind, **_keep(params, **_CJ_FIELDS.get(kind, {"id": "id"}))}


def _cj_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    kind, _, action = event_type.partition(".")
    return {"messageId": _sim_id("msg", event_type, obj), "type": kind.upper(), "messageType": action.upper(),
            "params": obj}, {}


register(WebhookSpec(
    provider="cjdropshipping", scheme="cjdropshipping", secret_source="connection",
    event_type=_cj_type,
    event_id=lambda payload, headers: payload.get("messageId"),
    summarize=_cj_summary,
    connection_secret=lambda credentials: credentials.get("open_id") if isinstance(credentials.get("open_id"), str) else None,
    recommended_events=("order.order_connnected", "order.update", "logistic.insert", "logistic.update", "stock.increase",
                        "variant.update"),
    instructions="CJ turns webhooks on through its API (webhook/set), one HTTPS URL per topic. Register this URL for the order, "
                 "logistics and stock topics. Gluons checks each delivery with your account's openId.",
    notes=("CJ does not resend a failed delivery and may deliver out of order, so reconcile missed changes from CJ's order list.",
           "CJ's docs spell `ORDER_CONNNECTED` with three Ns and disagree on the stock message type; Gluons records the type as sent.",
           "The connection must store the openId from CJ's access token response; until then this webhook cannot be added."),
    sample=_cj_sample,
))


# --- beehiiv -----------------------------------------------------------------------------------

def _beehiiv_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = _dict(payload.get("data"))
    return {"object": event_type.partition(".")[0], **_keep(data, id="id", status="status", tier="subscription_tier")}


register(WebhookSpec(
    provider="beehiiv", scheme="svix", secret_source="provider", secret_pattern=_SVIX_KEY_FORMAT,
    event_type=lambda payload, headers: str(payload.get("event_type", "")),
    event_id=lambda payload, headers: payload.get("uid"),
    summarize=_beehiiv_summary,
    recommended_events=("post.sent", "post.updated", "subscription.created", "subscription.confirmed", "subscription.deleted",
                        "subscription.upgraded", "subscription.downgraded"),
    instructions="In beehiiv, open Settings > Webhooks, add this URL for the listed events, then paste the endpoint's "
                 "signing secret here. Webhooks need the Lite plan or above.",
    notes=("beehiiv sends through Svix and documents only the svix-* headers; Gluons follows Svix's whsec_ scheme. "
           "Confirm with a real delivery.",),
    sample=lambda event_type, obj: ({"event_type": event_type, "uid": _sim_id("evt", event_type, obj), "event_timestamp": _epoch(),
                                     "data": obj}, {}),
))


# --- Ghost -------------------------------------------------------------------------------------

_GHOST_RESOURCES = ("post", "page", "member", "tag")


def _ghost_parts(payload: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    for resource in _GHOST_RESOURCES:
        body = payload.get(resource)
        if isinstance(body, dict):
            return resource, _dict(body.get("current")), _dict(body.get("previous"))
    return "site", {}, {}


def _ghost_type(payload: dict[str, Any], headers: Mapping[str, str]) -> str:
    """Ghost's event name is set on the webhook, not sent, so it is read from what changed."""
    resource, current, previous = _ghost_parts(payload)
    if resource == "site":
        return "site.changed"
    if previous and not current:
        return f"{resource}.deleted"
    if current and not previous:
        return f"{resource}.added"
    if resource in ("post", "page") and "status" in previous:
        before, after = previous.get("status"), current.get("status")
        if after == "published":
            return f"{resource}.published"
        if before == "published":
            return f"{resource}.unpublished"
        if after == "scheduled":
            return f"{resource}.scheduled"
        if before == "scheduled":
            return f"{resource}.unscheduled"
    if resource in ("post", "page") and current.get("status") == "published":
        return f"{resource}.published.edited"
    return f"{resource}.edited"


def _ghost_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    resource, current, previous = _ghost_parts(payload)
    if resource == "site":
        return {"object": "site"}
    return {"object": resource, **_keep(current or previous, id="id", status="status")}


def _ghost_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    resource, _, action = event_type.partition(".")
    if resource == "site":
        return {}, {}
    stamp = datetime.now(UTC).isoformat()
    shapes = {"added": (obj, {}), "deleted": ({}, obj),
              "published": ({**obj, "status": "published"}, {"status": "draft"}),
              "unpublished": ({**obj, "status": "draft"}, {"status": "published"}),
              "scheduled": ({**obj, "status": "scheduled"}, {"status": "draft"}),
              "unscheduled": ({**obj, "status": "draft"}, {"status": "scheduled"})}
    current, previous = shapes.get(action, (obj, {"updated_at": stamp}))
    return {resource: {"current": current, "previous": previous}}, {}


register(WebhookSpec(
    provider="ghost", scheme="ghost", secret_source="gluons",
    event_type=_ghost_type,
    summarize=_ghost_summary,
    recommended_events=("post.published", "post.unpublished", "post.deleted", "member.added", "member.edited", "member.deleted"),
    instructions="In Ghost Admin, open Settings > Advanced > Integrations and add a custom integration. Add one webhook for "
                 "each listed event with this URL and the secret shown once below.",
    notes=("Ghost does not send the event name, so Gluons reads it from what changed in the delivery.",
           "Ghost's docs do not describe the signature; Gluons follows the X-Ghost-Signature scheme Ghost's code sends. "
           "Confirm with a real delivery on your Ghost version."),
    sample=_ghost_sample,
))


# --- Etsy --------------------------------------------------------------------------------------

_RECEIPT = re.compile(r"/receipts/(\d{1,20})(?:$|[/?])")


def _etsy_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    summary = {"object": event_type.partition(".")[0],
               **_keep(payload, shop_id="shop_id", listing_id="listing_id", product_id="product_id")}
    receipt = _RECEIPT.search(str(payload.get("resource_url") or ""))
    if receipt:
        summary["receipt_id"] = receipt.group(1)
    return summary


def _etsy_shop(payload: dict[str, Any], headers: Mapping[str, str]) -> str | None:
    shop = payload.get("shop_id")
    return str(shop) if isinstance(shop, str | int) and not isinstance(shop, bool) else None


def _etsy_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    shop = str(obj.get("shop_id", "90000001"))
    kind = event_type.partition(".")[0]
    payload: dict[str, Any] = {"event_type": event_type, "shop_id": shop}
    if kind == "order":
        payload["resource_url"] = f"https://api.etsy.com/v3/application/shops/{shop}/receipts/{obj.get('receipt_id', '1')}"
    else:
        listing = obj.get("listing_id", 930000001)
        payload.update(listing_id=listing, resource_url=f"https://api.etsy.com/v3/application/listings/{listing}")
        if kind == "inventory":
            payload["product_id"] = obj.get("product_id", 1)
    return payload, {}


register(WebhookSpec(
    provider="etsy", scheme="standard_webhooks", secret_source="provider", secret_pattern=_WHSEC,
    event_type=lambda payload, headers: str(payload.get("event_type", "")),
    # Etsy signs `webhook-id` with the body and calls it the call's id "even on retries" (Standard Webhooks).
    event_id=lambda payload, headers: headers.get("webhook-id"),
    account_id=_etsy_shop,
    summarize=_etsy_summary,
    recommended_events=("order.paid", "order.canceled", "order.shipped", "inventory.updated", "inventory.out_of_stock",
                        "listing.updated"),
    instructions="In Etsy's Developer Portal, open your app's Webhook portal, add this URL for the listed events, then paste "
                 "the endpoint's signing secret here.",
    notes=("Order events carry the receipt only inside resource_url; Gluons reads the receipt id from it.",),
    sample=_etsy_sample,
))


# --- TikTok Shop -------------------------------------------------------------------------------

TIKTOK_EVENT_TYPES = {
    1: "order_status_change", 3: "recipient_address_update", 4: "package_update", 5: "product_status_change",
    6: "seller_deauthorization", 7: "upcoming_authorization_expiration", 11: "cancellation_status_change",
    12: "return_status_change", 15: "product_information_change", 16: "product_creation", 27: "inventory_status_change",
    50: "sku_status_change", 64: "aftersales_request_status_update", 67: "refund_success", 71: "inventory_changed_by_shop",
}
_TIKTOK_CODES = {name: code for code, name in TIKTOK_EVENT_TYPES.items()}
_TIKTOK_FIELDS = ("order_id", "order_status", "product_id", "sku_id", "status", "return_id", "return_status", "cancel_id",
                  "cancel_status", "package_id", "update_time")


def _tiktok_type(payload: dict[str, Any], headers: Mapping[str, str]) -> str:
    code = payload.get("type")
    if isinstance(code, bool) or not isinstance(code, int):
        return ""
    return TIKTOK_EVENT_TYPES.get(code, f"type_{code}")


def _text(value: Any) -> str | None:
    return str(value) if isinstance(value, str | int) and not isinstance(value, bool) and str(value) else None


def _tiktok_summary(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"object": event_type, **_keep(_dict(payload.get("data")), **{name: name for name in _TIKTOK_FIELDS})}


def _tiktok_secret(credentials: dict[str, Any]) -> str | None:
    app_key, app_secret = credentials.get("app_key"), credentials.get("app_secret")
    if isinstance(app_key, str) and app_key and isinstance(app_secret, str) and app_secret:
        return f"{app_key}:{app_secret}"
    return None


def _tiktok_sample(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    code = _TIKTOK_CODES.get(event_type) or int(event_type.removeprefix("type_") or 0)
    data = {key: value for key, value in obj.items() if key != "shop_id"}
    return {"type": code, "tts_notification_id": _sim_id("ntf", event_type, obj), "shop_id": str(obj.get("shop_id", "7000001")),
            "timestamp": _epoch(), "data": data}, {}


register(WebhookSpec(
    provider="tiktok_shop", scheme="tiktok_shop", secret_source="connection",
    event_type=_tiktok_type,
    event_id=lambda payload, headers: _text(payload.get("tts_notification_id")),
    account_id=lambda payload, headers: _text(payload.get("shop_id")),
    summarize=_tiktok_summary,
    connection_secret=_tiktok_secret,
    recommended_events=("order_status_change", "cancellation_status_change", "return_status_change", "product_status_change",
                        "inventory_status_change", "seller_deauthorization"),
    instructions="In TikTok Shop Partner Center, set this URL as the webhook address for the listed events. Gluons checks each "
                 "delivery with the app key and secret stored with this shop's connection.",
    notes=("TikTok's own pages could not be read. The signing rule and event codes come from a third-party description of "
           "TikTok's docs; confirm them in Partner Center before relying on them.",
           "Nothing time-bound is signed, so a replay is caught only by its notification id."),
    sample=_tiktok_sample,
))
