"""Signed provider webhook ingress against real PostgreSQL tenant policies.

Deliveries are built from the offline simulator's provider-shaped samples, or by hand, and signed
with each provider's documented scheme. They prove Gluons' verification, routing, deduplication,
dispatch and retention, not that a real provider sent anything.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from gluons import provider_webhooks
from gluons.api.app import create_app
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Connection, Notification, ProviderWebhookEndpoint, ProviderWebhookEvent
from gluons.db.session import system_tx, tenant_tx
from gluons.providers import accounts, webhooks
from gluons.runtime import lifecycle
from helpers import World, drain

STRIPE_SECRET = "whsec_" + "a1B2c3D4e5F6g7H8i9J0k1L2"


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def simulator_endpoint(owner, provider="stripe") -> tuple[str, str]:
    connection = accounts.connect_simulator(owner, provider)
    created = provider_webhooks.create_endpoint(owner, provider, connection_id=connection["id"])
    return created["id"], created["signing_secret"]


def stripe_delivery(secret: str, *, event_id="evt_1", event_type="checkout.session.completed", account=None,
                    amount=2500, now=None) -> tuple[bytes, dict[str, str]]:
    payload = {"id": event_id, "object": "event", "type": event_type, "livemode": False,
               "data": {"object": {"object": "checkout.session", "id": "cs_1", "status": "complete", "amount_total": amount,
                                   "currency": "usd", "customer_details": {"email": "jane@example.com", "name": "Jane"}}}}
    if account:
        payload["account"] = account
    raw = json.dumps(payload).encode()
    return raw, webhooks.sign("stripe", raw, secret, now or time.time())


def events(tenant_id: str) -> list[ProviderWebhookEvent]:
    with tenant_tx(tenant_id) as session:
        return list(session.scalars(select(ProviderWebhookEvent).order_by(ProviderWebhookEvent.received_at)))


def subscribed_automation(world, *, events=("checkout.session.completed",), shadow=True) -> str:
    created = lifecycle.create(world.owner, skill_id="property_maintenance",
                               trigger={"kind": "provider_event", "provider": "stripe", "event_types": list(events)})
    if shadow:
        lifecycle.start_trial(world.owner, created["id"], "shadow", created["version"])
    return created["id"]


# --- Endpoints ---------------------------------------------------------------------------------

def test_a_simulator_endpoint_shows_its_secret_once(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    assert secret.startswith("gws_")
    listed = provider_webhooks.list_endpoints(owner)
    assert [e["id"] for e in listed] == [endpoint_id]
    assert secret not in json.dumps(listed)
    assert listed[0]["url"].endswith(f"/v1/webhooks/providers/stripe/{endpoint_id}")
    assert listed[0]["environment"] == "simulator"


def test_endpoints_are_set_up_only_in_the_owner_browser(world, owner):
    connection = accounts.connect_simulator(owner, "stripe")
    assistant = replace(world.owner, kind="assistant", binding_id="bnd_1", session_id=None)
    for principal, code in ((world.owner, "OWNER_WEB_REQUIRED"), (assistant, "FORBIDDEN")):
        with pytest.raises(GluonsError) as caught:
            provider_webhooks.create_endpoint(principal, "stripe", connection_id=connection["id"])
        assert caught.value.code == code


def live_stripe_connection(world, account="acct_1") -> str:
    with tenant_tx(world.tenant_id, world.user_id) as session:
        row = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="stripe", environment="sandbox",
                         external_account_id=account, account_display="Stripe test account", created_by=world.user_id,
                         status="connected", granted_scopes=["read_write"])
        session.add(row)
    return row.id


def test_provider_issued_secrets_are_checked_and_gluons_issued_ones_refused(owner, world):
    connection_id = live_stripe_connection(world)
    for bad in (None, "not-a-secret", "whsec_short"):
        with pytest.raises(GluonsError) as caught:
            provider_webhooks.create_endpoint(owner, "stripe", connection_id=connection_id, signing_secret=bad)
        assert caught.value.code == "VALIDATION_FAILED"
    created = provider_webhooks.create_endpoint(owner, "stripe", connection_id=connection_id, signing_secret=STRIPE_SECRET)
    assert "signing_secret" not in created and created["secret_source"] == "provider"
    calcom = accounts.connect_simulator(owner, "calcom")
    with pytest.raises(GluonsError, match="Leave it empty"):
        provider_webhooks.create_endpoint(owner, "calcom", connection_id=calcom["id"], signing_secret="x" * 20)
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.create_endpoint(owner, "shopify", connection_id=connection_id)
    assert caught.value.code == "PROVIDER_UNSUPPORTED"


# --- Verification before parsing ---------------------------------------------------------------

def test_signature_is_checked_before_the_body_is_parsed_or_recorded(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    raw, headers = stripe_delivery("wrong-secret")
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, raw, headers)
    assert caught.value.code == "WEBHOOK_SIGNATURE_INVALID"
    junk = b"\x00not json"
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, junk, webhooks.sign("stripe", junk, "wrong", time.time()))
    assert caught.value.code == "WEBHOOK_SIGNATURE_INVALID"
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, junk, webhooks.sign("stripe", junk, secret, time.time()))
    assert caught.value.code == "WEBHOOK_PAYLOAD_INVALID"
    weird = json.dumps({"id": "evt_9", "type": "<script>"}).encode()
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, weird, webhooks.sign("stripe", weird, secret, time.time()))
    assert caught.value.code == "WEBHOOK_PAYLOAD_INVALID"
    stale_raw, stale = stripe_delivery(secret, now=time.time() - 3600)
    with pytest.raises(GluonsError, match="signature"):
        provider_webhooks.receive("stripe", endpoint_id, stale_raw, stale)
    assert events(world.tenant_id) == []
    assert provider_webhooks.list_endpoints(owner)[0]["failure_count"] == 3


@pytest.mark.parametrize("target", ["pwe_" + "0" * 24, "../etc", "pwe_short"])
def test_unknown_endpoints_are_not_found(owner, target):
    raw, headers = stripe_delivery("x")
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", target, raw, headers)
    assert caught.value.status == 404


def test_the_provider_in_the_path_must_match_the_endpoint(owner):
    endpoint_id, secret = simulator_endpoint(owner)
    raw, headers = stripe_delivery(secret)
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("paddle", endpoint_id, raw, headers)
    assert caught.value.status == 404


def test_disabled_endpoints_and_disconnected_accounts_stop_accepting(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    endpoint = provider_webhooks.list_endpoints(owner)[0]
    disabled = provider_webhooks.disable_endpoint(owner, endpoint_id, expected_version=endpoint["version"])
    assert disabled["status"] == "disabled"
    raw, headers = stripe_delivery(secret)
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, raw, headers)
    assert caught.value.status == 410
    second_id, second_secret = simulator_endpoint(owner)
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Connection).where(Connection.provider == "stripe").values(status="disconnected",
                                                                                         disconnected_at=utcnow()))
    raw, headers = stripe_delivery(second_secret)
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", second_id, raw, headers)
    assert caught.value.status == 410


@pytest.mark.parametrize("status", ["needs_reauth", "expired", "needs_review"])
def test_a_connection_that_needs_attention_stops_accepting_events(owner, world, status):
    """Expired or revoked access means Gluons can no longer read back what an event claims."""
    endpoint_id, secret = simulator_endpoint(owner)
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Connection).where(Connection.provider == "stripe").values(status=status))
    raw, headers = stripe_delivery(secret)
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint_id, raw, headers)
    assert caught.value.status == 410
    assert events(world.tenant_id) == []


def test_events_for_another_provider_account_are_refused(owner, world):
    connection_id = live_stripe_connection(world, account="acct_1")
    endpoint = provider_webhooks.create_endpoint(owner, "stripe", connection_id=connection_id, signing_secret=STRIPE_SECRET)
    raw, headers = stripe_delivery(STRIPE_SECRET, account="acct_2")
    with pytest.raises(GluonsError) as caught:
        provider_webhooks.receive("stripe", endpoint["id"], raw, headers)
    assert caught.value.code == "WEBHOOK_ACCOUNT_MISMATCH"
    raw, headers = stripe_delivery(STRIPE_SECRET, account="acct_1")
    assert provider_webhooks.receive("stripe", endpoint["id"], raw, headers)["status"] == "accepted"
    assert events(world.tenant_id)[0].environment == "sandbox"


# --- Deduplication -----------------------------------------------------------------------------

def test_redelivery_is_recorded_once_and_the_first_copy_is_kept(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    raw, headers = stripe_delivery(secret)
    first = provider_webhooks.receive("stripe", endpoint_id, raw, headers)
    again = provider_webhooks.receive("stripe", endpoint_id, raw, webhooks.sign("stripe", raw, secret, time.time()))
    assert first["status"] == "accepted"
    assert again == {"status": "duplicate", "event_id": first["event_id"], "content_changed": False}
    changed_raw, changed = stripe_delivery(secret, amount=99_999)
    changed_result = provider_webhooks.receive("stripe", endpoint_id, changed_raw, changed)
    assert changed_result == {"status": "duplicate", "event_id": first["event_id"], "content_changed": True}
    rows = events(world.tenant_id)
    assert len(rows) == 1 and rows[0].summary["amount_total"] == 2500
    drain()
    assert len(events(world.tenant_id)[0].dispatched) == 0


def test_concurrent_deliveries_of_one_event_record_it_once(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    raw, headers = stripe_delivery(secret)
    barrier = threading.Barrier(4)
    results: list[str] = []

    def deliver():
        barrier.wait()
        results.append(provider_webhooks.receive("stripe", endpoint_id, raw, headers)["status"])

    threads = [threading.Thread(target=deliver) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == ["accepted", "duplicate", "duplicate", "duplicate"]
    assert len(events(world.tenant_id)) == 1


def test_providers_without_event_ids_deduplicate_on_the_body(owner, world):
    endpoint_id, _ = simulator_endpoint(owner, "calcom")
    booking = {"uid": "bk_1", "status": "ACCEPTED", "eventTypeId": 7, "attendees": [{"email": "jane@example.com"}]}
    first = provider_webhooks.simulate(owner, endpoint_id, event_type="BOOKING_CREATED", obj=booking)
    assert first["status"] == "accepted" and first["environment"] == "simulator"
    row = events(world.tenant_id)[0]
    assert row.external_event_id.startswith("sha256:")
    assert row.summary == {"object": "booking", "status": "ACCEPTED", "id": "bk_1", "event_type_id": 7}


def test_unsigned_headers_cannot_turn_a_replay_into_a_new_event(owner, world):
    """Razorpay's event id header sits outside the signature, so the signed body is the key."""
    endpoint_id, secret = simulator_endpoint(owner, "razorpay")
    raw = json.dumps({"entity": "event", "event": "payment.captured", "created_at": 1765300000,
                      "payload": {"payment": {"entity": {"id": "pay_1", "status": "captured", "amount": 5000,
                                                          "currency": "INR", "email": "jane@example.com"}}}}).encode()
    signed = webhooks.sign("razorpay", raw, secret, time.time())
    first = provider_webhooks.receive("razorpay", endpoint_id, raw, {**signed, "X-Razorpay-Event-Id": "evt_A"})
    replay = provider_webhooks.receive("razorpay", endpoint_id, raw, {**signed, "X-Razorpay-Event-Id": "evt_B"})
    assert first["status"] == "accepted" and replay["status"] == "duplicate"
    row = events(world.tenant_id)[0]
    assert row.external_event_id.startswith("sha256:")
    assert row.summary == {"id": "pay_1", "status": "captured", "amount": 5000, "currency": "INR", "object": "payment"}


