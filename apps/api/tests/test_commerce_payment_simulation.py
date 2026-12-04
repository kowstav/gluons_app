"""Northline checkout, owner controls and independent fictional provider readback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from commerce_payment_simulator import AUTHORIZATION_CODE, CLIENT_ID, CLIENT_SECRET, ORDERS_SCOPE, PaymentSimulator
from gluons import approvals, launch
from gluons.api.app import create_app
from gluons.commerce import shopify
from gluons.config import get_settings
from gluons.core import utcnow
from gluons.db.models import Connection, LaunchEvidence
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from helpers import World
from test_api_foundation import signed_in_org


@pytest.fixture
def merchant_store(world, monkeypatch, request):
    simulator = PaymentSimulator(world.tenant_id.split("_", 1)[1][:12])
    if hasattr(request, "param"):
        scene = Path(__file__).with_name("fixtures") / request.param
        simulator.scenario = json.loads(scene.read_text(encoding="utf-8"))
    shop = simulator.shop
    settings = get_settings()
    monkeypatch.setattr(settings, "shopify_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "shopify_client_secret", CLIENT_SECRET)
    monkeypatch.setattr(settings, "shopify_pilot_shops", shop)

    def sandbox_client(allowed_hosts, *, transport=None):
        assert allowed_hosts == (shop,) and transport is None
        return GuardedClient(allowed_hosts, transport=simulator.transport())

    monkeypatch.setattr(shopify, "GuardedClient", sandbox_client)
    plan = launch.create_plan(world.owner, goal=f"Launch a fictional offer for {simulator.scenario['business']}",
                              country=simulator.scenario["country"])
    started = launch.start(world.owner, plan["id"], plan["version"])
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, started["state"]["approval_id"], "approve")
    plan = launch.resume(world.owner, plan["id"], started["version"])

    with TestClient(create_app()) as browser:
        headers = signed_in_org(browser, world)
        started = browser.post("/v1/commerce/shopify/sessions", headers=headers, json={
            "shop": shop, "capabilities": ["monitor_orders", "payment_status"], "plan_id": plan["id"],
        }).raise_for_status().json()
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        params = {"shop": shop, "state": state, "code": AUTHORIZATION_CODE, "timestamp": str(int(utcnow().timestamp()))}
        body = "&".join(f"{key}={value}" for key, value in sorted(params.items())).encode()
        params["hmac"] = hmac.new(CLIENT_SECRET.encode(), body, hashlib.sha256).hexdigest()
        callback = browser.get("/v1/commerce/shopify/callback", params=params, follow_redirects=False)
        assert callback.status_code == 303 and callback.headers["location"].endswith(f"/setup/{started['session_id']}")
        session = browser.get(f"/v1/commerce/shopify/sessions/{started['session_id']}").raise_for_status().json()
        connection_id = session["connection_id"]
        browser.post(f"/v1/connections/{connection_id}/confirm", headers=headers).raise_for_status()
        # The real connector recognizes a developer shop as sandbox. This test-only fixture
        # records the narrower evidence class before binding it to a Gluons plan.
        with tenant_tx(world.tenant_id, world.user_id) as db:
            db.get(Connection, connection_id).environment = "simulator"
        browser.post(f"/v1/business-launch/plans/{plan['id']}/store", headers=headers, json={
            "connection_id": connection_id, "expected_version": plan["version"],
        }).raise_for_status()
        yield simulator, browser, headers, plan["id"], connection_id


def mutate(provider: httpx.Client, command: str, actor: str, key: str, **body):
    return provider.post(f"/simulation/{command}", headers={"Authorization": f"Fixture {actor}", "Idempotency-Key": key}, json=body)


def order_event(browser, simulator, delivery_id, **body):
    content = json.dumps(body).encode()
    signature = base64.b64encode(hmac.new(CLIENT_SECRET.encode(), content, hashlib.sha256).digest()).decode()
    return browser.post("/v1/commerce/shopify/webhooks", content=content, headers={
        "X-Shopify-Hmac-Sha256": signature, "X-Shopify-Webhook-Id": delivery_id,
        "X-Shopify-Topic": "orders/paid", "X-Shopify-Shop-Domain": simulator.shop,
    })


def test_northline_merchant_checkout_refund_and_settlement_reconcile(merchant_store, world, record_property):
    simulator, browser, headers, plan_id, _ = merchant_store
    order_id = simulator.scenario["order"]["id"]
    endpoint = f"/v1/commerce/plans/{plan_id}/readiness"
    payment = {"amount_minor": simulator.order_total, "currency": simulator.scenario["currency"]}
    application = {"business_record": "fixture_registration", "representative_record": "fixture_person",
                   "destination": "fixture_payout_account"}
    with httpx.Client(base_url=simulator.origin, transport=simulator.transport()) as provider:
        blocked = browser.post(endpoint, headers=headers).raise_for_status().json()
        assert blocked["payments"]["status"] == "requires_owner_action" and not blocked["store_live"]
        assert mutate(provider, "checkout", "buyer", "premature", **payment, method="fixture_challenge").status_code == 409
        assert mutate(provider, "apply", "merchant", "missing", business_record="fixture_registration").status_code == 409
        assert mutate(provider, "apply", "merchant", "apply", **application).raise_for_status().json()["status"] == "pending_review"
        assert mutate(provider, "review", "merchant", "self-approve", decision="approve").status_code == 403
        assert mutate(provider, "review", "reviewer", "correct", decision="correct").raise_for_status().json()["status"] == "requires_correction"
        mutate(provider, "apply", "merchant", "resubmit", **application).raise_for_status()
        assert mutate(provider, "review", "reviewer", "approve", decision="approve").raise_for_status().json()["status"] == "active"
        active = browser.post(endpoint, headers=headers).raise_for_status().json()
        assert active["payments"]["status"] == "setup_completed" and not active["payments"]["kyc_verified"]
        assert active["readiness"]["checks"]["payment_eligibility"]["provider_observation"]["environment"] == "simulator"

        assert mutate(provider, "checkout", "buyer", "wrong-currency", method="fixture_challenge",
                      **(payment | {"currency": "USD"})).status_code == 409
        assert mutate(provider, "checkout", "buyer", "declined", **payment, method="fixture_declined").raise_for_status().json()["status"] == "declined"
        mutate(provider, "checkout", "buyer", "checkout-1", **payment, method="fixture_challenge").raise_for_status()
        mutate(provider, "challenge", "buyer", "challenge-1", decision="expire").raise_for_status()
        mutate(provider, "checkout", "buyer", "checkout-2", **payment, method="fixture_challenge").raise_for_status()
        mutate(provider, "challenge", "buyer", "challenge-2", decision="confirm").raise_for_status()
        pre_capture = browser.post(endpoint, headers=headers, params={"order_id": order_id}).raise_for_status().json()
        assert not pre_capture["test_order_payment_observed"]

        simulator.drop_response_for = "capture"
        with pytest.raises(httpx.ReadTimeout):
            mutate(provider, "capture", "processor", "capture", **payment)
        paid = browser.post(endpoint, headers=headers, params={"order_id": order_id}).raise_for_status().json()
        assert paid["test_order_payment_observed"] and paid["order"]["provider_record"]["id"] == order_id
        assert not paid["test_checkout_verified"] and not paid["readiness"]["payment_verified"]
        assert paid["readiness"] == browser.get(f"/v1/business-launch/plans/{plan_id}").raise_for_status().json()["readiness"]
        event = {"admin_graphql_api_id": order_id, "financial_status": "paid", "updated_at": "2026-12-04T10:00:00Z"}
        received = order_event(browser, simulator, "fixture-evt1", **event).raise_for_status().json()
        assert received["status"] == "recorded" and received["evidence"]["payment_confirmed"]
        assert order_event(browser, simulator, "fixture-evt1", **event).raise_for_status().json()["status"] == "duplicate"
        assert mutate(provider, "capture", "processor", "capture", **payment).raise_for_status().json()["capture_id"] == "fixture_capture_4301"
        assert mutate(provider, "capture", "processor", "duplicate-capture", **payment).status_code == 409
        assert mutate(provider, "capture", "processor", "capture", **(payment | {"amount_minor": 1})).status_code == 409
        refund = {"amount_minor": simulator.scenario["refund_minor"], "currency": payment["currency"]}
        first = mutate(provider, "refund", "finance", "refund", **refund).raise_for_status().json()
        assert first == mutate(provider, "refund", "finance", "refund", **refund).raise_for_status().json()
        late = order_event(browser, simulator, "fixture-evt0", **(event | {"updated_at": "2026-12-04T09:59:00Z"}))
        assert late.raise_for_status().json()["evidence"]["provider_record"]["displayFinancialStatus"] == "PARTIALLY_REFUNDED"
        mutate(provider, "settle", "processor", "settle").raise_for_status()
        assert mutate(provider, "settle", "processor", "duplicate-settlement").status_code == 409
        statement = provider.get("/simulation/statement", headers={"Authorization": "Fixture finance"}).raise_for_status().json()
        assert statement == {"environment": "simulator", "currency": payment["currency"], "available_minor": 0,
                             "captured_minor": simulator.order_total, "refunds_minor": refund["amount_minor"],
                             "fees_minor": simulator.scenario["processor_fee_minor"],
                             "settled_minor": simulator.scenario["expected_net_settlement_minor"]}

        mutate(provider, "review", "reviewer", "restrict", decision="restrict").raise_for_status()
        restricted = browser.post(endpoint, headers=headers).raise_for_status().json()
        assert restricted["payments"]["status"] == "requires_owner_action"
        assert restricted["readiness"]["checks"]["payment_eligibility"]["provider_observation"]["provider_status"] == "requires_owner_action"
        assert not restricted["store_live"]
    with tenant_tx(world.tenant_id) as db:
        observations = db.scalars(select(LaunchEvidence).where(LaunchEvidence.kind == "provider_readiness")).all()
        assert observations and all(row.is_test and row.detail["environment"] == "simulator" for row in observations)
    record_property("scenario_version", simulator.scenario["version"])
    record_property("evidence_environment", "simulator")
    record_property("settled_minor", statement["settled_minor"])


@pytest.mark.parametrize("removed_by", ["gluons", "provider"])
def test_store_order_scope_must_exist_on_both_sides(merchant_store, world, removed_by):
    simulator, browser, headers, plan_id, connection_id = merchant_store
    if removed_by == "provider":
        simulator.scopes.remove(ORDERS_SCOPE)
    else:
        with tenant_tx(world.tenant_id) as db:
            connection = db.get(Connection, connection_id)
            connection.granted_scopes = [scope for scope in connection.granted_scopes if scope != ORDERS_SCOPE]
    endpoint = f"/v1/commerce/plans/{plan_id}/readiness"
    response = browser.post(endpoint, headers=headers, params={"order_id": simulator.scenario["order"]["id"]})
    assert response.status_code == 403 and response.json()["error"]["code"] == "ORDER_READ_SCOPE_REQUIRED"
    if removed_by == "gluons":
        callback = order_event(browser, simulator, "fixture-evt2", admin_graphql_api_id=simulator.scenario["order"]["id"])
        assert callback.status_code == 403 and callback.json()["error"]["code"] == "ORDER_READ_SCOPE_REQUIRED"
    assert "GluonsOrderEvidence" not in simulator.queries
    with TestClient(create_app()) as other_browser:
        other_headers = signed_in_org(other_browser, World.create("Fictional unrelated merchant"))
        assert other_browser.post(endpoint, headers=other_headers).status_code == 404
