"""Shiprocket orders and courier assignment through the real gateway against the offline simulator.

Simulator evidence only: no Shiprocket account, API user or network call is involved. The simulator
answers Shiprocket's documented paths and bodies, so these tests prove connector, gateway and
readback behaviour, not that Shiprocket accepted anything. The login exchange is checked against a
labelled provider double.
"""
from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import shiprocket
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [shiprocket.ORDER, shiprocket.AWB]
CUSTOMER = {"first_name": "Meera", "last_name": "Iyer", "address": "12 MG Road", "city": "Bengaluru", "pincode": "560001",
            "state": "Karnataka", "email": "buyer@example.test", "phone": "9876543210"}
ORDER_INPUT = {"pickup_location": "Studio", "order_date": "2026-12-11", "customer": CUSTOMER, "payment_method": "Prepaid",
               "items": [{"name": "Block print kurta", "sku": "KURTA-M", "units": 2, "selling_price_minor": 149_900}],
               "length_cm": "30", "breadth_cm": "25", "height_cm": "5", "weight_kg": "0.8", "reference": "order-5001"}


def _setup(world) -> tuple[str, str]:
    shiprocket.seed_pickup_location(world.tenant_id, "Studio")
    connection_id = connect(world, "shiprocket")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="INR", limit_minor=50_000)


def _order(world, automation_id: str, connection_id: str, key: str) -> gateway.ActionResult:
    result = approve_and_run(world, request(world, automation_id, connection_id, shiprocket.ORDER, ORDER_INPUT, key))
    assert result.verified, result.reasons
    return result


def _assign(order: gateway.ActionResult, courier_id: int, max_freight: int) -> dict:
    return {"order_id": int(order.provider_object_id), "shipment_id": order.receipt["shipment_id"], "courier_id": courier_id,
            "pickup_postcode": "110001", "delivery_postcode": "560001", "weight_kg": "0.8", "max_freight_minor": max_freight}


def test_the_catalog_reports_shiprocket_actions_and_simulator_but_no_live_connection():
    view = catalog.get("shiprocket").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert view["regions"] == ["IN"] and accounts.simulator_scopes("shiprocket") == []


