"""Signed webhooks from Printify, Shippo and Loop Returns through the real ingress.

Deliveries come from each contract's provider-shaped sample, or are built by hand, and are signed
with the documented scheme. They prove Gluons' verification, event naming, deduplication, shop
checks and data minimisation, not that a provider sent anything. Shippo's header name is inferred
from its docs' sample variable, and Shiprocket has no contract because no readable source
documents its payload.
"""
from __future__ import annotations

import base64
import hashlib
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

PASTED = "provider-issued-secret-0123456789abcdef"


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _simulator(owner, provider: str) -> str:
    connection = accounts.connect_simulator(owner, provider)
    return provider_webhooks.create_endpoint(owner, provider, connection_id=connection["id"])["id"]


def _production(world, provider: str, *, account: str = "acct-1", environment: str = "production") -> str:
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider=provider, environment=environment,
                          external_account_id=account, account_display=f"{provider} (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, provider, {"api_key": "k" * 40})))
    return connection_id


def _events(world, provider: str) -> list[ProviderWebhookEvent]:
    with tenant_tx(world.tenant_id) as db:
        return list(db.scalars(select(ProviderWebhookEvent).where(ProviderWebhookEvent.provider == provider)
                               .order_by(ProviderWebhookEvent.received_at)))


def _send(provider: str, endpoint_id: str, payload: dict, secret: str, now: float | None = None) -> dict:
    raw = json.dumps(payload).encode()
    headers = webhooks.sign(webhooks.get(provider).scheme, raw, secret, now or time.time())
    return provider_webhooks.receive(provider, endpoint_id, raw, headers)


@pytest.mark.parametrize(("provider", "event_type", "obj", "expected"), [
    ("printify", "order:shipment:created",
     {"id": "5a96f649b2439217d070f507", "shop_id": 815256, "carrier": {"code": "usps", "tracking_number": "9400100000000000000001",
                                                                        "tracking_url": "https://tools.usps.com/x"},
      "address_to": {"first_name": "Asha", "email": "buyer@example.test"}},
     {"object": "order", "id": "5a96f649b2439217d070f507", "shop_id": 815256, "carrier": "usps",
      "tracking_number": "9400100000000000000001"}),
    ("printify", "order:updated", {"id": "5a96f649b2439217d070f508", "shop_id": 815256, "status": "in-production"},
     {"object": "order", "id": "5a96f649b2439217d070f508", "shop_id": 815256, "status": "in-production"}),
    ("shippo", "track_updated", {"carrier": "usps", "tracking_number": "SHIPPO_DELIVERED", "status": "DELIVERED",
                                 "address_to": {"city": "Secret City", "zip": "12345"}},
     {"object": "track", "carrier": "usps", "tracking_number": "SHIPPO_DELIVERED", "status": "DELIVERED", "test_mode": True}),
    ("shippo", "transaction_updated", {"object_id": "915d94940ea54c3a80cbfa328722f5a1", "object_owner": "owner@example.test",
                                       "object_state": "VALID", "status": "SUCCESS", "tracking_number": "9205590164917312751089",
                                       "tracking_status": "TRANSIT", "label_url": "https://shippo-delivery.example.test/label.pdf"},
     {"object": "transaction", "id": "915d94940ea54c3a80cbfa328722f5a1", "state": "VALID", "status": "SUCCESS",
      "tracking_number": "9205590164917312751089", "tracking_status": "TRANSIT", "test_mode": True}),
    ("shippo", "batch_created", {}, {"object": "batch", "test_mode": True}),
    ("loop_returns", "return.created", {"id": "1673", "state": "open", "currency": "USD", "total": "54.00",
                                         "customer": "buyer@example.test", "address": {"address1": "1 Secret Lane"}},
     {"object": "return", "id": "1673", "state": "open", "currency": "USD", "total": "54.00", "shop_id": 41001}),
])
def test_a_simulated_delivery_is_verified_named_and_kept_minimal(owner, world, provider, event_type, obj, expected):
    endpoint_id = _simulator(owner, provider)
    accepted = provider_webhooks.simulate(owner, endpoint_id, event_type=event_type, obj=obj)
    assert accepted["status"] == "accepted" and accepted["environment"] == "simulator"
    [event] = _events(world, provider)
    assert event.event_type == event_type and event.summary == expected
    stored = json.dumps(event.summary)
    assert "example.test" not in stored and "Secret" not in stored and "Asha" not in stored
    assert provider_webhooks.simulate(owner, endpoint_id, event_type=event_type, obj=obj)["status"] == "duplicate"


@pytest.mark.parametrize("provider", ["printify", "shippo", "loop_returns"])
def test_a_tampered_or_unsigned_delivery_is_refused_before_parsing(owner, world, provider):
    connection = accounts.connect_simulator(owner, provider)
    created = provider_webhooks.create_endpoint(owner, provider, connection_id=connection["id"])
    spec = webhooks.get(provider)
    payload, _ = spec.sample(spec.recommended_events[0], {"id": "1"})
    raw = json.dumps(payload).encode()
    headers = webhooks.sign(spec.scheme, raw, created["signing_secret"], time.time())
    for body, sent in ((raw + b" ", headers), (raw, {})):
        with pytest.raises(GluonsError) as refused:
            provider_webhooks.receive(provider, created["id"], body, sent)
        assert refused.value.code == "WEBHOOK_SIGNATURE_INVALID"
    assert _events(world, provider) == []


