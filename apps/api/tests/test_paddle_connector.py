"""Paddle checkout transactions and refund requests through the real gateway against the offline simulator.

Simulator evidence only: no Paddle account, key or network call is involved. The simulator answers
Paddle's documented paths with its envelopes, so these tests prove connector, gateway and readback
behaviour, not that Paddle accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import paddle
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [paddle.CHECKOUT, paddle.REFUND]


def _checkout(price_id: str, **changes) -> dict:
    return {"price_id": price_id, "quantity": 2, "unit_amount_minor": 2_900, "currency": "USD",
            "reference": "seat-upgrade-42", **changes}


def _setup(world, **kwargs) -> tuple[str, str, str]:
    connection_id = connect(world, "paddle")
    price_id = paddle.seed_price(world.tenant_id, 2_900, "USD")
    return connection_id, automation(world, ACTIONS, [connection_id], **kwargs), price_id


def test_the_catalog_reports_paddle_actions_and_simulator_but_no_live_connection():
    view = catalog.get("paddle").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("paddle") == ["adjustment.read", "adjustment.write", "customer.read", "price.read",
                                                   "subscription.read", "subscription.write", "transaction.read", "transaction.write"]


def test_a_checkout_needs_approval_is_read_back_and_never_claims_payment(world):
    connection_id, automation_id, price_id = _setup(world)
    action = request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "seat-checkout")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.provider_object_id.startswith("txn_sim")
    assert result.receipt["checkout_url"].startswith("https://simulator.gluons.invalid/")
    assert result.receipt["tax_set_by"] == "paddle"
    assert receipt_environment(world, result.receipt_id) == "simulator"
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(objects("paddle", world.tenant_id, "txn")) == 1


def test_shadow_reads_the_price_and_writes_nothing(world):
    connection_id, automation_id, price_id = _setup(world)
    action = replace(request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "shadow"), mode="shadow")
    preview = gateway.execute(action)
    assert preview.status == "preview"
    assert preview.preview["price"]["problems"] == [] and preview.preview["subtotal_minor"] == 5_800
    assert posted("paddle", world.tenant_id, "/") == []


def test_a_price_that_changed_since_approval_is_refused_before_sending(world):
    connection_id, automation_id, price_id = _setup(world)
    action = request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id, unit_amount_minor=2_500), "old-price")
    result = approve_and_run(world, action)
    assert result.status == "failed" and "price_amount_changed" in result.warnings[0]
    assert posted("paddle", world.tenant_id, "/transactions") == []


def test_a_lost_response_is_recovered_by_lookup_without_a_second_transaction(world):
    connection_id, automation_id, price_id = _setup(world)
    action = request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "lost-checkout")
    simulator.inject_fault("paddle", world.tenant_id, "POST", r"/transactions", 0)
    first = approve_and_run(world, action)
    assert first.status == "retry" and "OUTCOME_UNCERTAIN" in first.reasons
    recovered = gateway.execute(action)
    assert recovered.verified, recovered.reasons
    assert recovered.receipt.get("recovered_by_lookup") is True
    assert len(objects("paddle", world.tenant_id, "txn")) == 1


def test_a_cancelled_transaction_fails_readback(world):
    connection_id, automation_id, price_id = _setup(world)
    original = paddle.CheckoutConnector.execute

    def cancelled(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("paddle", ctx.tenant_id).objects[f"txn:{result.provider_object_id}"]["status"] = "canceled"
        return result

    paddle.CheckoutConnector.execute = cancelled
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "gone"))
    finally:
        paddle.CheckoutConnector.execute = original
    assert not result.verified and result.status == "mismatch"


def test_refunds_wait_for_paddle_review_and_respect_what_was_paid(world):
    connection_id, automation_id, price_id = _setup(world)
    page = approve_and_run(world, request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "pay-me"))
    unpaid = approve_and_run(world, request(world, automation_id, connection_id, paddle.REFUND, {
        "transaction_id": page.provider_object_id, "amount_minor": 100, "currency": "USD", "reason": "Customer asked"}, "early"))
    assert unpaid.status == "failed" and "payment_not_completed" in unpaid.warnings[0]
    paddle.simulate_customer_payment(world.tenant_id, page.provider_object_id)

    def refund(amount: int, key: str) -> gateway.ActionResult:
        return approve_and_run(world, request(world, automation_id, connection_id, paddle.REFUND, {
            "transaction_id": page.provider_object_id, "amount_minor": amount, "currency": "USD",
            "reason": "Customer asked for a partial refund"}, key))

    first = refund(2_000, "refund-1")
    assert first.verified and first.provider_object_id.startswith("adj_sim"), first.reasons
    assert first.receipt["awaiting_paddle_review"] is True
    blocked = refund(500, "refund-while-pending")
    assert blocked.status == "failed" and "refund_pending_review" in blocked.warnings[0]
    paddle.simulate_refund_review(world.tenant_id, first.provider_object_id)
    too_much = refund(3_801, "refund-too-much")
    assert too_much.status == "failed" and "amount_exceeds_refundable" in too_much.warnings[0]
    rest = refund(3_800, "refund-rest")
    assert rest.verified, rest.reasons
    adjustments = objects("paddle", world.tenant_id, "adj")
    assert len(adjustments) == 2 and all(row["reason"].endswith("]") for row in adjustments)


def test_a_full_refund_uses_paddles_full_type(world):
    connection_id, automation_id, price_id = _setup(world)
    page = approve_and_run(world, request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "full-page"))
    paddle.simulate_customer_payment(world.tenant_id, page.provider_object_id)
    done = approve_and_run(world, request(world, automation_id, connection_id, paddle.REFUND, {
        "transaction_id": page.provider_object_id, "amount_minor": 5_800, "currency": "USD", "reason": "Order cancelled"}, "full"))
    assert done.verified, done.reasons
    assert objects("paddle", world.tenant_id, "adj")[0]["type"] == "full"


def test_a_lost_refund_response_is_found_by_its_reason_marker(world):
    connection_id, automation_id, price_id = _setup(world)
    page = approve_and_run(world, request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout(price_id), "lost-page"))
    paddle.simulate_customer_payment(world.tenant_id, page.provider_object_id)
    action = request(world, automation_id, connection_id, paddle.REFUND, {
        "transaction_id": page.provider_object_id, "amount_minor": 1_000, "currency": "USD", "reason": "Damaged item"}, "lost-refund")
    simulator.inject_fault("paddle", world.tenant_id, "POST", r"/adjustments", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("paddle", world.tenant_id, "adj")) == 1


def test_a_live_key_on_a_sandbox_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="paddle", environment="sandbox",
                          external_account_id="paddle-fixture", account_display="Paddle sandbox (fixture)",
                          granted_scopes=accounts.simulator_scopes("paddle"), account_confirmed_at=utcnow(),
                          created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "paddle", {"api_key": "pdl_live_apikey_" + "0" * 30})))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, paddle.CHECKOUT, _checkout("pri_fixture0001"), "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_the_simulator_needs_the_api_version_and_a_simulator_key():
    tenant = "org_paddle_sim_" + new_id("t")
    credential = simulator.credential("paddle")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="paddle", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    price_id = paddle.seed_price(tenant, 900, "EUR")
    assert paddle.PADDLE.call(ctx, "GET", f"/prices/{price_id}")["data"]["unit_price"]["currency_code"] == "EUR"
    unversioned = replace(paddle.PADDLE, static_headers=())
    with pytest.raises(ProviderError) as missing_version:
        unversioned.call(ctx, "GET", f"/prices/{price_id}")
    assert missing_version.value.status == 400
    with pytest.raises(Exception, match="no write permit"):
        paddle.PADDLE.call(ctx, "POST", "/transactions", json={"items": []})
    real = replace(ctx, credentials=lambda: {"api_key": "pdl_sdbx_apikey_" + "0" * 30})
    with pytest.raises(ProviderError) as refused, write_permit("test"):
        paddle.CheckoutConnector().execute(real, paddle.CheckoutTransaction(**_checkout(price_id)), "k")
    assert refused.value.kind == "auth"