# --- Dispatch ----------------------------------------------------------------------------------

def test_verified_events_start_runs_only_for_subscribed_trial_or_live_automations(owner, world):
    shadow = subscribed_automation(world)
    paused = subscribed_automation(world, shadow=False)
    other = subscribed_automation(world, events=("invoice.payment_failed",))
    endpoint_id, _ = simulator_endpoint(owner)
    accepted = provider_webhooks.simulate(owner, endpoint_id, event_type="checkout.session.completed",
                                          obj={"object": "checkout.session", "id": "cs_9", "status": "complete", "amount_total": 4000,
                                               "currency": "usd", "customer_details": {"email": "jane@example.com"}})
    drain()
    row = events(world.tenant_id)[0]
    assert row.id == accepted["event_id"] and row.status == "processed"
    assert [d["automation_id"] for d in row.dispatched] == [shadow]
    assert paused not in json.dumps(row.dispatched) and other not in json.dumps(row.dispatched)
    # The payload is dropped once handled; the run sees only the minimal summary.
    assert row.payload is None
    assert row.summary == {"object": "checkout.session", "id": "cs_9", "status": "complete", "amount_total": 4000,
                           "currency": "usd", "livemode": False}
    with tenant_tx(world.tenant_id) as session:
        run_input = session.execute(text("select input from runs where automation_id = :a"), {"a": shadow}).scalar_one()
    assert "jane@example.com" not in json.dumps(run_input) and run_input["summary"]["id"] == "cs_9"
    assert run_input["readback"]["performed"] is False