def test_an_order_is_created_once_and_read_back_without_a_courier(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, shiprocket.ORDER, ORDER_INPUT, "order-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    stored = objects("shiprocket", world.tenant_id, "order")[0]
    assert stored["status"] == "NEW" and stored["shipments"]["awb"] is None and stored["total"] == "2998"
    again = gateway.execute(action)
    assert again.duplicate and len(posted("shiprocket", world.tenant_id, "/v1/external/orders/create")) == 1


def test_shadow_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, shiprocket.ORDER, ORDER_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["charges"] is False
    assert posted("shiprocket", world.tenant_id, "/") == []


def test_a_lost_order_response_is_found_by_its_channel_order_id(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, shiprocket.ORDER, ORDER_INPUT, "lost-order")
    simulator.inject_fault("shiprocket", world.tenant_id, "POST", r"/v1/external/orders/create/adhoc", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("shiprocket", world.tenant_id, "order")) == 1


def test_a_part_rupee_price_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    odd = {**ORDER_INPUT, "items": [{**ORDER_INPUT["items"][0], "selling_price_minor": 149_950}]}
    result = approve_and_run(world, request(world, automation_id, connection_id, shiprocket.ORDER, odd, "paise"))
    assert result.status == "failed" and "whole-rupee" in result.warnings[0]
    assert posted("shiprocket", world.tenant_id, "/") == []


def test_courier_assignment_checks_the_quote_and_assigns_once(world):
    connection_id, automation_id = _setup(world)
    order = _order(world, automation_id, connection_id, "awb-order")

    def assign(courier_id: int, max_freight: int, key: str) -> gateway.ActionResult:
        return approve_and_run(world, request(world, automation_id, connection_id, shiprocket.AWB,
                                              _assign(order, courier_id, max_freight), key))

    dear = assign(902, 10_000, "awb-dear")
    assert dear.status == "failed" and "rate_exceeds_approved" in dear.warnings[0]
    unknown = assign(999, 10_000, "awb-unknown")
    assert unknown.status == "failed" and "courier_not_serviceable" in unknown.warnings[0]
    assert posted("shiprocket", world.tenant_id, "/v1/external/courier/assign") == []
    assigned = assign(901, 8_000, "awb-ok")
    assert assigned.verified and assigned.provider_object_id.startswith("SIM"), assigned.reasons
    assert assigned.receipt["quoted_rate_minor"] == 7_800 and assigned.receipt["rate_source"] == "estimated"
    again = assign(902, 20_000, "awb-again")
    assert again.status == "failed" and "awb_already_assigned" in again.warnings[0]
    assert len(posted("shiprocket", world.tenant_id, "/v1/external/courier/assign")) == 1


def test_a_lost_assignment_is_recovered_from_the_order(world):
    connection_id, automation_id = _setup(world)
    order = _order(world, automation_id, connection_id, "lost-awb-order")
    action = request(world, automation_id, connection_id, shiprocket.AWB, _assign(order, 901, 8_000), "lost-awb")
    simulator.inject_fault("shiprocket", world.tenant_id, "POST", r"/v1/external/courier/assign/awb", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("shiprocket", world.tenant_id, "/v1/external/courier/assign")) == 1


def test_a_simulator_credential_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="shiprocket", environment="production",
                          external_account_id="shiprocket-fixture", account_display="Shiprocket (fixture)",
                          granted_scopes=[], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "shiprocket", simulator.credential("shiprocket"))))
    automation_id = automation(world, ACTIONS, [connection_id], currency="INR", limit_minor=50_000)
    action = replace(request(world, automation_id, connection_id, shiprocket.ORDER, ORDER_INPUT, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_each_step_logs_in_and_uses_the_token_only_for_its_own_requests():
    """Provider double, not Shiprocket: checks the login exchange Gluons would make in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={"id": 1, "token": "issued-token-123"})
        return httpx.Response(200, json={"data": {"id": 42, "shipments": {"id": 7, "awb": "AWB1"}}})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="shiprocket", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"email": "api-user@example.test", "password": "pw-" + "0" * 12})
    payload = shiprocket.AssignCourier(order_id=42, shipment_id=7, courier_id=1, pickup_postcode="110001",
                                       delivery_postcode="560001", weight_kg="1", max_freight_minor=10_000)
    found = shiprocket.AssignCourierConnector().lookup(ctx, payload, "k")
    assert found is not None and found.provider_object_id == "AWB1"
    login, show = seen
    assert login.url.host == "apiv2.shiprocket.in" and login.method == "POST" and "authorization" not in login.headers
    assert json.loads(login.content) == {"email": "api-user@example.test", "password": "pw-" + "0" * 12}
    assert show.url.path == "/v1/external/orders/show/42" and show.headers["authorization"] == "Bearer issued-token-123"


def test_the_simulator_never_reuses_an_order_id_and_needs_a_known_pickup_location():
    tenant = "org_shiprocket_sim_" + new_id("t")
    shiprocket.seed_pickup_location(tenant, "Main")
    credential = simulator.credential("shiprocket")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="shiprocket", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    body = {"order_id": "same", "order_date": "2026-12-11", "pickup_location": "Main", "billing_customer_name": "A",
            "billing_address": "B", "billing_city": "C", "billing_pincode": 560001, "billing_state": "K", "billing_country": "India",
            "billing_email": "a@example.test", "billing_phone": 9876543210, "shipping_is_billing": True,
            "order_items": [{"name": "X", "sku": "X", "units": 1, "selling_price": 100}], "payment_method": "Prepaid",
            "sub_total": 100, "length": 1, "breadth": 1, "height": 1, "weight": 0.5}
    with write_permit("test"):
        shiprocket.SHIPROCKET.call(ctx, "POST", "/v1/external/orders/create/adhoc", json=body)
        with pytest.raises(ProviderError) as reused:
            shiprocket.SHIPROCKET.call(ctx, "POST", "/v1/external/orders/create/adhoc", json=body)
        assert reused.value.status == 422
        with pytest.raises(ProviderError) as unknown:
            shiprocket.SHIPROCKET.call(ctx, "POST", "/v1/external/orders/create/adhoc",
                                       json={**body, "order_id": "other", "pickup_location": "Elsewhere"})
        assert unknown.value.status == 422
