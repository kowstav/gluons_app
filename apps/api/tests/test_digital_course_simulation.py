"""Digital purchase, payment and independently verified learner access."""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderResult, Readback, classify_http
from gluons.core import new_id, utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from test_commerce_payment_simulation import merchant_store as merchant_store
from test_commerce_payment_simulation import mutate, order_event

ACCESS = "fixture.course.access"
REFUND = "fixture.course.refund"
PROVIDER = "fixture_courses"
PAYMENTS = "fixture_course_payments"
HOST = "classroom.example.test"
ORIGIN = f"https://{HOST}"


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course: str
    learner: str
    order: str
    access: Literal["granted", "revoked"]
    payment_state: Literal["authorized", "captured", "refunded"]


class Refund(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order: str
    amount_minor: int = Field(strict=True, gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class Classroom:
    def __init__(self, simulator):
        self.simulator = simulator
        self.versions = {}
        self.access = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == HOST
        auth = request.headers.get("Authorization")
        if request.method == "GET" and request.url.path == "/lesson":
            if auth != "Fixture signed-in learner":
                return httpx.Response(403)
            return httpx.Response(200, json={"record": self.access}) if self.access and self.access["access"] == "granted" else httpx.Response(403)
        if auth not in ("Fixture course operator", "Fixture course verifier"):
            return httpx.Response(403)
        if request.method == "GET":
            assert request.url.path.startswith("/access/")
            result = self.versions.get(request.url.path.removeprefix("/access/"))
            return httpx.Response(200, json=result) if result else httpx.Response(404)
        if auth != "Fixture course operator":
            return httpx.Response(403)
        assert request.method == "POST" and request.url.path == "/access"
        payload = json.loads(request.content)
        scene = self.simulator.scenario
        if (payload["course"], payload["learner"], payload["order"]) != (scene["course"], scene["learner"], scene["order"]["id"]):
            return httpx.Response(422)
        with httpx.Client(base_url=self.simulator.origin, transport=self.simulator.transport()) as payments:
            payment = payments.get("/simulation/statement", headers={"Authorization": "Fixture finance"}).raise_for_status().json()
        expected_refund = self.simulator.order_total if payload["access"] == "revoked" else 0
        expected_state = "refunded" if expected_refund else "captured"
        if (payment["captured_minor"] != self.simulator.order_total or payment["refunds_minor"] != expected_refund
                or payment["currency"] != scene["currency"] or payload["payment_state"] != expected_state):
            return httpx.Response(422, json={"error": "payment_does_not_support_access_change"})
        if self.access is not None and self.access["access"] == payload["access"]:
            return httpx.Response(409)
        key = request.headers["Idempotency-Key"]
        record = {**payload, "id": f"fixture-entitlement-v{len(self.versions) + 1}"}
        self.versions[key] = self.access = record
        # The classroom writes independently and can lose the response after granting.
        return httpx.Response(504) if payload["access"] == "granted" else httpx.Response(200, json=record)


class AccessConnector:
    def _client(self, ctx, credential: str):
        assert ctx.transport is not None and ctx.environment == "simulator"
        return GuardedClient((HOST,), transport=ctx.transport, headers={"Authorization": ctx.credentials()[credential]})

    def prepare(self, ctx: ConnectorContext, payload: AccessChange) -> dict:
        return payload.model_dump()

    def execute(self, ctx: ConnectorContext, payload: AccessChange, idempotency_key: str) -> ProviderResult:
        client = self._client(ctx, "writer")
        try:
            reply = client.post(f"{ORIGIN}/access", json=payload.model_dump(), headers={"Idempotency-Key": idempotency_key})
            if reply.status_code >= 400:
                raise classify_http(reply.status_code)
            return ProviderResult(reply.json()["id"], {"key": idempotency_key})
        finally:
            client.close()

    def _read(self, ctx, key):
        client = self._client(ctx, "reader")
        try:
            reply = client.get(f"{ORIGIN}/access/{key}")
            return None if reply.status_code == 404 else reply.raise_for_status().json()
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: AccessChange, idempotency_key: str) -> ProviderResult | None:
        row = self._read(ctx, idempotency_key)
        return ProviderResult(row["id"], {"key": idempotency_key}) if row else None

    def verify(self, ctx: ConnectorContext, payload: AccessChange, result: ProviderResult) -> Readback:
        row = self._read(ctx, result.receipt["key"])
        return Readback(found=row is not None, matches=row == (payload.model_dump() | {"id": result.provider_object_id}), record=row or {})


class RefundConnector:
    def __init__(self, simulator):
        self.simulator = simulator

    def prepare(self, ctx: ConnectorContext, payload: Refund) -> dict:
        return payload.model_dump()

    def execute(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult:
        assert ctx.environment == "simulator" and ctx.transport is not None
        client = GuardedClient((self.simulator.shop,), transport=ctx.transport,
                               headers={"Authorization": ctx.credentials()["finance"]})
        try:
            response = client.post(f"{self.simulator.origin}/simulation/refund", json=payload.model_dump(),
                                   headers={"Idempotency-Key": idempotency_key})
            if response.status_code >= 400:
                raise classify_http(response.status_code)
            return ProviderResult(idempotency_key, {})
        finally:
            client.close()

    def _read(self, ctx, key):
        assert ctx.environment == "simulator" and ctx.transport is not None
        client = GuardedClient((self.simulator.shop,), transport=ctx.transport,
                               headers={"Authorization": ctx.credentials()["verifier"]})
        try:
            response = client.get(f"{self.simulator.origin}/simulation/refunds/{key}")
            return None if response.status_code == 404 else response.raise_for_status().json()
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult | None:
        return ProviderResult(idempotency_key, {}) if self._read(ctx, idempotency_key) is not None else None

    def verify(self, ctx: ConnectorContext, payload: Refund, result: ProviderResult) -> Readback:
        row = self._read(ctx, result.provider_object_id)
        expected = payload.model_dump() | {"status": "refunded", "refund_id": result.provider_object_id}
        return Readback(found=row is not None, matches=row == expected, record=row or {})


def _access_request(world, monkeypatch, classroom, scene):
    spec = ActionSpec(name=ACCESS, permission="publish", risk_tier="R3", capability="records", input_model=AccessChange,
                      description="Change fictional course access", resources=lambda change: {"recipient": change.learner},
                      required_scopes={PROVIDER: ("manage_access",)})
    monkeypatch.setitem(actions._ACTIONS, ACCESS, spec)
    monkeypatch.setitem(actions._CONNECTORS, (PROVIDER, ACCESS), AccessConnector())
    refund_spec = ActionSpec(name=REFUND, permission="refund", risk_tier="R3", capability="payments", input_model=Refund,
                             description="Refund a fictional digital purchase", amount_minor=lambda refund: refund.amount_minor,
                             required_scopes={PAYMENTS: ("refund",)})
    monkeypatch.setitem(actions._ACTIONS, REFUND, refund_spec)
    monkeypatch.setitem(actions._CONNECTORS, (PAYMENTS, REFUND), RefundConnector(classroom.simulator))
    automation = world.order_automation()
    connection_id = new_id("con")
    payment_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider=PROVIDER, environment="simulator",
            external_account_id=connection_id, account_display="Indigo Classroom", granted_scopes=["manage_access"],
            credential_ref=vault.store(db, world.tenant_id, PROVIDER, {
                "writer": "Fixture course operator", "reader": "Fixture course verifier",
            }),
            account_confirmed_at=utcnow(), created_by=world.user_id,
        ))
        db.add(Connection(
            id=payment_id, tenant_id=world.tenant_id, provider=PAYMENTS, environment="simulator",
            external_account_id=classroom.simulator.shop, account_display="Indigo Treasury", granted_scopes=["refund"],
            credential_ref=vault.store(db, world.tenant_id, PAYMENTS, {
                "finance": "Fixture finance", "verifier": "Fixture refund verifier",
            }),
            account_confirmed_at=utcnow(), created_by=world.user_id,
        ))
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        signed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "allowed_actions": [ACCESS, REFUND], "connection_ids": [connection_id, payment_id],
            "currency": scene["currency"], "per_action_limit_minor": scene["refund_minor"],
            "spend_limit_minor_per_month": scene["refund_minor"],
            "resource_filters": {ACCESS: {"allowed_recipients": [scene["learner"]]}},
        })
        policy.sign(db, world.owner, signed.id)
    grant = gateway.ActionRequest(
        tenant_id=world.tenant_id, automation_id=automation["id"], connection_id=connection_id,
        mode="supervised", action=ACCESS, skill_actions=(ACCESS,), idempotency_key="indigo-first-grant",
        input={"learner": scene["learner"], "course": scene["course"], "order": scene["order"]["id"],
               "access": "granted", "payment_state": "captured"},
        transport=httpx.MockTransport(classroom.handle),
    )
    refund = replace(grant, action=REFUND, skill_actions=(REFUND,), connection_id=payment_id,
                     idempotency_key="indigo-full-refund",
                     input={"order": scene["order"]["id"], "amount_minor": scene["refund_minor"], "currency": scene["currency"]},
                     transport=classroom.simulator.transport())
    return grant, refund


