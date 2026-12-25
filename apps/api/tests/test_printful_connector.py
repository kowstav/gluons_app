"""Printful draft orders and submissions through the real gateway against the offline simulator.

Simulator evidence only: no Printful store, token or network call is involved. The simulator answers
Printful's documented paths and envelopes, so these tests prove connector, gateway and readback
behaviour, not that Printful accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import printful
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [printful.DRAFT, printful.SUBMIT]
RECIPIENT = {"name": "Asha Rao", "address1": "19 Lake Road", "city": "Portland", "state_code": "OR", "country_code": "US",
             "zip": "97205"}
DRAFT_INPUT = {"recipient": RECIPIENT, "reference": "order-2001",
               "items": [{"sync_variant_id": 4001, "quantity": 2}, {"external_variant_id": "mug-11oz", "quantity": 1}]}


def _setup(world) -> tuple[str, str]:
    printful.seed_variant(world.tenant_id, sync_variant_id=4001, external_variant_id="tee-black-m", price="12.50")
    printful.seed_variant(world.tenant_id, sync_variant_id=4002, external_variant_id="mug-11oz", price="8.00")
    connection_id = connect(world, "printful")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="USD", limit_minor=10_000)


def _draft(world, automation_id: str, connection_id: str, key: str) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, printful.DRAFT, DRAFT_INPUT, key))


def test_the_catalog_reports_printful_actions_and_simulator_but_no_live_connection():
    view = catalog.get("printful").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("printful") == ["orders"]


def test_a_draft_is_read_back_uncharged_and_never_duplicated(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, printful.DRAFT, DRAFT_INPUT, "draft-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.receipt["status"] == "draft" and result.receipt["charged"] is False
    assert result.receipt["total_minor"] == 2 * 1_250 + 800 + 499
    assert receipt_environment(world, result.receipt_id) == "simulator"
    order = objects("printful", world.tenant_id, "order")[0]
    assert order["status"] == "draft" and len(order["external_id"]) == 32
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(posted("printful", world.tenant_id, "/orders")) == 1


def test_shadow_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, printful.DRAFT, DRAFT_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["charges"] is False
    assert posted("printful", world.tenant_id, "/") == []


def test_a_lost_draft_response_is_found_by_its_external_id(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, printful.DRAFT, DRAFT_INPUT, "lost-draft")
    simulator.inject_fault("printful", world.tenant_id, "POST", r"/orders", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("printful", world.tenant_id, "order")) == 1


def test_submitting_checks_the_total_then_reads_the_submission_back(world):
    connection_id, automation_id = _setup(world)
    draft = _draft(world, automation_id, connection_id, "submit-draft")
    order_id = int(draft.provider_object_id)

    def submit(max_total: int, key: str, currency: str = "USD") -> gateway.ActionResult:
        return approve_and_run(world, request(world, automation_id, connection_id, printful.SUBMIT, {
            "order_id": order_id, "max_total_minor": max_total, "currency": currency, "reference": "order-2001"}, key))

    too_low = submit(3_000, "submit-too-low")
    assert too_low.status == "failed" and "total_exceeds_approved" in too_low.warnings[0]
    assert posted("printful", world.tenant_id, f"/orders/{order_id}/confirm") == []
    submitted = submit(3_799, "submit-ok")
    assert submitted.verified, submitted.reasons
    assert objects("printful", world.tenant_id, "order")[0]["status"] == "pending"
    twice = submit(3_800, "submit-twice")
    assert twice.status == "failed" and "order_not_a_draft" in twice.warnings[0]
    assert len(posted("printful", world.tenant_id, f"/orders/{order_id}/confirm")) == 1


def test_a_lost_submission_is_not_sent_twice(world):
    connection_id, automation_id = _setup(world)
    draft = _draft(world, automation_id, connection_id, "lost-submit-draft")
    action = request(world, automation_id, connection_id, printful.SUBMIT, {
        "order_id": int(draft.provider_object_id), "max_total_minor": 5_000, "currency": "USD", "reference": "x"}, "lost-submit")
    simulator.inject_fault("printful", world.tenant_id, "POST", r"/orders/\d+/confirm", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("printful", world.tenant_id, "/orders/")) == 1


def test_a_changed_order_fails_readback(world):
    connection_id, automation_id = _setup(world)
    original = printful.DraftOrderConnector.execute

    def edited(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("printful", ctx.tenant_id).objects[f"order:{result.provider_object_id}"]["items"][0]["quantity"] = 5
        return result

    printful.DraftOrderConnector.execute = edited
    try:
        result = _draft(world, automation_id, connection_id, "edited")
    finally:
        printful.DraftOrderConnector.execute = original
    assert not result.verified and result.status == "mismatch" and "items" in result.warnings


def test_a_simulator_token_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="printful", environment="production",
                          external_account_id="printful-fixture", account_display="Printful (fixture)",
                          granted_scopes=["orders"], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "printful", simulator.credential("printful"))))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, printful.DRAFT, DRAFT_INPUT, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_an_account_token_sends_the_store_header_to_the_production_host():
    """Provider double, not Printful: checks the request Gluons would send for an account-level token."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"code": 200, "result": {"id": 7, "external_id": "gl-x", "status": "draft"}})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="printful", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "pf_" + "0" * 20, "store_id": 123})
    assert printful.SubmitOrderConnector().lookup(ctx, printful.SubmitOrder(
        order_id=7, max_total_minor=100, currency="USD", reference="x"), "k") is None
    assert seen[0].url.host == "api.printful.com" and seen[0].headers["x-pf-store-id"] == "123"


def test_printful_has_no_sandbox_host():
    ctx = ConnectorContext(tenant_id="org_x", connection_id=None, provider="printful", environment="sandbox",
                           external_account_id=None, metadata={}, credentials=lambda: {"api_key": "pf_" + "0" * 20})
    with pytest.raises(ProviderError) as refused:
        printful.SubmitOrderConnector().prepare(ctx, printful.SubmitOrder(order_id=7, max_total_minor=100, currency="USD",
                                                                          reference="x"))
    assert refused.value.kind == "permanent" and "no separate sandbox" in str(refused.value)


def test_the_simulator_keeps_external_ids_unique_and_only_submits_drafts():
    tenant = "org_printful_sim_" + new_id("t")
    printful.seed_variant(tenant, sync_variant_id=1, external_variant_id="a", price="5.00")
    credential = simulator.credential("printful")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="printful", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    body = {"external_id": "same-id", "recipient": RECIPIENT, "items": [{"sync_variant_id": 1, "quantity": 1}]}
    with write_permit("test"):
        order = printful.PRINTFUL.call(ctx, "POST", "/orders", json=body)["result"]
        with pytest.raises(ProviderError) as reused:
            printful.PRINTFUL.call(ctx, "POST", "/orders", json=body)
        assert reused.value.status == 400
        printful.PRINTFUL.call(ctx, "POST", f"/orders/{order['id']}/confirm")
        with pytest.raises(ProviderError):
            printful.PRINTFUL.call(ctx, "POST", f"/orders/{order['id']}/confirm")
    assert printful.PRINTFUL.call(ctx, "GET", "/orders/@same-id")["result"]["status"] == "pending"