def test_events_without_subscribers_are_closed_without_runs(owner, world):
    endpoint_id, _ = simulator_endpoint(owner)
    provider_webhooks.simulate(owner, endpoint_id, event_type="charge.refunded", obj={"object": "charge", "id": "ch_1"})
    drain()
    assert events(world.tenant_id)[0].status == "no_matching_automation"


def test_repeated_failures_become_a_dead_letter_the_owner_can_retry(owner, world, monkeypatch):
    subscribed_automation(world)
    endpoint_id, _ = simulator_endpoint(owner)
    accepted = provider_webhooks.simulate(owner, endpoint_id, event_type="checkout.session.completed", obj={"id": "cs_2"})

    def broken(*args, **kwargs):
        raise RuntimeError("database had a moment with jane@example.com")

    monkeypatch.setattr(lifecycle, "submit_event", broken)
    for _ in range(provider_webhooks.MAX_ATTEMPTS - 1):
        with pytest.raises(RuntimeError):
            provider_webhooks.process(world.tenant_id, accepted["event_id"])
    provider_webhooks.process(world.tenant_id, accepted["event_id"])
    row = events(world.tenant_id)[0]
    assert (row.status, row.attempts, row.last_error) == ("dead_letter", provider_webhooks.MAX_ATTEMPTS, "RuntimeError")
    assert row.payload is not None
    with tenant_tx(world.tenant_id) as session:
        alert = session.scalar(select(Notification).where(Notification.kind == "provider_webhook.dead_letter"))
    assert alert is not None and alert.resource_id == row.id and "jane" not in alert.body
    monkeypatch.undo()
    assert provider_webhooks.retry_event(owner, row.id)["status"] == "received"
    drain()
    assert events(world.tenant_id)[0].status == "processed"
    with pytest.raises(GluonsError):
        provider_webhooks.retry_event(owner, row.id)