def test_printify_uses_a_gluons_secret_and_records_any_shop_the_token_reaches(owner, world):
    connection_id = _production(world, "printify")
    with pytest.raises(GluonsError):
        provider_webhooks.create_endpoint(owner, "printify", connection_id=connection_id, signing_secret="pasted")
    created = provider_webhooks.create_endpoint(owner, "printify", connection_id=connection_id)
    secret = created["signing_secret"]
    for shop in (815256, 815257):
        payload = {"id": f"653b6be8-2ff7-4ab5-a7a6-6889a8b3d{shop}", "type": "order:sent-to-production",
                   "created_at": "2026-12-12 09:00:00+00:00",
                   "resource": {"id": "5a96f649b2439217d070f507", "type": "order", "data": {"shop_id": shop}}}
        raw = json.dumps(payload).encode()
        documented = {"X-Pfy-Signature": "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()}
        assert provider_webhooks.receive("printify", created["id"], raw, documented)["status"] == "accepted"
    events = _events(world, "printify")
    assert [e.summary["shop_id"] for e in events] == [815256, 815257]
    assert events[0].external_event_id == "653b6be8-2ff7-4ab5-a7a6-6889a8b3d815256"


def test_shippo_takes_its_pasted_secret_and_labels_test_and_live_events(owner, world):
    connection_id = _production(world, "shippo")
    with pytest.raises(GluonsError):
        provider_webhooks.create_endpoint(owner, "shippo", connection_id=connection_id, signing_secret="short")
    created = provider_webhooks.create_endpoint(owner, "shippo", connection_id=connection_id, signing_secret=PASTED)
    live = {"event": "track_updated", "test": False,
            "data": {"carrier": "usps", "tracking_number": "9400100000000000000002",
                     "tracking_status": {"object_id": "a1", "status": "TRANSIT", "status_date": "2026-12-12T09:00:00Z"}}}
    raw = json.dumps(live).encode()
    t = str(int(time.time()))
    documented = {"Shippo-Auth-Signature": f"t={t},v1=" + hmac.new(PASTED.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()}
    assert provider_webhooks.receive("shippo", created["id"], raw, documented)["status"] == "accepted"
    assert _events(world, "shippo")[0].summary["test_mode"] is False
    with pytest.raises(GluonsError) as stale:
        _send("shippo", created["id"], {**live, "data": {**live["data"], "tracking_status": {"object_id": "a2"}}}, PASTED,
              now=time.time() - 3600)
    assert stale.value.code == "WEBHOOK_SIGNATURE_INVALID"


def test_shippo_label_automation_results_deduplicate_on_request_id(owner, world):
    endpoint_id = _simulator(owner, "shippo")
    first = {"request_id": "req_01", "status": "purchased", "transaction_id": "t1", "label_url": "https://x.example.test/l.pdf"}
    provider_webhooks.simulate(owner, endpoint_id, event_type="automations_label_resolved", obj=first)
    again = provider_webhooks.simulate(owner, endpoint_id, event_type="automations_label_resolved",
                                       obj={**first, "evaluated_at": "2026-12-12T09:00:01Z"})
    assert again["status"] == "duplicate"
    [event] = _events(world, "shippo")
    assert event.external_event_id == "req_01" and "label_url" not in event.summary


def test_loop_takes_its_pasted_secret_must_name_the_shop_and_dedupes_retries(owner, world):
    connection_id = _production(world, "loop_returns", account="41001")
    created = provider_webhooks.create_endpoint(owner, "loop_returns", connection_id=connection_id, signing_secret=PASTED)
    closed = {"topic": "return", "trigger": "return.closed", "shop_id": 41001, "id": "1674", "state": "closed",
              "currency": "USD", "total": "20.00", "refund": "20.00"}
    raw = json.dumps(closed).encode()
    documented = {"X-Loop-Signature": base64.b64encode(hmac.new(PASTED.encode(), raw, hashlib.sha256).digest()).decode()}
    assert provider_webhooks.receive("loop_returns", created["id"], raw, documented)["status"] == "accepted"
    assert provider_webhooks.receive("loop_returns", created["id"], raw, documented)["status"] == "duplicate"
    [event] = _events(world, "loop_returns")
    assert event.event_type == "return.closed" and event.summary["refund"] == "20.00"
    without_trigger = {key: value for key, value in closed.items() if key != "trigger"} | {"id": "1675"}
    assert _send("loop_returns", created["id"], without_trigger, PASTED)["status"] == "accepted"
    assert _events(world, "loop_returns")[-1].event_type == "return"
    with pytest.raises(GluonsError) as mismatch:
        _send("loop_returns", created["id"], {**closed, "id": "1676", "shop_id": 99999}, PASTED)
    assert mismatch.value.code == "WEBHOOK_ACCOUNT_MISMATCH"


def test_shiprocket_has_no_contract_until_a_source_documents_it(owner, world):
    assert webhooks.get("shiprocket") is None
    connection = accounts.connect_simulator(owner, "shiprocket")
    with pytest.raises(GluonsError) as refused:
        provider_webhooks.create_endpoint(owner, "shiprocket", connection_id=connection["id"])
    assert refused.value.code == "PROVIDER_UNSUPPORTED"
