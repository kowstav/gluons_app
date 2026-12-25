"""Shippo shipments and label purchases through the real gateway against the offline simulator.

Simulator evidence only: no Shippo account, token or network call is involved. The simulator answers
Shippo's documented paths and object shapes, so these tests prove connector, gateway and readback
behaviour, not that Shippo accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import shippo
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [shippo.SHIPMENT, shippo.LABEL]
ORIGIN = {"name": "Studio North", "street1": "1 Mill St", "city": "Austin", "state": "TX", "zip": "78701", "country": "US"}
TO = {"name": "Sam Lee", "street1": "77 Pine Ave", "city": "Denver", "state": "CO", "zip": "80202", "country": "US"}
PARCEL = {"length": "10", "width": "8", "height": "4", "distance_unit": "in", "weight": "2", "mass_unit": "lb"}
SHIPMENT_INPUT = {"address_from": ORIGIN, "address_to": TO, "parcels": [PARCEL], "reference": "order-4001"}


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "shippo")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="USD", limit_minor=5_000)


def _rates(world, automation_id: str, connection_id: str, key: str) -> list[dict]:
    result = approve_and_run(world, request(world, automation_id, connection_id, shippo.SHIPMENT, SHIPMENT_INPUT, key))
    assert result.verified, result.reasons
    return result.receipt["rates"]


def _label(rate: dict, max_amount: int, **changes) -> dict:
    return {"rate_id": rate["rate_id"], "max_amount_minor": max_amount, "currency": "USD", "reference": "order-4001", **changes}


def test_the_catalog_reports_shippo_actions_and_simulator_but_no_live_connection():
    view = catalog.get("shippo").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("shippo") == []


def test_a_shipment_returns_rates_buys_nothing_and_is_never_duplicated(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, shippo.SHIPMENT, SHIPMENT_INPUT, "shipment-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert [rate["amount_minor"] for rate in result.receipt["rates"]] == [625, 1_380]
    assert result.receipt["charged"] is False
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert objects("shippo", world.tenant_id, "transactions") == []


def test_shadow_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, shippo.SHIPMENT, SHIPMENT_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["charges"] is False
    assert posted("shippo", world.tenant_id, "/") == []


def test_a_label_over_the_approved_amount_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    express = _rates(world, automation_id, connection_id, "rates-dear")[1]
    result = approve_and_run(world, request(world, automation_id, connection_id, shippo.LABEL, _label(express, 1_000), "dear"))
    assert result.status == "failed" and "amount_exceeds_approved" in result.warnings[0]
    other_currency = gateway.execute(request(world, automation_id, connection_id, shippo.LABEL,
                                             _label(express, 2_000, currency="EUR"), "euro"))
    assert other_currency.status == "denied"
    assert posted("shippo", world.tenant_id, "/transactions") == []


def test_a_label_is_bought_once_and_its_signed_url_stays_out_of_the_receipt(world):
    connection_id, automation_id = _setup(world)
    ground = _rates(world, automation_id, connection_id, "rates-label")[0]
    action = request(world, automation_id, connection_id, shippo.LABEL, _label(ground, 700), "label-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.receipt["tracking_number"].startswith("SIM") and result.receipt["amount_minor"] == 625
    assert "label_url" not in result.receipt
    assert objects("shippo", world.tenant_id, "transactions")[0]["metadata"] == result.receipt["gluons_key"]
    again = gateway.execute(action)
    assert again.duplicate
    assert len(posted("shippo", world.tenant_id, "/transactions")) == 1


def test_a_lost_label_response_is_found_by_its_marker(world):
    connection_id, automation_id = _setup(world)
    ground = _rates(world, automation_id, connection_id, "rates-lost")[0]
    action = request(world, automation_id, connection_id, shippo.LABEL, _label(ground, 700), "lost-label")
    simulator.inject_fault("shippo", world.tenant_id, "POST", r"/transactions/", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("shippo", world.tenant_id, "transactions")) == 1


def test_a_queued_label_is_read_again_not_bought_again(world):
    connection_id, automation_id = _setup(world)
    ground = _rates(world, automation_id, connection_id, "rates-queued")[0]
    original = shippo.LabelConnector.execute

    def queued(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("shippo", ctx.tenant_id).objects[f"transactions:{result.provider_object_id}"].update(
            status="QUEUED", label_url=None)
        return result

    action = request(world, automation_id, connection_id, shippo.LABEL, _label(ground, 700), "queued")
    shippo.LabelConnector.execute = queued
    try:
        pending = approve_and_run(world, action)
    finally:
        shippo.LabelConnector.execute = original
    assert pending.status == "retry" and "VERIFICATION_PENDING" in pending.reasons
    assert shippo.finish_queued_labels(world.tenant_id) == 1
    done = gateway.execute(action)
    assert done.verified, done.reasons
    assert len(posted("shippo", world.tenant_id, "/transactions")) == 1


def test_a_live_token_on_a_test_mode_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="shippo", environment="sandbox",
                          external_account_id="shippo-fixture", account_display="Shippo test mode (fixture)",
                          granted_scopes=[], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "shippo", {"api_key": "shippo_live_" + "0" * 40})))
    automation_id = automation(world, ACTIONS, [connection_id], limit_minor=5_000)
    action = replace(request(world, automation_id, connection_id, shippo.SHIPMENT, SHIPMENT_INPUT, "wrong-mode"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_a_test_token_reaches_the_shippo_host_with_the_pinned_version():
    """Provider double, not Shippo: checks the request Gluons would send in test mode."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"object_id": "a" * 32, "amount": "6.25", "currency": "USD"})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="shippo", environment="sandbox",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "shippo_test_" + "0" * 40})
    check = shippo.LabelConnector().prepare(ctx, shippo.LabelPurchase(rate_id="a" * 32, max_amount_minor=700, reference="x"))
    assert check["rate"]["amount_minor"] == 625 and check["test_mode"] is True
    assert seen[0].url.host == "api.goshippo.com" and seen[0].headers["shippo-api-version"] == "2018-02-08"
    assert seen[0].headers["authorization"].startswith("ShippoToken shippo_test_")


def test_the_simulator_sells_a_rate_once_and_requires_the_token_scheme():
    tenant = "org_shippo_sim_" + new_id("t")
    credential = simulator.credential("shippo")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="shippo", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    with write_permit("test"):
        shipment = shippo.SHIPPO.call(ctx, "POST", "/shipments/", json={"address_from": ORIGIN, "address_to": TO,
                                                                         "parcels": [PARCEL], "async": False})
        rate = shipment["rates"][0]["object_id"]
        shippo.SHIPPO.call(ctx, "POST", "/transactions/", json={"rate": rate, "async": False})
        with pytest.raises(ProviderError) as twice:
            shippo.SHIPPO.call(ctx, "POST", "/transactions/", json={"rate": rate, "async": False})
        assert twice.value.status == 400
        with pytest.raises(ProviderError) as bearer:
            shippo.SHIPPO.call(ctx, "GET", "/shipments/", headers={"Authorization": f"Bearer {credential['api_key']}"})
        assert bearer.value.kind == "auth"