# --- Isolation, retention, export and deletion -------------------------------------------------

def test_each_business_sees_only_its_own_endpoints_and_events(owner, world):
    endpoint_id, _ = simulator_endpoint(owner)
    provider_webhooks.simulate(owner, endpoint_id, event_type="charge.refunded", obj={"id": "ch_1"})
    other = World.create("Elsewhere")
    other_owner = replace(other.owner, session_id="other-browser")
    assert provider_webhooks.list_endpoints(other_owner) == []
    assert provider_webhooks.list_events(other_owner) == []
    with pytest.raises(GluonsError):
        provider_webhooks.simulate(other_owner, endpoint_id, event_type="charge.refunded", obj={})
    with pytest.raises(GluonsError):
        provider_webhooks.retry_event(other_owner, events(world.tenant_id)[0].id)
    with pytest.raises(Exception, match="row-level security|violates"), tenant_tx(other.tenant_id) as session:
        session.execute(text("insert into provider_webhook_events (id, tenant_id, endpoint_id, provider, connection_id, environment, "
                             "external_event_id, event_type, payload_hash, signature_scheme) values "
                             "('pwv_forged', :t, :e, 'stripe', 'con_x', 'simulator', 'evt_forged', 'x', 'h', 'stripe')"),
                        {"t": world.tenant_id, "e": endpoint_id})


def test_payloads_and_events_expire(owner, world):
    endpoint_id, _ = simulator_endpoint(owner)
    first = provider_webhooks.simulate(owner, endpoint_id, event_type="charge.refunded", obj={"id": "ch_1"})
    second = provider_webhooks.simulate(owner, endpoint_id, event_type="charge.refunded", obj={"id": "ch_2"})
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(ProviderWebhookEvent).where(ProviderWebhookEvent.id == first["event_id"]).values(
            received_at=utcnow() - timedelta(days=200)))
        session.execute(update(ProviderWebhookEvent).where(ProviderWebhookEvent.id == second["event_id"]).values(
            received_at=utcnow() - timedelta(days=40)))
    counts = provider_webhooks.purge_expired()
    assert counts["events_deleted"] >= 1 and counts["payloads_cleared"] >= 1
    remaining = events(world.tenant_id)
    assert [row.id for row in remaining] == [second["event_id"]] and remaining[0].payload is None


def test_export_and_business_deletion_cover_webhook_data(owner, world):
    from gluons import data_export, deletion

    endpoint_id, secret = simulator_endpoint(owner)
    provider_webhooks.simulate(owner, endpoint_id, event_type="charge.refunded", obj={"id": "ch_1"})
    exported = json.dumps([data_export.export_page(owner, dataset) for dataset in
                           ("provider_webhook_endpoints", "provider_webhook_events")], default=str)
    assert endpoint_id in exported and "charge.refunded" in exported and secret not in exported
    assert {"provider_webhook_events", "provider_webhook_endpoints"} <= set(deletion.PURGED)
    assert deletion.PURGED.index("provider_webhook_events") < deletion.PURGED.index("provider_webhook_endpoints") \
        < deletion.PURGED.index("connections")


