"""CJdropshipping orders and balance payments through the real gateway against the offline simulator.

Simulator evidence only: no CJ account, key or network call is involved. The simulator answers CJ's
documented paths, envelope and error codes, so these tests prove connector, gateway and readback
behaviour, not that CJ accepted anything. The production token exchange is checked against a
labelled provider double.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import cjdropshipping as cj
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [cj.CREATE, cj.PAY]
CREATE_PATH = "/api2.0/v1/shopping/order/createOrderV2"
PAY_PATH = "/api2.0/v1/shopping/pay/payBalance"


def _setup(world, *, currency: str = "USD") -> tuple[str, str]:
    connection_id = connect(world, "cjdropshipping")
    return connection_id, automation(world, ACTIONS, [connection_id], currency=currency, limit_minor=20_000)


def _order(vid: str = "VID-SIM-1", quantity: int = 2, logistic: str = "Simulated Economy") -> dict:
    return {"products": [{"vid": vid, "quantity": quantity}], "logistic_name": logistic,
            "shipping": {"customer_name": "Ada Buyer", "country_code": "US", "country": "United States",
                         "province": "CA", "city": "Oakland", "address": "1 Test Way", "zip": "94607"}}


def _orders(world) -> list[dict]:
    return [row for key, row in simulator.state("cjdropshipping", world.tenant_id).objects.items() if key.startswith("order:")]


def _create(world, connection_id: str, automation_id: str, key: str = "create-1", **kwargs) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, cj.CREATE, _order(**kwargs), key))


def test_the_catalog_reports_cj_actions_and_simulator_but_no_live_connection():
    view = catalog.get("cjdropshipping").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("cjdropshipping") == []


def test_an_unpaid_order_is_created_then_paid_from_the_balance_and_read_back(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=10)
    cj.seed_balance(world.tenant_id, "100.00")
    created = _create(world, connection_id, automation_id)
    assert created.verified and created.status == "success", created.reasons
    assert receipt_environment(world, created.receipt_id) == "simulator"
    order = _orders(world)[0]
    assert order["orderStatus"] == "CREATED" and order["orderAmount"] == 29.0  # 2 x 12.50 + 3.50 + 0.50
    assert simulator.state("cjdropshipping", world.tenant_id).objects["balance"]["amount"] == 100
    paid = approve_and_run(world, request(world, automation_id, connection_id, cj.PAY,
                                          {"order_id": order["orderId"], "max_total_minor": 3_000}, "pay-1"))
    assert paid.verified and paid.status == "success", paid.reasons
    assert order["orderStatus"] == "UNSHIPPED" and len(posted("cjdropshipping", world.tenant_id, PAY_PATH)) == 1
    assert str(simulator.state("cjdropshipping", world.tenant_id).objects["balance"]["amount"]) == "71.00"


def test_shadow_reads_stock_and_freight_and_creates_nothing(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=10)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, cj.CREATE, _order(), "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["check"]["stock"] == {"VID-SIM-1": 10}
    names = [option["logistic_name"] for option in preview.preview["check"]["freight_options_usd"]]
    assert names == ["Simulated Economy", "Simulated Express"]
    assert posted("cjdropshipping", world.tenant_id, CREATE_PATH) == [] and _orders(world) == []


def test_short_stock_or_a_carrier_cj_does_not_quote_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=1)
    short = _create(world, connection_id, automation_id, key="short")
    assert short.status == "failed" and "insufficient_stock:VID-SIM-1" in short.warnings[0]
    cj.seed_variant(world.tenant_id, "VID-SIM-2", price="5.00", stock=50)
    carrier = _create(world, connection_id, automation_id, key="carrier", vid="VID-SIM-2", logistic="Teleport")
    assert carrier.status == "failed" and "logistic_not_offered" in carrier.warnings[0]
    assert posted("cjdropshipping", world.tenant_id, CREATE_PATH) == []


def test_a_lost_create_response_is_recovered_by_order_number_without_a_second_order(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=10)
    action = request(world, automation_id, connection_id, cj.CREATE, _order(), "lost-create")
    simulator.inject_fault("cjdropshipping", world.tenant_id, "POST", CREATE_PATH, 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_orders(world)) == 1 and len(posted("cjdropshipping", world.tenant_id, CREATE_PATH)) == 1


def test_payment_is_refused_over_the_approved_total_or_balance_and_in_another_currency(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=10)
    cj.seed_balance(world.tenant_id, "10.00")
    assert _create(world, connection_id, automation_id).verified
    order_id = _orders(world)[0]["orderId"]
    over = approve_and_run(world, request(world, automation_id, connection_id, cj.PAY,
                                          {"order_id": order_id, "max_total_minor": 2_000}, "over"))
    assert over.status == "failed" and "total_exceeds_approved" in over.warnings[0]
    broke = approve_and_run(world, request(world, automation_id, connection_id, cj.PAY,
                                           {"order_id": order_id, "max_total_minor": 3_000}, "broke"))
    assert broke.status == "failed" and "balance_insufficient" in broke.warnings[0]
    euros = gateway.execute(request(world, automation_id, connection_id, cj.PAY,
                                    {"order_id": order_id, "max_total_minor": 3_000, "currency": "EUR"}, "euros"))
    assert euros.status == "denied"
    assert posted("cjdropshipping", world.tenant_id, PAY_PATH) == []


def test_a_lost_payment_response_is_read_back_and_never_paid_twice(world):
    connection_id, automation_id = _setup(world)
    cj.seed_variant(world.tenant_id, "VID-SIM-1", price="12.50", stock=10)
    cj.seed_balance(world.tenant_id, "100.00")
    assert _create(world, connection_id, automation_id).verified
    order_id = _orders(world)[0]["orderId"]
    action = request(world, automation_id, connection_id, cj.PAY, {"order_id": order_id, "max_total_minor": 3_000}, "lost-pay")
    simulator.inject_fault("cjdropshipping", world.tenant_id, "POST", PAY_PATH, 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("cjdropshipping", world.tenant_id, PAY_PATH)) == 1
    assert str(simulator.state("cjdropshipping", world.tenant_id).objects["balance"]["amount"]) == "71.00"


def test_a_simulator_key_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="cjdropshipping", environment="production",
                          external_account_id="cj-fixture", account_display="CJ (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "cjdropshipping", simulator.credential("cjdropshipping"))))
    automation_id = automation(world, ACTIONS, [connection_id], limit_minor=20_000)
    action = replace(request(world, automation_id, connection_id, cj.PAY, {"order_id": "SIM000000000001",
                                                                          "max_total_minor": 3_000}, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def _double_ctx(handler) -> ConnectorContext:
    return ConnectorContext(tenant_id="org_double", connection_id=None, provider="cjdropshipping", environment="production",
                            external_account_id=None, metadata={}, transport=httpx.MockTransport(handler),
                            credentials=lambda: {"api_key": "CJ0000000@api@" + "0" * 32})


def test_production_exchanges_the_api_key_for_a_token_and_sends_it_in_the_cj_header():
    """Provider double, not CJ: checks the requests Gluons would send in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/authentication/getAccessToken"):
            return httpx.Response(200, json={"code": 200, "result": True, "data": {"accessToken": "tok-" + "1" * 20}})
        if req.url.path.endswith("/getBalance"):
            return httpx.Response(200, json={"code": 200, "result": True, "data": {"amount": 50.0}})
        return httpx.Response(200, json={"code": 200, "result": True, "data": {
            "orderId": "2001", "orderNum": "n", "orderStatus": "UNPAID", "orderAmount": 20.5, "currency": "USD"}})

    preview = cj.PayOrderConnector().prepare(_double_ctx(double), cj.PayOrder(order_id="2001", max_total_minor=3_000))
    assert preview["order"]["problems"] == [] and preview["order"]["total_minor"] == 2_050
    login = seen[0]
    assert login.url.host == "developers.cjdropshipping.com" and login.url.path == "/api2.0/v1/authentication/getAccessToken"
    assert login.method == "POST" and b'"apiKey"' in login.content and "cj-access-token" not in login.headers
    assert all(req.headers["cj-access-token"] == "tok-" + "1" * 20 for req in seen[1:])


def test_an_auth_code_inside_a_200_reply_asks_the_owner_to_reconnect():
    """Provider double, not CJ."""
    def double(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 1600001, "result": False, "message": "Invalid API key or access token",
                                         "data": None})

    with pytest.raises(ProviderError) as refused:
        cj.PayOrderConnector().prepare(_double_ctx(double), cj.PayOrder(order_id="2001", max_total_minor=3_000))
    assert refused.value.kind == "auth" and "1600001" in str(refused.value)