def _approve(world, request):
    pending = gateway.execute(request)
    assert pending.status == "waiting_approval", pending.reasons
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, pending.approval_id, "approve")


@pytest.mark.parametrize("merchant_store", ["indigo-checkout.json"], indirect=True)
def test_indigo_course_access_requires_capture_and_revokes_after_full_refund(merchant_store, world, monkeypatch):
    simulator, browser, headers, plan_id, _ = merchant_store
    scene = simulator.scenario
    assert scene["catalog_price_minor"] - scene["coupon_minor"] == scene["order"]["product_minor"]
    assert scene["order"]["shipping_minor"] == 0
    classroom = Classroom(simulator)
    grant, refund = _access_request(world, monkeypatch, classroom, scene)
    payment = {"amount_minor": simulator.order_total, "currency": scene["currency"]}
    checkout_path = f"/v1/commerce/plans/{plan_id}/readiness"
    with httpx.Client(base_url=simulator.origin, transport=simulator.transport()) as provider, httpx.Client(
        base_url=ORIGIN, transport=httpx.MockTransport(classroom.handle), headers={"Authorization": "Fixture signed-in learner"}
    ) as learner:
        mutate(provider, "apply", "merchant", "indigo-apply", business_record="fixture_registration",
               representative_record="fixture_person", destination="fixture_payout_account").raise_for_status()
        mutate(provider, "review", "reviewer", "indigo-review", decision="approve").raise_for_status()
        mutate(provider, "checkout", "buyer", "indigo-checkout", **payment, method="fixture_challenge").raise_for_status()
        mutate(provider, "challenge", "buyer", "indigo-challenge", decision="confirm").raise_for_status()
        assert learner.get("/lesson").status_code == 403
        premature = replace(grant, idempotency_key="indigo-premature-grant", input=grant.input | {"payment_state": "authorized"})
        _approve(world, premature)
        assert not gateway.execute(premature).verified and not classroom.versions
        assert "APPROVAL_ALREADY_USED" in gateway.execute(replace(premature, idempotency_key="indigo-no-reuse")).reasons
        mutate(provider, "capture", "processor", "indigo-capture", **payment).raise_for_status()
        observed = browser.post(checkout_path, headers=headers, params={"order_id": scene["order"]["id"]}).raise_for_status().json()
        assert observed["test_order_payment_observed"] and not observed["test_checkout_verified"]
        _approve(world, grant)
        assert gateway.execute(grant).status == "retry"
        active = gateway.execute(grant)
        assert active.verified and gateway.execute(grant).duplicate
        assert learner.get("/lesson").raise_for_status().json()["record"]["id"] == active.provider_object_id
        assert len(classroom.versions) == 1
        assert mutate(provider, "refund", "buyer", "indigo-denied", **payment).status_code == 403
        _approve(world, refund)
        statement = provider.get("/simulation/statement", headers={"Authorization": "Fixture finance"}).raise_for_status()
        assert statement.json()["refunds_minor"] == 0
        assert gateway.execute(refund).verified and gateway.execute(refund).duplicate
        revoke = replace(grant, idempotency_key="indigo-revoke-on-refund",
                         input=grant.input | {"access": "revoked", "payment_state": "refunded"})
        _approve(world, revoke)
        assert learner.get("/lesson").status_code == 200
        assert gateway.execute(revoke).verified
        assert learner.get("/lesson").status_code == 403

        late_paid = {"admin_graphql_api_id": scene["order"]["id"], "financial_status": "paid", "updated_at": "2026-12-04T10:00:00Z"}
        received = order_event(browser, simulator, "indigo-delayed-capture", **late_paid).raise_for_status().json()
        assert received["evidence"]["provider_record"]["displayFinancialStatus"] == "REFUNDED"
        assert order_event(browser, simulator, "indigo-delayed-capture", **late_paid).raise_for_status().json()["status"] == "duplicate"
        assert gateway.execute(grant).duplicate
        assert learner.get("/lesson").status_code == 403
        assert len(classroom.versions) == 2