def test_system_role_can_route_but_not_write(owner, world):
    endpoint_id, _ = simulator_endpoint(owner)
    with system_tx() as session:
        assert session.scalar(select(func.count()).select_from(ProviderWebhookEndpoint)) >= 1
    with pytest.raises(Exception, match="permission denied"), system_tx() as session:
        session.execute(update(ProviderWebhookEndpoint).where(ProviderWebhookEndpoint.id == endpoint_id).values(status="active"))


def test_secrets_and_customer_details_stay_out_of_logs_errors_and_views(owner, world, caplog):
    caplog.set_level(logging.DEBUG)
    subscribed_automation(world)
    endpoint_id, secret = simulator_endpoint(owner)
    raw, headers = stripe_delivery(secret)
    provider_webhooks.receive("stripe", endpoint_id, raw, headers)
    forged_raw, forged = stripe_delivery("not-the-secret", event_id="evt_forged")
    with pytest.raises(GluonsError):
        provider_webhooks.receive("stripe", endpoint_id, forged_raw, forged)
    drain()
    # A database error carries no bound values, so a failed insert cannot copy a payload into a traceback.
    with pytest.raises(IntegrityError) as caught, tenant_tx(world.tenant_id) as session:
        session.execute(insert(ProviderWebhookEvent).values(
            id=new_id("pwv"), tenant_id=world.tenant_id, endpoint_id="pwe_missing", provider="stripe", connection_id="con_x",
            environment="simulator", external_event_id="evt_x", event_type="x", payload_hash="h", signature_scheme="stripe",
            payload={"customer_email": "jane@example.com"}))
    assert "jane@example.com" not in str(caught.value) and "parameters hidden" in str(caught.value)
    logged = "\n".join(record.getMessage() + (logging.Formatter().formatException(record.exc_info) if record.exc_info else "")
                       for record in caplog.records)
    views = json.dumps([provider_webhooks.list_events(owner), provider_webhooks.list_endpoints(owner)])
    with tenant_tx(world.tenant_id) as session:
        run_inputs = json.dumps(session.execute(text("select input from runs")).scalars().all())
    for leaked in (secret, "jane@example.com"):
        assert leaked not in logged and leaked not in views and leaked not in run_inputs


# --- HTTP ingress ------------------------------------------------------------------------------

def test_http_ingress_verifies_raw_bytes_and_caps_the_body(owner, world):
    endpoint_id, secret = simulator_endpoint(owner)
    client = TestClient(create_app())
    raw, headers = stripe_delivery(secret)
    response = client.post(f"/v1/webhooks/providers/stripe/{endpoint_id}", content=raw, headers=headers)
    assert response.status_code == 200 and response.json()["status"] == "accepted"
    # The same JSON re-serialised differently no longer matches the signature.
    reformatted = json.dumps(json.loads(raw), indent=2).encode()
    response = client.post(f"/v1/webhooks/providers/stripe/{endpoint_id}", content=reformatted, headers=headers)
    assert response.status_code == 401 and response.json()["error"]["code"] == "WEBHOOK_SIGNATURE_INVALID"
    huge = b"{" + b" " * (provider_webhooks.MAX_BODY_BYTES + 10) + b"}"
    response = client.post(f"/v1/webhooks/providers/stripe/{endpoint_id}", content=huge, headers=headers)
    assert response.status_code == 422
    assert client.post(f"/v1/webhooks/providers/stripe/pwe_{'0' * 24}", content=raw, headers=headers).status_code == 404


def test_provider_event_triggers_are_validated(world):
    for trigger in ({"kind": "provider_event", "provider": "nowhere", "event_types": ["x"]},
                    {"kind": "provider_event", "provider": "amazon_sp_api", "event_types": ["x"]},
                    {"kind": "provider_event", "provider": "stripe", "event_types": []},
                    {"kind": "provider_event", "provider": "stripe", "event_types": "x"}):
        with pytest.raises(GluonsError) as caught:
            lifecycle.create(world.owner, skill_id="property_maintenance", trigger=trigger)
        assert caught.value.code == "VALIDATION_FAILED"
    # Blueprints subscribe to Shopify checkouts, which arrive on the existing Shopify route; owners may do the same.
    created = lifecycle.create(world.owner, skill_id="property_maintenance",
                               trigger={"kind": "provider_event", "provider": "shopify", "event_types": ["checkouts/update"]})
    assert created["trigger"]["provider"] == "shopify"
