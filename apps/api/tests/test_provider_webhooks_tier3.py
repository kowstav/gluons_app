"""Signed webhooks from CJdropshipping, beehiiv, Ghost, Etsy and TikTok Shop through the real ingress.

Deliveries are built from each contract's provider-shaped sample, or by hand, and signed with the
documented scheme. They prove Gluons' verification, event naming, deduplication, shop checks and
data minimisation, not that a provider sent anything. TikTok Shop's scheme comes from a
third-party description, and Ghost's from Ghost's code; both are labelled as such in the contracts.
"""
from __future__ import annotations

import base64
import hmac
import json
import time
from dataclasses import replace

import pytest
from sqlalchemy import select

from gluons import provider_webhooks, vault
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Connection, ProviderWebhookEvent
from gluons.db.session import tenant_tx
from gluons.providers import accounts, webhooks

WHSEC = "whsec_" + base64.b64encode(b"etsy-and-beehiiv-test-secret-32b").decode()


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _simulator(owner, provider: str) -> tuple[str, str]:
    connection = accounts.connect_simulator(owner, provider)
    created = provider_webhooks.create_endpoint(owner, provider, connection_id=connection["id"])
    return created["id"], created["signing_secret"]


def _production(world, provider: str, credentials: dict, *, account: str = "acct-1") -> str:
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider=provider, environment="production",
                          external_account_id=account, account_display=f"{provider} (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, provider, credentials)))
    return connection_id


def _events(world, provider: str) -> list[ProviderWebhookEvent]:
    with tenant_tx(world.tenant_id) as db:
        return list(db.scalars(select(ProviderWebhookEvent).where(ProviderWebhookEvent.provider == provider)
                               .order_by(ProviderWebhookEvent.received_at)))


def _send(provider: str, endpoint_id: str, payload: dict, secret: str, **headers: str) -> dict:
    raw = json.dumps(payload).encode()
    signed = webhooks.sign(webhooks.get(provider).scheme, raw, secret, time.time())
    return provider_webhooks.receive(provider, endpoint_id, raw, {**headers, **signed})


def test_simulator_secrets_take_the_shape_each_scheme_verifies():
    assert webhooks.issue_secret("svix").startswith("whsec_")
    assert webhooks.issue_secret("standard_webhooks").startswith("whsec_")
    app_key, _, app_secret = webhooks.issue_secret("tiktok_shop").partition(":")
    assert app_key.startswith("gwsapp_") and app_secret.startswith("gws_")
    assert webhooks.issue_secret("cjdropshipping").startswith("gws_")


@pytest.mark.parametrize(("provider", "event_type", "obj", "expected"), [
    ("cjdropshipping", "order.update", {"cjOrderId": "SIM000000000001", "orderNumber": "gluons-abc", "orderStatus": "SHIPPED",
                                        "shippingAddress": "1 Secret Lane"},
     {"object": "order", "id": "SIM000000000001", "reference": "gluons-abc", "status": "SHIPPED"}),
    ("cjdropshipping", "stock.increase", {"vid-1": [{"vid": "vid-1", "storageNum": 4}], "vid-2": []},
     {"object": "stock", "variants": 2}),
    ("beehiiv", "subscription.created", {"id": "sub_sim1", "email": "reader@example.test", "status": "active",
                                         "subscription_tier": "free"},
     {"object": "subscription", "id": "sub_sim1", "status": "active", "tier": "free"}),
    ("ghost", "post.published", {"id": "6512f0c3a1b2c3d4e5f60718", "title": "Weekly drop"},
     {"object": "post", "id": "6512f0c3a1b2c3d4e5f60718", "status": "published"}),
    ("ghost", "member.added", {"id": "6512f0c3a1b2c3d4e5f60719", "email": "member@example.test", "name": "Asha",
                               "status": "free"},
     {"object": "member", "id": "6512f0c3a1b2c3d4e5f60719", "status": "free"}),
    ("etsy", "order.paid", {"shop_id": "90000001", "receipt_id": "4000001"},
     {"object": "order", "shop_id": "90000001", "receipt_id": "4000001"}),
    ("etsy", "inventory.out_of_stock", {"shop_id": "90000001", "listing_id": 930000001, "product_id": 77},
     {"object": "inventory", "shop_id": "90000001", "listing_id": 930000001, "product_id": 77}),
    ("tiktok_shop", "order_status_change", {"shop_id": "7000001", "order_id": "576000000000001", "order_status": "AWAITING_SHIPMENT",
                                            "buyer_email": "buyer@example.test"},
     {"object": "order_status_change", "order_id": "576000000000001", "order_status": "AWAITING_SHIPMENT"}),
])
def test_a_simulated_delivery_is_verified_named_and_kept_minimal(owner, world, provider, event_type, obj, expected):
    endpoint_id, _ = _simulator(owner, provider)
    accepted = provider_webhooks.simulate(owner, endpoint_id, event_type=event_type, obj=obj)
    assert accepted["status"] == "accepted" and accepted["environment"] == "simulator"
    [event] = _events(world, provider)
    assert event.event_type == event_type and event.summary == expected
    assert "example.test" not in json.dumps(event.summary) and "Secret Lane" not in json.dumps(event.summary)
    again = provider_webhooks.simulate(owner, endpoint_id, event_type=event_type, obj=obj)
    assert again["status"] == "duplicate" and len(_events(world, provider)) == 1


