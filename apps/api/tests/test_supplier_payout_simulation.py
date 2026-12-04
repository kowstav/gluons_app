"""Fictional supplier payments exercise the real Gluons gateway and signed limits."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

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
RECORDS = "purchasing.example.test"
SUPPLIER = "workshop-materials-cooperative"
PURCHASE_ORDER = "northline-po-workshop-kits"
INVOICE = "northline-fixture-invoice"
ORDER_QUANTITY = 30
ORDER_TOTAL = 300_000


class SupplierPayout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payee: str
    destination: str
    purchase_order: str
    invoice: str
    invoice_revision: int = Field(gt=0, strict=True)
    amount_minor: int = Field(gt=0, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class PurchasingRecords:
    """A seeded approved purchase order with independently entered receipts and invoices."""

    def __init__(self):
        self.receipts = {}
        self.invoice = None

    def match(self) -> dict:
        quantity = sum(self.receipts.values())
        invoice = self.invoice
        return {"purchase_order": PURCHASE_ORDER, "received_quantity": quantity, "invoice": invoice,
                "matched": bool(invoice and quantity == ORDER_QUANTITY and invoice["quantity"] == ORDER_QUANTITY
                                and invoice["amount_minor"] == ORDER_TOTAL and invoice["currency"] == "INR")}

    @staticmethod
    def supports(payment: dict, match: dict) -> bool:
        invoice = match["invoice"]
        return (match["matched"] and payment["purchase_order"] == match["purchase_order"]
                and invoice["id"] == payment["invoice"] and invoice["revision"] == payment["invoice_revision"]
                and invoice["amount_minor"] == payment["amount_minor"] and invoice["currency"] == payment["currency"])

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == RECORDS
        path = request.url.path
        actor = request.headers.get("Authorization")
        if request.method == "GET" and path == f"/match/{INVOICE}":
            if actor != "Fixture independent purchasing reader":
                return httpx.Response(403)
            return httpx.Response(200, json=self.match())
        if request.method == "POST" and path == "/receipts":
            if actor != "Fixture warehouse":
                return httpx.Response(403)
            delivered = json.loads(request.content)
            reference, quantity = delivered["id"], delivered["quantity"]
            if delivered["purchase_order"] != PURCHASE_ORDER:
                return httpx.Response(422)
            if reference in self.receipts:
                return httpx.Response(200 if self.receipts[reference] == quantity else 409)
            if not 0 < quantity <= ORDER_QUANTITY - sum(self.receipts.values()):
                return httpx.Response(422)
            self.receipts[reference] = quantity
            return httpx.Response(200, json=delivered)
        if request.method == "POST" and path == "/invoices":
            if actor != "Fixture supplier":
                return httpx.Response(403)
            invoice = json.loads(request.content)
            if (invoice["purchase_order"] != PURCHASE_ORDER or invoice["id"] != INVOICE
                    or invoice["revision"] != (self.invoice["revision"] + 1 if self.invoice else 1)):
                return httpx.Response(409)
            self.invoice = invoice
            return httpx.Response(200, json=invoice)
        return httpx.Response(404)


class FictionalPayoutProvider:
    def __init__(self, records):
        self.records = records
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
                or data["currency"] != "INR" or data["amount_minor"] > self.balance
                or not self.records.supports(data, self.records.match())):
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
    def __init__(self, records_transport):
        self.records_transport = records_transport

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
            records = GuardedClient((RECORDS,), transport=self.records_transport,
                                    headers={"Authorization": ctx.credentials()["records_reader"]})
            try:
                response = records.get(f"https://{RECORDS}/match/{payload.invoice}")
                if response.status_code >= 400:
                    raise classify_http(response.status_code)
                match = response.json()
            finally:
                records.close()
            if not PurchasingRecords.supports(payload.model_dump(), match):
                raise ProviderError("permanent", "The approved invoice, purchase order and receipts do not agree.")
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
    purchasing = PurchasingRecords()
    provider = FictionalPayoutProvider(purchasing)
    records_transport = httpx.MockTransport(purchasing.handle)
    spec = ActionSpec(name=PAYOUT, permission="purchase", risk_tier="R3", capability="payments", input_model=SupplierPayout,
                      description="Pay a fictional supplier invoice", amount_minor=lambda payout: payout.amount_minor,
                      resources=lambda payout: {"recipient": payout.payee}, required_scopes={"fixture_payouts": ("send_fixture",)})
    monkeypatch.setitem(actions._ACTIONS, spec.name, spec)
    monkeypatch.setitem(actions._CONNECTORS, ("fixture_payouts", spec.name), PayoutConnector(records_transport))
    automation = world.order_automation()
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider="fixture_payouts", environment="simulator",
            external_account_id=connection_id, account_display="Fictional treasury", granted_scopes=["send_fixture"],
            credential_ref=vault.store(db, world.tenant_id, "fixture_payouts", {
                "authorization": "Fixture Treasury", "records_reader": "Fixture independent purchasing reader",
            }),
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

    payment = {"payee": SUPPLIER, "destination": provider.destination, "purchase_order": PURCHASE_ORDER,
               "invoice": INVOICE, "invoice_revision": 1, "amount_minor": ORDER_TOTAL, "currency": "INR"}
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
    updated_destination = payment | {"destination": provider.destination}
    warehouse = {"Authorization": "Fixture warehouse"}
    supplier = {"Authorization": "Fixture supplier"}
    first_delivery = {"id": "fixture-partial-receipt", "purchase_order": PURCHASE_ORDER, "quantity": 15}
    invoice = {"id": INVOICE, "purchase_order": PURCHASE_ORDER, "quantity": ORDER_QUANTITY,
               "amount_minor": ORDER_TOTAL, "currency": "INR", "revision": 1}
    with httpx.Client(base_url=f"https://{RECORDS}", transport=records_transport) as records:
        assert records.post("/receipts", headers=supplier, json=first_delivery).status_code == 403
        records.post("/receipts", headers=warehouse, json=first_delivery).raise_for_status()
        records.post("/receipts", headers=warehouse, json=first_delivery).raise_for_status()
        records.post("/invoices", headers=supplier, json=invoice).raise_for_status()
        partial = replace(request, input=updated_destination, idempotency_key="payout-partial-receipt")
        owner_approves(partial)
        assert not gateway.execute(partial).verified and provider.ledger == []
        records.post("/receipts", headers=warehouse, json=first_delivery | {"id": "fixture-final-receipt"}).raise_for_status()
        records.post("/invoices", headers=supplier, json=invoice | {"revision": 2, "amount_minor": ORDER_TOTAL + 1000}).raise_for_status()
        mismatch = replace(request, input=updated_destination | {"invoice_revision": 2}, idempotency_key="payout-mismatched-invoice")
        owner_approves(mismatch)
        assert not gateway.execute(mismatch).verified and provider.ledger == []
        records.post("/invoices", headers=supplier, json=invoice | {"revision": 3}).raise_for_status()

    confirmed = replace(request, input=updated_destination | {"invoice_revision": 3}, idempotency_key="payout-matched-invoice")
    owner_approves(confirmed)
    second_invoice = replace(confirmed, input=confirmed.input | {"invoice": "another-fixture-invoice"}, idempotency_key="over-budget")
    owner_approves(second_invoice)
    payout_dispatched = Event()
    finish_first_payout = Event()

    def wait_at_provider(outbound: httpx.Request) -> httpx.Response:
        if outbound.method == "POST":
            payout_dispatched.set()
            assert finish_first_payout.wait(10), "The competing payout check did not finish."
        return provider.handle(outbound)

    # The committed pending receipt must count before the provider has moved any funds.
    with ThreadPoolExecutor(max_workers=1) as executor:
        first_attempt = executor.submit(gateway.execute, replace(confirmed, transport=httpx.MockTransport(wait_at_provider)))
        try:
            assert payout_dispatched.wait(10), "The first approved payout did not reach the treasury."
            assert "MONTHLY_SPEND_LIMIT_EXCEEDED" in gateway.execute(second_invoice).reasons
            assert provider.ledger == []
        finally:
            finish_first_payout.set()
        lost = first_attempt.result(timeout=10)
    assert lost.status == "retry" and "OUTCOME_UNCERTAIN" in lost.reasons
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
