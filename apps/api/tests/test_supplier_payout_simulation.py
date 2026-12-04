"""Fictional supplier payments exercise the real Gluons gateway and signed limits."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderError, ProviderResult, Readback, classify_http
from gluons.core import new_id, utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient

PAYOUT = "fixture.supplier.payout"
HOST = "payouts.example.test"
SUPPLIER = "workshop-materials-cooperative"


class SupplierPayout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payee: str
    destination: str
    invoice: str
    amount_minor: int = Field(gt=0, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class FictionalPayoutProvider:
    def __init__(self):
        self.balance = 500_000
        self.destination = "fixture-destination-v1"
        self.payouts = {}
        self.ledger = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == HOST
        authorization = request.headers.get("Authorization")
        if authorization != "Fixture Treasury" and (authorization != "Fixture Reconciler" or request.method != "GET"):
            return httpx.Response(403)
        path = request.url.path
        if request.method == "GET" and path == f"/payees/{SUPPLIER}":
            return httpx.Response(200, json={"destination": self.destination, "verified": True})
        if request.method == "GET" and path == "/statement":
            return httpx.Response(200, json={"balance_minor": self.balance, "entries": self.ledger})
        if request.method == "GET" and path.startswith("/payouts/"):
            payout = self.payouts.get(path.removeprefix("/payouts/"))
            return httpx.Response(200, json=payout) if payout else httpx.Response(404)
        assert request.method == "POST" and path == "/payouts"
        data = json.loads(request.content)
        key = request.headers["Idempotency-Key"]
        if key in self.payouts:
            return httpx.Response(409)
        if (data["payee"] != SUPPLIER or data["destination"] != self.destination
                or data["currency"] != "INR" or data["amount_minor"] > self.balance):
            return httpx.Response(422)
        record = {**data, "id": f"fixture-payout-{len(self.payouts) + 1}", "status": "paid"}
        self.payouts[key] = record
        self.balance -= data["amount_minor"]
        self.ledger.append({"payout": record["id"], "delta_minor": -data["amount_minor"]})
        return httpx.Response(504, json={"error": "fixture response lost after debit"})

    def return_payment(self, key):
        payout = self.payouts[key]
        if payout["status"] == "paid":
            payout["status"] = "returned"
            self.balance += payout["amount_minor"]
            self.ledger.append({"payout": payout["id"], "delta_minor": payout["amount_minor"]})


class PayoutConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        assert ctx.environment == "simulator" and ctx.transport is not None
        return GuardedClient((HOST,), transport=ctx.transport, headers={"Authorization": ctx.credentials()["authorization"]})

    def prepare(self, ctx: ConnectorContext, payload: SupplierPayout) -> dict:
        return {"would_pay": payload.model_dump()}

    def execute(self, ctx: ConnectorContext, payload: SupplierPayout, idempotency_key: str) -> ProviderResult:
        client = self.client(ctx)
        try:
            payee = client.get(f"https://{HOST}/payees/{payload.payee}").raise_for_status().json()
            if not payee.get("verified") or payee["destination"] != payload.destination:
                raise ProviderError("permanent", "The confirmed payout destination changed.")
            reply = client.post(f"https://{HOST}/payouts", json=payload.model_dump(), headers={"Idempotency-Key": idempotency_key})
            if reply.status_code >= 400:
                raise classify_http(reply.status_code)
            return ProviderResult(reply.json()["id"], {"lookup_key": idempotency_key})
        finally:
            client.close()

    def _lookup(self, ctx: ConnectorContext, key: str) -> dict | None:
        client = self.client(ctx)
        try:
            reply = client.get(f"https://{HOST}/payouts/{key}")
            return None if reply.status_code == 404 else reply.raise_for_status().json()
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: SupplierPayout, idempotency_key: str) -> ProviderResult | None:
        record = self._lookup(ctx, idempotency_key)
        return ProviderResult(record["id"], {"lookup_key": idempotency_key}) if record else None

    def verify(self, ctx: ConnectorContext, payload: SupplierPayout, result: ProviderResult) -> Readback:
        record = self._lookup(ctx, result.receipt["lookup_key"])
        exact = bool(record and record["status"] == "paid" and record["id"] == result.provider_object_id
                     and all(record.get(key) == value for key, value in payload.model_dump().items()))
        return Readback(found=record is not None, matches=exact, record=record or {})


def test_fictional_supplier_payout_enforces_approval_limits_and_independent_readback(world, monkeypatch):
    provider = FictionalPayoutProvider()
    spec = ActionSpec(name=PAYOUT, permission="purchase", risk_tier="R3", capability="payments", input_model=SupplierPayout,
                      description="Pay a fictional supplier invoice", amount_minor=lambda payout: payout.amount_minor,
                      resources=lambda payout: {"recipient": payout.payee}, required_scopes={"fixture_payouts": ("send_fixture",)})
    monkeypatch.setitem(actions._ACTIONS, spec.name, spec)
    monkeypatch.setitem(actions._CONNECTORS, ("fixture_payouts", spec.name), PayoutConnector())
    automation = world.order_automation()
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider="fixture_payouts", environment="simulator",
            external_account_id=connection_id, account_display="Fictional treasury", granted_scopes=["send_fixture"],
            credential_ref=vault.store(db, world.tenant_id, "fixture_payouts", {"authorization": "Fixture Treasury"}),
            account_confirmed_at=utcnow(), created_by=world.user_id,
        ))
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        signed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "currency": "INR", "allowed_actions": [PAYOUT], "connection_ids": [connection_id],
            "per_action_limit_minor": 320_000, "spend_limit_minor_per_month": 500_000,
            "resource_filters": {PAYOUT: {"allowed_recipients": [SUPPLIER]}},
        })
        policy.sign(db, world.owner, signed.id)

    payment = {"payee": SUPPLIER, "destination": provider.destination, "invoice": "northline-fixture-invoice",
               "amount_minor": 300_000, "currency": "INR"}
    request = gateway.ActionRequest(tenant_id=world.tenant_id, automation_id=automation["id"], connection_id=connection_id,
                                    mode="supervised", action=PAYOUT, input=payment,
                                    idempotency_key="original-destination", skill_actions=(PAYOUT,),
                                    transport=httpx.MockTransport(provider.handle))

    def owner_approves(action_request):
        waiting = gateway.execute(action_request)
        assert waiting.status == "waiting_approval" and provider.ledger == []
        with tenant_tx(world.tenant_id, world.user_id) as db:
            approvals.decide(db, world.owner, waiting.approval_id, "approve")

    assert "RECIPIENT_NOT_ALLOWED" in gateway.execute(replace(request, input=payment | {"payee": "unapproved"})).reasons
    assert "POLICY_CURRENCY_MISMATCH" in gateway.execute(replace(request, input=payment | {"currency": "USD"})).reasons
    owner_approves(request)
    provider.destination = "fixture-destination-v2"
    refused = gateway.execute(request)
    assert not refused.verified and provider.ledger == []
    confirmed = replace(request, input=payment | {"destination": provider.destination}, idempotency_key="new-approved-destination")
    owner_approves(confirmed)
    lost = gateway.execute(confirmed)
    assert lost.status == "retry" and "OUTCOME_UNCERTAIN" in lost.reasons
    second_invoice = replace(confirmed, input=confirmed.input | {"invoice": "another-fixture-invoice"}, idempotency_key="over-budget")
    assert "MONTHLY_SPEND_LIMIT_EXCEEDED" in gateway.execute(second_invoice).reasons
    recovered = gateway.execute(confirmed)
    assert recovered.verified and gateway.execute(confirmed).duplicate
    assert len(provider.payouts) == 1 and provider.balance == 200_000
    provider.return_payment(confirmed.idempotency_key)
    provider.return_payment(confirmed.idempotency_key)
    with httpx.Client(base_url=f"https://{HOST}", transport=httpx.MockTransport(provider.handle),
                      headers={"Authorization": "Fixture Reconciler"}) as reconciler:
        statement = reconciler.get("/statement").raise_for_status().json()
        assert statement == {"balance_minor": 500_000, "entries": [
            {"payout": recovered.provider_object_id, "delta_minor": -300_000},
            {"payout": recovered.provider_object_id, "delta_minor": 300_000},
        ]}
        assert reconciler.get(f"/payouts/{confirmed.idempotency_key}").raise_for_status().json()["status"] == "returned"