@pytest.mark.parametrize("event_type", ["post.added", "post.published", "post.unpublished", "post.deleted", "post.edited",
                                        "post.published.edited", "page.scheduled", "member.edited", "member.deleted",
                                        "site.changed"])
def test_ghost_event_names_are_read_from_what_changed(owner, world, event_type):
    endpoint_id, _ = _simulator(owner, "ghost")
    obj = {"id": "6512f0c3a1b2c3d4e5f60720", "status": "published" if event_type == "post.published.edited" else "draft"}
    assert provider_webhooks.simulate(owner, endpoint_id, event_type=event_type, obj=obj)["status"] == "accepted"
    assert _events(world, "ghost")[0].event_type == event_type


@pytest.mark.parametrize("provider", ["cjdropshipping", "beehiiv", "ghost", "etsy", "tiktok_shop"])
def test_a_tampered_or_unsigned_delivery_is_refused_before_parsing(owner, world, provider):
    endpoint_id, secret = _simulator(owner, provider)
    payload, _ = webhooks.get(provider).sample(webhooks.get(provider).recommended_events[0], {"id": "1"})
    raw = json.dumps(payload).encode()
    headers = webhooks.sign(webhooks.get(provider).scheme, raw, secret, time.time())
    with pytest.raises(GluonsError) as tampered:
        provider_webhooks.receive(provider, endpoint_id, raw + b" ", headers)
    assert tampered.value.code == "WEBHOOK_SIGNATURE_INVALID"
    with pytest.raises(GluonsError) as unsigned:
        provider_webhooks.receive(provider, endpoint_id, raw, {})
    assert unsigned.value.code == "WEBHOOK_SIGNATURE_INVALID" and _events(world, provider) == []


def test_cj_deliveries_are_checked_with_the_accounts_open_id(owner, world):
    missing = _production(world, "cjdropshipping", {"api_key": "CJ0000000@api@" + "0" * 32})
    with pytest.raises(GluonsError) as refused:
        provider_webhooks.create_endpoint(owner, "cjdropshipping", connection_id=missing)
    assert refused.value.code == "CONFIGURATION_REQUIRED"
    connection_id = _production(world, "cjdropshipping", {"api_key": "CJ0000001@api@" + "0" * 32, "open_id": "1234567890123"},
                                account="acct-2")
    created = provider_webhooks.create_endpoint(owner, "cjdropshipping", connection_id=connection_id)
    assert created["secret_source"] == "connection" and "signing_secret" not in created
    delivery = {"messageId": "7cceede817dc47ed9d3a0b2e1c3a7f01", "type": "LOGISTIC", "messageType": "UPDATE",
                "params": {"orderId": "SIM000000000002", "trackingStatus": 3, "trackingNumber": "SIMTRACK1"}}
    raw = json.dumps(delivery).encode()
    sign = base64.b64encode(hmac.new(b"1234567890123", raw, "sha256").digest()).decode()
    assert provider_webhooks.receive("cjdropshipping", created["id"], raw, {"sign": sign})["status"] == "accepted"
    [event] = _events(world, "cjdropshipping")
    assert event.event_type == "logistic.update" and event.external_event_id == delivery["messageId"]
    with pytest.raises(GluonsError):
        provider_webhooks.create_endpoint(owner, "cjdropshipping", connection_id=connection_id, signing_secret="pasted")


