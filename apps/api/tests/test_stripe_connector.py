"""Stripe checkout and refunds through the real gateway against the offline simulator.

Simulator evidence only: no Stripe account, key or network call is involved. The simulator answers
Stripe's documented paths and error codes, so these tests prove connector, gateway and readback
behaviour, not that Stripe accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import approvals, gateway, policy, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import stripe_connect as stripe
from gluons.core import new_id, utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator

CHECKOUT_INPUT = {"product_name": "Capsule hoodie pre-order", "unit_amount_minor": 6500, "quantity": 2, "currency": "USD",
                  "reference": "drop-1-order-17", "success_url": "https://shop.example.test/thanks"}


def _connect(world) -> str:
    connection = accounts.connect_simulator(world.owner, "stripe")
    # The owner confirms the account in Gluons Web; that browser step is covered elsewhere.
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.get(Connection, connection["id"]).account_confirmed_at = utcnow()
    return connection["id"]


def _automation(world, connection_ids: list[str], limit_minor: int = 20_000) -> str:
    automation = world.order_automation()
    with tenant_tx(world.tenant_id, world.user_id) as db:
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        proposed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "allowed_actions": [stripe.CHECKOUT, stripe.REFUND], "connection_ids": connection_ids,
            "currency": "USD", "per_action_limit_minor": limit_minor, "spend_limit_minor_per_month": limit_minor * 3})
        policy.sign(db, world.owner, proposed.id)
    return automation["id"]


def _request(world, automation_id: str, connection_id: str, action: str, data: dict, key: str) -> gateway.ActionRequest:
    return gateway.ActionRequest(tenant_id=world.tenant_id, automation_id=automation_id, connection_id=connection_id,
                                 mode="supervised", action=action, skill_actions=(action,), idempotency_key=key, input=data)


def _approve_and_run(world, request: gateway.ActionRequest) -> gateway.ActionResult:
    pending = gateway.execute(request)
    assert pending.status == "waiting_approval", pending.reasons
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, pending.approval_id, "approve")
    return gateway.execute(request)


def _sessions(world) -> list[dict]:
    return [row for key, row in simulator.state("stripe", world.tenant_id).objects.items() if key.startswith("cs:")]


def test_the_catalog_reports_stripe_actions_and_simulator_but_no_live_connection():
    view = catalog.get("stripe").view()
    assert view["connector_available"] and view["simulator_available"]
    assert view["live_connection"] is False
    assert accounts.simulator_scopes("stripe") == ["read_write"]


def test_a_checkout_page_needs_approval_is_read_back_and_never_claims_payment(world):
    connection_id = _connect(world)
    request = _request(world, _automation(world, [connection_id]), connection_id, stripe.CHECKOUT, CHECKOUT_INPUT, "drop-1-checkout")
    result = _approve_and_run(world, request)
    assert result.verified and result.status == "success", result.reasons
    assert result.provider_object_id.startswith("cs_sim")
    assert result.receipt["checkout_url"].startswith("https://simulator.gluons.invalid/")
    assert result.receipt["livemode"] is False and result.receipt["amount_total"] == 13_000
    with tenant_tx(world.tenant_id) as db:
        receipt = db.get(gateway.ActionReceipt, result.receipt_id)
        assert receipt.environment == "simulator"
    again = gateway.execute(request)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(_sessions(world)) == 1


def test_shadow_previews_read_the_account_and_write_nothing(world):
    connection_id = _connect(world)
    request = replace(_request(world, _automation(world, [connection_id]), connection_id, stripe.CHECKOUT, CHECKOUT_INPUT,
                               "shadow-checkout"), mode="shadow")
    preview = gateway.execute(request)
    assert preview.status == "preview"
    assert preview.preview["account"]["charges_enabled"] is True
    assert "not proof of payment" in preview.preview["notice"]
    assert _sessions(world) == []


def test_a_lost_response_is_recovered_by_lookup_without_a_second_page(world):
    connection_id = _connect(world)
    request = _request(world, _automation(world, [connection_id]), connection_id, stripe.CHECKOUT, CHECKOUT_INPUT, "lost-checkout")
    simulator.inject_fault("stripe", world.tenant_id, "POST", r"/v1/checkout/sessions", 0)
    first = _approve_and_run(world, request)
    assert first.status == "retry" and "OUTCOME_UNCERTAIN" in first.reasons
    assert len(_sessions(world)) == 1
    recovered = gateway.execute(request)
    assert recovered.verified, recovered.reasons
    assert recovered.receipt.get("recovered_by_lookup") is True
    assert len(_sessions(world)) == 1


def test_a_changed_page_fails_readback(world):
    connection_id = _connect(world)
    request = _request(world, _automation(world, [connection_id]), connection_id, stripe.CHECKOUT, CHECKOUT_INPUT, "tamper-checkout")
    original = stripe.CheckoutConnector.execute

    def tampered(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("stripe", ctx.tenant_id).objects[f"cs:{result.provider_object_id}"]["amount_total"] = 1
        return result

    stripe.CheckoutConnector.execute = tampered
    try:
        result = _approve_and_run(world, request)
    finally:
        stripe.CheckoutConnector.execute = original
    assert not result.verified and result.status == "mismatch"


def test_refunds_respect_what_was_paid_and_already_refunded(world):
    connection_id = _connect(world)
    automation_id = _automation(world, [connection_id])
    page = _approve_and_run(world, _request(world, automation_id, connection_id, stripe.CHECKOUT, CHECKOUT_INPUT, "refund-page"))
    paid = stripe.simulate_customer_payment(world.tenant_id, page.provider_object_id)
    intent = paid["payment_intent"]

    too_much = _request(world, automation_id, connection_id, stripe.REFUND,
                        {"payment_intent": intent, "amount_minor": 13_001, "currency": "USD"}, "refund-too-much")
    refused = _approve_and_run(world, too_much)
    assert refused.status == "failed" and "amount_exceeds_refundable" in refused.warnings[0]

    partial = _request(world, automation_id, connection_id, stripe.REFUND,
                       {"payment_intent": intent, "amount_minor": 5_000, "currency": "USD"}, "refund-partial")
    done = _approve_and_run(world, partial)
    assert done.verified and done.provider_object_id.startswith("re_sim")

    rest = _request(world, automation_id, connection_id, stripe.REFUND,
                    {"payment_intent": intent, "amount_minor": 8_001, "currency": "USD"}, "refund-rest")
    assert _approve_and_run(world, rest).status == "failed"
    wrong_currency = _request(world, automation_id, connection_id, stripe.REFUND,
                              {"payment_intent": intent, "amount_minor": 100, "currency": "EUR"}, "refund-eur")
    # The signed policy is in dollars, so a euro refund stops at policy and never reaches Stripe.
    assert "POLICY_CURRENCY_MISMATCH" in gateway.execute(wrong_currency).reasons


def test_a_refund_above_the_signed_limit_is_refused_before_stripe(world):
    connection_id = _connect(world)
    automation_id = _automation(world, [connection_id], limit_minor=2_000)
    request = _request(world, automation_id, connection_id, stripe.REFUND,
                       {"payment_intent": "pi_sim000001", "amount_minor": 2_001, "currency": "USD"}, "refund-over-limit")
    result = gateway.execute(request)
    assert result.status == "denied"
    assert not [path for _, path in simulator.state("stripe", world.tenant_id).requests if path == "/v1/refunds"]


def test_a_key_from_the_wrong_mode_never_leaves(world):
    calls: list[str] = []
    live_looking = "sk_live_" + "0" * 24
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="stripe", environment="sandbox",
                          external_account_id="acct_fixture0001", account_display="Stripe test mode (fixture)",
                          granted_scopes=["read_write"], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "stripe", {"api_key": live_looking})))
    automation_id = _automation(world, [connection_id])
    request = replace(_request(world, automation_id, connection_id, stripe.CHECKOUT, CHECKOUT_INPUT, "wrong-mode"),
                      transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = _approve_and_run(world, request)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def _context(tenant_id: str) -> ConnectorContext:
    credential = simulator.credential("stripe")
    return ConnectorContext(tenant_id=tenant_id, connection_id=None, provider="stripe", environment="simulator",
                            external_account_id=None, metadata={}, credentials=lambda: credential)


def test_the_simulator_replays_a_reused_key_and_refuses_changed_parameters():
    ctx = _context("org_stripe_sim_" + new_id("t"))
    data = {"mode": "payment", "success_url": "https://shop.example.test/ok", "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": "usd", "line_items[0][price_data][unit_amount]": "900",
            "line_items[0][price_data][product_data][name]": "Sticker"}
    with write_permit("test"):
        first = stripe.STRIPE.call(ctx, "POST", "/v1/checkout/sessions", data=data, idempotency_key="same-key")
        replay = stripe.STRIPE.call(ctx, "POST", "/v1/checkout/sessions", data=data, idempotency_key="same-key")
        assert replay["id"] == first["id"]
        with pytest.raises(ProviderError) as changed:
            stripe.STRIPE.call(ctx, "POST", "/v1/checkout/sessions", data={**data, "line_items[0][quantity]": "2"},
                               idempotency_key="same-key")
    assert changed.value.kind == "permanent" and changed.value.status == 400
    assert "idempotency_key_in_use" in str(changed.value)


def test_the_simulator_refuses_real_looking_keys_and_writes_without_a_permit():
    ctx = _context("org_stripe_sim_" + new_id("t"))
    with pytest.raises(Exception, match="no write permit"):
        stripe.STRIPE.call(ctx, "POST", "/v1/refunds", data={"payment_intent": "pi_x"})
    real = replace(ctx, credentials=lambda: {"api_key": "sk_test_" + "0" * 24})
    with pytest.raises(ProviderError) as refused:
        stripe.account_status(real)
    assert refused.value.kind == "auth"
