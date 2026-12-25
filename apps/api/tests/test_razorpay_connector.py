"""Razorpay payment links and refunds through the real gateway against the offline simulator.

Simulator evidence only: no Razorpay account, key or network call is involved. The simulator answers
Razorpay's documented paths and error body, so these tests prove connector, gateway and readback
behaviour, not that Razorpay accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import razorpay
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [razorpay.LINK, razorpay.REFUND]
LINK_INPUT = {"amount_minor": 149_900, "currency": "INR", "description": "Kurta set, size M", "reference": "order-1042",
              "callback_url": "https://shop.example.test/paid"}


def _setup(world, **kwargs) -> tuple[str, str]:
    connection_id = connect(world, "razorpay")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="INR", limit_minor=500_000, **kwargs)


def test_the_catalog_reports_razorpay_actions_and_simulator_but_no_live_connection():
    view = catalog.get("razorpay").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("razorpay") == ["read_write"]


def test_a_payment_link_needs_approval_does_not_notify_and_never_claims_payment(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "kurta-link")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.provider_object_id.startswith("plink_Sim")
    assert result.receipt["short_url"].startswith("https://simulator.gluons.invalid/")
    assert receipt_environment(world, result.receipt_id) == "simulator"
    link = objects("razorpay", world.tenant_id, "plink")[0]
    assert link["notify"] == {"sms": False, "email": False} and link["accept_partial"] is False
    assert len(link["reference_id"]) == 40
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id


def test_shadow_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["customer_notified_by_razorpay"] is False
    assert posted("razorpay", world.tenant_id, "/") == []


def test_a_lost_link_response_is_recovered_by_its_unique_reference(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "lost-link")
    simulator.inject_fault("razorpay", world.tenant_id, "POST", r"/v1/payment_links", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("razorpay", world.tenant_id, "plink")) == 1


def test_an_expired_link_fails_readback(world):
    connection_id, automation_id = _setup(world)
    original = razorpay.PaymentLinkConnector.execute

    def expired(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("razorpay", ctx.tenant_id).objects[f"plink:{result.provider_object_id}"]["status"] = "expired"
        return result

    razorpay.PaymentLinkConnector.execute = expired
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "expired"))
    finally:
        razorpay.PaymentLinkConnector.execute = original
    assert not result.verified and result.status == "mismatch"


def test_refunds_respect_capture_and_what_was_already_refunded(world):
    connection_id, automation_id = _setup(world)
    link = approve_and_run(world, request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "refund-link"))
    payment = razorpay.simulate_customer_payment(world.tenant_id, link.provider_object_id)

    def refund(amount: int, key: str, currency: str = "INR") -> gateway.ActionResult:
        return approve_and_run(world, request(world, automation_id, connection_id, razorpay.REFUND, {
            "payment_id": payment["id"], "amount_minor": amount, "currency": currency, "reference": "order-1042"}, key))

    too_much = refund(149_901, "refund-too-much")
    assert too_much.status == "failed" and "amount_exceeds_refundable" in too_much.warnings[0]
    first = refund(49_900, "refund-1")
    assert first.verified and first.provider_object_id.startswith("rfnd_Sim"), first.reasons
    assert first.receipt["status"] == "processed"
    rest = refund(100_001, "refund-rest")
    assert rest.status == "failed"
    last = refund(100_000, "refund-last")
    assert last.verified, last.reasons
    after_full = refund(100, "refund-after-full")
    assert after_full.status == "failed" and "payment_not_captured" in after_full.warnings[0]
    assert len(objects("razorpay", world.tenant_id, "rfnd")) == 2


def test_a_lost_refund_response_is_found_by_its_receipt(world):
    connection_id, automation_id = _setup(world)
    link = approve_and_run(world, request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "lost-refund-link"))
    payment = razorpay.simulate_customer_payment(world.tenant_id, link.provider_object_id)
    action = request(world, automation_id, connection_id, razorpay.REFUND, {
        "payment_id": payment["id"], "amount_minor": 10_000, "currency": "INR", "reference": "order-1042"}, "lost-refund")
    simulator.inject_fault("razorpay", world.tenant_id, "POST", r"/v1/payments/.+/refund", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("razorpay", world.tenant_id, "rfnd")) == 1


def test_a_live_key_on_a_test_mode_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="razorpay", environment="sandbox",
                          external_account_id="razorpay-fixture", account_display="Razorpay test mode (fixture)",
                          granted_scopes=["read_write"], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "razorpay",
                                                     {"key_id": "rzp_live_" + "0" * 14, "key_secret": "0" * 24})))
    automation_id = automation(world, ACTIONS, [connection_id], currency="INR", limit_minor=500_000)
    action = replace(request(world, automation_id, connection_id, razorpay.LINK, LINK_INPUT, "wrong-mode"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def _context(tenant_id: str) -> ConnectorContext:
    credential = simulator.credential("razorpay")
    return ConnectorContext(tenant_id=tenant_id, connection_id=None, provider="razorpay", environment="simulator",
                            external_account_id=None, metadata={}, credentials=lambda: credential)


def test_the_simulator_refuses_reused_references_and_changed_refund_bodies():
    tenant = "org_razorpay_sim_" + new_id("t")
    ctx = _context(tenant)
    body = {"amount": 50_000, "currency": "INR", "reference_id": "same-reference-0001", "description": "Deposit"}
    with write_permit("test"):
        link = razorpay.RAZORPAY.call(ctx, "POST", "/v1/payment_links", json=body)
        with pytest.raises(ProviderError) as reused:
            razorpay.RAZORPAY.call(ctx, "POST", "/v1/payment_links", json=body)
        assert reused.value.status == 400 and "BAD_REQUEST_ERROR" in str(reused.value)
        payment = razorpay.simulate_customer_payment(tenant, link["id"])
        refund = {"amount": 1_000, "speed": "normal", "receipt": "receipt-0001"}
        headers = {"X-Refund-Idempotency": "idem-key-0001"}
        first = razorpay.RAZORPAY.call(ctx, "POST", f"/v1/payments/{payment['id']}/refund", json=refund, headers=headers)
        replay = razorpay.RAZORPAY.call(ctx, "POST", f"/v1/payments/{payment['id']}/refund", json=refund, headers=headers)
        assert replay["id"] == first["id"]
        with pytest.raises(ProviderError) as changed:
            razorpay.RAZORPAY.call(ctx, "POST", f"/v1/payments/{payment['id']}/refund", json={**refund, "amount": 2_000},
                                   headers=headers)
        assert changed.value.status == 409
    assert len(objects("razorpay", tenant, "rfnd")) == 1


def test_an_unknown_payment_reads_as_missing_not_as_an_error():
    ctx = _context("org_razorpay_sim_" + new_id("t"))
    with pytest.raises(ProviderError) as missing:
        razorpay.RefundConnector().prepare(ctx, razorpay.Refund(payment_id="pay_Unknown0001", amount_minor=100,
                                                                 reference="x"))
    assert missing.value.kind == "permanent" and "no such payment" in str(missing.value)