def test_tiktok_deliveries_use_the_shops_app_keys_and_must_name_that_shop(owner, world):
    connection_id = _production(world, "tiktok_shop", {"app_key": "6abc123", "app_secret": "s" * 40, "access_token": "t" * 40},
                                account="7000042")
    created = provider_webhooks.create_endpoint(owner, "tiktok_shop", connection_id=connection_id)
    payload = {"type": 12, "tts_notification_id": 7123456789, "shop_id": "7000042", "timestamp": int(time.time()),
               "data": {"return_id": "4035000000000001", "return_status": "RETURN_OR_REFUND_REQUEST_PENDING"}}
    assert _send("tiktok_shop", created["id"], payload, "6abc123:" + "s" * 40)["status"] == "accepted"
    [event] = _events(world, "tiktok_shop")
    assert event.event_type == "return_status_change" and event.external_event_id == "7123456789"
    other_shop = {**payload, "tts_notification_id": 7123456790, "shop_id": "7000099"}
    with pytest.raises(GluonsError) as mismatch:
        _send("tiktok_shop", created["id"], other_shop, "6abc123:" + "s" * 40)
    assert mismatch.value.code == "WEBHOOK_ACCOUNT_MISMATCH"
    unknown = {**payload, "tts_notification_id": 7123456791, "type": 99}
    assert _send("tiktok_shop", created["id"], unknown, "6abc123:" + "s" * 40)["status"] == "accepted"
    assert _events(world, "tiktok_shop")[-1].event_type == "type_99"


def test_etsy_takes_a_pasted_secret_and_uses_the_signed_webhook_id(owner, world):
    connection_id = _production(world, "etsy", {"access_token": "1." + "x" * 40}, account="90000042")
    with pytest.raises(GluonsError):
        provider_webhooks.create_endpoint(owner, "etsy", connection_id=connection_id, signing_secret="not-a-whsec")
    created = provider_webhooks.create_endpoint(owner, "etsy", connection_id=connection_id, signing_secret=WHSEC)
    payload = {"event_type": "order.paid", "shop_id": 90000042,
               "resource_url": "https://api.etsy.com/v3/application/shops/90000042/receipts/4000002"}
    raw = json.dumps(payload).encode()
    headers = webhooks.sign("standard_webhooks", raw, WHSEC, time.time())
    assert provider_webhooks.receive("etsy", created["id"], raw, headers)["status"] == "accepted"
    [event] = _events(world, "etsy")
    assert event.external_event_id == headers["webhook-id"] and event.summary["receipt_id"] == "4000002"
    retried = provider_webhooks.receive("etsy", created["id"], raw, webhooks.sign("standard_webhooks", raw, WHSEC, time.time()))
    assert retried["status"] == "duplicate"
    with pytest.raises(GluonsError) as mismatch:
        _send("etsy", created["id"], {**payload, "shop_id": 90000099}, WHSEC)
    assert mismatch.value.code == "WEBHOOK_ACCOUNT_MISMATCH"


def test_beehiiv_takes_its_svix_secret_and_uses_the_signed_uid(owner, world):
    connection_id = _production(world, "beehiiv", {"api_key": "b" * 64})
    created = provider_webhooks.create_endpoint(owner, "beehiiv", connection_id=connection_id, signing_secret=WHSEC)
    payload = {"event_type": "post.sent", "uid": "evt_00000000-0000-0000-0000-000000000001", "event_timestamp": int(time.time()),
               "data": {"id": "post_00000000-0000-0000-0000-000000000001", "status": "confirmed", "title": "Weekly drop"}}
    assert _send("beehiiv", created["id"], payload, WHSEC)["status"] == "accepted"
    [event] = _events(world, "beehiiv")
    assert event.external_event_id == payload["uid"] and event.summary == {
        "object": "post", "id": "post_00000000-0000-0000-0000-000000000001", "status": "confirmed"}


def test_the_catalog_reports_verified_webhooks_for_these_providers():
    for provider in ("cjdropshipping", "beehiiv", "ghost", "etsy", "tiktok_shop"):
        spec = webhooks.get(provider)
        assert spec is not None and spec.recommended_events and spec.instructions
