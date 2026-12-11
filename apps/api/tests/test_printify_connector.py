"""Printify orders and send-to-production through the real gateway against the offline simulator.

Simulator evidence only: no Printify shop, token or network call is involved. The simulator answers
Printify's documented paths and error body, so these tests prove connector, gateway and readback
behaviour, not that Printify accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import printify
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [printify.CREATE, printify.SEND]
SHOP = 8_101
PRODUCT = "6611aa22bb33cc44dd55ee66"
ADDRESS = {"first_name": "Lena", "last_name": "Kim", "country": "DE", "address1": "Hauptstr. 5", "city": "Berlin", "zip": "10115"}
ORDER_INPUT = {"shop_id": SHOP, "line_items": [{"product_id": PRODUCT, "variant_id": 17_001, "quantity": 2}],
               "address_to": ADDRESS, "max_cost_minor": 2_000, "currency": "USD", "reference": "order-3001"}


def _setup(world) -> tuple[str, str]:
    printify.seed_product(world.tenant_id, shop_id=SHOP, product_id=PRODUCT, variants={17_001: 650})
    connection_id = connect(world, "printify")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="USD", limit_minor=5_000)


def _place(world, automation_id: str, connection_id: str, key: str, **changes) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, printify.CREATE, {**ORDER_INPUT, **changes}, key))


def test_the_catalog_reports_printify_actions_and_simulator_but_no_live_connection():
    view = catalog.get("printify").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("printify") == ["orders.read", "orders.write"]


def test_an_order_is_placed_once_read_back_and_never_notifies_the_customer(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, printify.CREATE, ORDER_INPUT, "order-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    order = objects("printify", world.tenant_id, "order")[0]
    assert order["status"] == "on-hold" and order["total_price"] + order["total_shipping"] == 1_750
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(posted("printify", world.tenant_id, f"/v1/shops/{SHOP}/orders.json")) == 1


def test_shadow_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, printify.CREATE, ORDER_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["customer_notified_by_printify"] is False
    assert posted("printify", world.tenant_id, "/") == []


def test_a_lost_order_response_is_found_by_its_external_id(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, printify.CREATE, ORDER_INPUT, "lost-order")
    simulator.inject_fault("printify", world.tenant_id, "POST", rf"/v1/shops/{SHOP}/orders\.json", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("printify", world.tenant_id, "order")) == 1


def test_an_order_priced_above_the_approval_fails_readback(world):
    connection_id, automation_id = _setup(world)
    result = _place(world, automation_id, connection_id, "too-dear", max_cost_minor=1_500)
    assert result.status == "mismatch" and "cost_exceeds_approved" in result.warnings


def test_send_to_production_checks_cost_and_status_and_is_sent_once(world):
    connection_id, automation_id = _setup(world)
    placed = _place(world, automation_id, connection_id, "send-order")

    def send(max_cost: int, key: str) -> gateway.ActionResult:
        return approve_and_run(world, request(world, automation_id, connection_id, printify.SEND, {
            "shop_id": SHOP, "order_id": placed.provider_object_id, "max_cost_minor": max_cost, "currency": "USD"}, key))

    too_low = send(1_000, "send-too-low")
    assert too_low.status == "failed" and "cost_exceeds_approved" in too_low.warnings[0]
    sent = send(1_750, "send-ok")
    assert sent.verified and sent.status == "success", sent.reasons
    again = send(1_800, "send-again")
    assert again.status == "failed" and "order_not_waiting_for_approval" in again.warnings[0]
    assert len(posted("printify", world.tenant_id, f"/v1/shops/{SHOP}/orders/{placed.provider_object_id}/")) == 1


def test_a_lost_send_is_recovered_without_sending_again(world):
    connection_id, automation_id = _setup(world)
    placed = _place(world, automation_id, connection_id, "lost-send-order")
    action = request(world, automation_id, connection_id, printify.SEND, {
        "shop_id": SHOP, "order_id": placed.provider_object_id, "max_cost_minor": 2_000, "currency": "USD"}, "lost-send")
    simulator.inject_fault("printify", world.tenant_id, "POST", r".+/send_to_production\.json", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("printify", world.tenant_id, f"/v1/shops/{SHOP}/orders/{placed.provider_object_id}/")) == 1


def test_a_payment_failure_after_sending_fails_readback(world):
    connection_id, automation_id = _setup(world)
    placed = _place(world, automation_id, connection_id, "unpaid-order")
    original = printify.SendToProductionConnector.execute

    def unpaid(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("printify", ctx.tenant_id).objects[f"order:{payload.order_id}"]["status"] = "payment-not-received"
        return result

    printify.SendToProductionConnector.execute = unpaid
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, printify.SEND, {
            "shop_id": SHOP, "order_id": placed.provider_object_id, "max_cost_minor": 2_000, "currency": "USD"}, "unpaid"))
    finally:
        printify.SendToProductionConnector.execute = original
    assert result.status == "mismatch" and "status" in result.warnings


def test_a_simulator_token_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="printify", environment="production",
                          external_account_id="printify-fixture", account_display="Printify (fixture)",
                          granted_scopes=["orders.read", "orders.write"], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "printify", simulator.credential("printify"))))
    automation_id = automation(world, ACTIONS, [connection_id], limit_minor=5_000)
    action = replace(request(world, automation_id, connection_id, printify.CREATE, ORDER_INPUT, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_the_simulator_refuses_a_reused_external_id_and_a_default_user_agent():
    tenant = "org_printify_sim_" + new_id("t")
    printify.seed_product(tenant, shop_id=1, product_id=PRODUCT, variants={1: 100})
    credential = simulator.credential("printify")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="printify", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    body = {"external_id": "same", "line_items": [{"product_id": PRODUCT, "variant_id": 1, "quantity": 1}], "address_to": ADDRESS}
    with write_permit("test"):
        first = printify.PRINTIFY.call(ctx, "POST", "/v1/shops/1/orders.json", json=body)
        with pytest.raises(ProviderError) as reused:
            printify.PRINTIFY.call(ctx, "POST", "/v1/shops/1/orders.json", json=body)
        assert reused.value.status == 409 and "8503" in str(reused.value)
        with pytest.raises(ProviderError) as anonymous:
            printify.PRINTIFY.call(ctx, "POST", "/v1/shops/1/orders.json", json={**body, "external_id": "other"},
                                   headers={"User-Agent": "python-httpx/0.28"})
        assert anonymous.value.status == 400
    listed = printify.PRINTIFY.call(ctx, "GET", "/v1/shops/1/orders.json", params={"external_id": "same"})
    assert [row["id"] for row in listed["data"]] == [first["id"]]
