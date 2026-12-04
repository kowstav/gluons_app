"""Fictional service jobs, accepted work and draft invoices with separate evidence."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons import actions, approvals, events, gateway, policy, tasks, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderResult, Readback, classify_http
from gluons.authz import Role
from gluons.core import new_id, utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from gluons.runtime import worker
from helpers import add_member, make_user
from test_business_rehearsal import _dispatch_facts, _draft, _shadow, _submit

SERVICE = "fixture.service.record"
PROVIDER = "fixture_fieldstone"
ORIGIN = "https://fieldstone.example.test"
HOST = "fieldstone.example.test"
JOB = "fieldstone-job-34"


class ServiceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: str
    stage: Literal["booked", "invoice_draft"]
    quote_revision: int = Field(gt=0)
    quote_minor: int = Field(gt=0)
    currency: Literal["INR"]
    technician: str
    service_evidence: Literal["quote_accepted", "work_accepted", "deposit_paid"]


class Fieldstone:
    def __init__(self):
        self.quote_revision = 1
        self.quote_minor = 320000
        self.accepted_quote = None
        self.booked = False
        self.deposit_paid = False
        self.work_done = False
        self.accepted = False
        self.records = {}
        self.invoice_dispute = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == HOST
        path = request.url.path
        actor = request.headers.get("Authorization")
        if request.method == "GET" and path.startswith("/records/"):
            if actor != "Fixture independent reader":
                return httpx.Response(403)
            record = self.records.get(path.removeprefix("/records/"))
            return httpx.Response(200, json=record) if record else httpx.Response(404)
        if request.method == "GET" and path == "/quotes/current":
            if actor != "Fixture customer":
                return httpx.Response(403)
            return httpx.Response(200, json={"quote_revision": self.quote_revision, "quote_minor": self.quote_minor, "currency": "INR"})
        if request.method == "POST" and path == "/customer/accept-quote":
            if actor != "Fixture customer" or json.loads(request.content) != {"quote_revision": self.quote_revision}:
                return httpx.Response(409)
            self.accepted_quote = self.quote_revision
            return httpx.Response(200, json={"status": "quote_accepted"})
        if request.method == "POST" and path == "/customer/deposit":
            if actor != "Fixture customer" or not self.booked:
                return httpx.Response(403)
            self.deposit_paid = True
            return httpx.Response(200, json={"status": "paid", "acceptance": False})
        if request.method == "POST" and path == "/technician/complete":
            if actor != "Fixture technician" or not self.booked:
                return httpx.Response(403)
            self.work_done = True
            return httpx.Response(200, json={"status": "awaiting_customer_acceptance"})
        if request.method == "POST" and path == "/customer/accept":
            if actor != "Fixture customer" or not self.work_done:
                return httpx.Response(403)
            self.accepted = True
            return httpx.Response(200, json={"status": "accepted"})
        if request.method == "POST" and path == "/customer/dispute-invoice":
            body = json.loads(request.content)
            invoice = self.records.get(body.get("reference"), {})
            if actor != "Fixture customer" or invoice.get("stage") != "invoice_draft":
                return httpx.Response(403)
            already_open = self.invoice_dispute is not None
            self.invoice_dispute = {"id": "fixture-dispute-fieldstone-1", "invoice_id": invoice["id"], "status": "open"}
            return httpx.Response(200, json=self.invoice_dispute | {"duplicate": already_open})
        if request.method != "POST" or path != "/records" or actor != "Fixture service coordinator":
            return httpx.Response(403)
        payload = json.loads(request.content)
        if (payload["job"], payload["quote_revision"], payload["quote_minor"], payload["currency"], payload["technician"]) != (
            JOB, self.quote_revision, self.quote_minor, "INR", "fixture-dispatcher-a",
        ):
            return httpx.Response(409)
        if payload["stage"] == "booked":
            if self.booked or self.accepted_quote != payload["quote_revision"] or payload["service_evidence"] != "quote_accepted":
                return httpx.Response(422)
            self.booked = True
        elif (not self.accepted or payload["service_evidence"] != "work_accepted"
              or any(record["stage"] == "invoice_draft" for record in self.records.values())):
            return httpx.Response(422)
        key = request.headers["Idempotency-Key"]
        record = self.records[key] = payload | {"id": f"fixture-service-{len(self.records) + 1}", "posted": False}
        return httpx.Response(200, json=record)


class ServiceConnector:
    def client(self, ctx: ConnectorContext, role: str) -> GuardedClient:
        assert ctx.transport is not None and ctx.environment == "simulator"
        return GuardedClient((HOST,), transport=ctx.transport, headers={"Authorization": ctx.credentials()[role]})

    def prepare(self, ctx: ConnectorContext, payload: ServiceRecord) -> dict:
        return payload.model_dump()

    def execute(self, ctx: ConnectorContext, payload: ServiceRecord, idempotency_key: str) -> ProviderResult:
        client = self.client(ctx, "writer")
        try:
            response = client.post(f"{ORIGIN}/records", json=payload.model_dump(), headers={"Idempotency-Key": idempotency_key})
            if response.status_code >= 400:
                raise classify_http(response.status_code)
            return ProviderResult(response.json()["id"], {"key": idempotency_key})
        finally:
            client.close()

    def _read(self, ctx, key):
        client = self.client(ctx, "reader")
        try:
            response = client.get(f"{ORIGIN}/records/{key}")
            return None if response.status_code == 404 else response.raise_for_status().json()
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: ServiceRecord, idempotency_key: str) -> ProviderResult | None:
        row = self._read(ctx, idempotency_key)
        return ProviderResult(row["id"], {"key": idempotency_key}) if row else None

    def verify(self, ctx: ConnectorContext, payload: ServiceRecord, result: ProviderResult) -> Readback:
        row = self._read(ctx, result.receipt["key"])
        expected = payload.model_dump() | {"id": result.provider_object_id, "posted": False}
        return Readback(found=row is not None, matches=row == expected, record=row or {})


def test_fieldstone_books_from_dispatch_and_waits_for_service_acceptance(world, monkeypatch):
    service = Fieldstone()
    transport = httpx.MockTransport(service.handle)
    day = datetime(2026, 12, 7, 8, tzinfo=UTC)
    skill = "home_service_dispatch"
    task_id = _shadow(skill, world)
    run_id = _submit(world, task_id, skill, JOB, _dispatch_facts(day, JOB, "ventilation"))
    worker.drain()
    calculation = _draft(world, run_id)["calculations"]
    assert calculation["constraint_verified"] and not calculation["provider_verified"]
    booking = calculation["assignments"][0]
    assert booking["job_id"] == JOB

    spec = ActionSpec(name=SERVICE, permission="write", risk_tier="R3", capability="records", input_model=ServiceRecord,
                      description="Record a fictional service booking or invoice draft",
                      required_scopes={PROVIDER: ("write_drafts",)})
    monkeypatch.setitem(actions._ACTIONS, SERVICE, spec)
    monkeypatch.setitem(actions._CONNECTORS, (PROVIDER, SERVICE), ServiceConnector())
    automation = world.order_automation()
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider=PROVIDER, environment="simulator",
            external_account_id=connection_id, account_display="Fictional Fieldstone Dispatch", granted_scopes=["write_drafts"],
            credential_ref=vault.store(db, world.tenant_id, PROVIDER,
                {"writer": "Fixture service coordinator", "reader": "Fixture independent reader"}),
            account_confirmed_at=utcnow(), created_by=world.user_id,
        ))
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        signed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "allowed_actions": [SERVICE], "connection_ids": [connection_id],
        })
        policy.sign(db, world.owner, signed.id)

    request = gateway.ActionRequest(
        tenant_id=world.tenant_id, automation_id=automation["id"], connection_id=connection_id,
        mode="supervised", action=SERVICE, skill_actions=(SERVICE,), idempotency_key="fieldstone-initial-booking",
        input={"job": JOB, "stage": "booked", "quote_revision": 1, "quote_minor": 320000, "currency": "INR",
               "service_evidence": "quote_accepted",
               "technician": booking["technician_id"]},
        source_evidence=(f"fixture:dispatch:{run_id}",), transport=transport,
    )

    def approve(candidate):
        action = gateway.execute(candidate)
        assert action.status == "waiting_approval", action.reasons
        with tenant_tx(world.tenant_id, world.user_id) as db:
            approvals.decide(db, world.owner, action.approval_id, "approve")

    with httpx.Client(base_url=ORIGIN, transport=transport) as portal:
        customer = {"Authorization": "Fixture customer"}
        technician = {"Authorization": "Fixture technician"}
        initial_quote = portal.get("/quotes/current", headers=customer).raise_for_status().json()
        assert initial_quote["quote_minor"] == request.input["quote_minor"]
        portal.post("/customer/accept-quote", headers=customer, json={"quote_revision": 1}).raise_for_status()
        approve(request)
        service.quote_revision += 1
        service.quote_minor += 19000
        assert not gateway.execute(request).verified and not service.records

        current_quote = portal.get("/quotes/current", headers=customer).raise_for_status().json()
        assert portal.post("/customer/accept-quote", headers=customer, json={"quote_revision": 1}).status_code == 409
        portal.post("/customer/accept-quote", headers=customer, json={"quote_revision": 2}).raise_for_status()
        booking_request = replace(request, idempotency_key="fieldstone-revised-booking", input=request.input | current_quote)
        approve(booking_request)
        assert gateway.execute(booking_request).verified
        assert gateway.execute(booking_request).duplicate
        assert portal.post("/customer/deposit", headers=customer).raise_for_status().json() == {"status": "paid", "acceptance": False}
        assert portal.post("/customer/accept", headers=customer).status_code == 403
        premature = replace(booking_request, idempotency_key="fieldstone-premature-invoice",
                            input=booking_request.input | {"stage": "invoice_draft", "service_evidence": "deposit_paid"})
        approve(premature)
        assert not gateway.execute(premature).verified
        assert len(service.records) == 1
        assert portal.post("/technician/complete", headers=customer).status_code == 403
        portal.post("/technician/complete", headers=technician).raise_for_status()
        portal.post("/customer/accept", headers=customer).raise_for_status()
        invoice = replace(premature, idempotency_key="fieldstone-accepted-work",
                          input=premature.input | {"service_evidence": "work_accepted"})
        approve(invoice)
        receipt = gateway.execute(invoice)
        assert receipt.verified
        assert gateway.execute(invoice).duplicate
        document = portal.get(f"/records/{invoice.idempotency_key}",
                              headers={"Authorization": "Fixture independent reader"}).raise_for_status().json()
        assert document["id"] == receipt.provider_object_id and not document["posted"]
        assert len(service.records) == 2

        dispute = portal.post("/customer/dispute-invoice", headers=customer, json={"reference": invoice.idempotency_key})
        case = dispute.raise_for_status().json()
        assert case["status"] == "open" and case["invoice_id"] == receipt.provider_object_id
        repeated = portal.post("/customer/dispute-invoice", headers=customer, json={"reference": invoice.idempotency_key})
        assert repeated.raise_for_status().json() == case | {"duplicate": True}

    finance = add_member(world.tenant_id, make_user(name="Fictional Finance Reviewer")[0], "approver")
    dispatcher = add_member(world.tenant_id, make_user(name="Fictional Dispatcher")[0], "operator")
    with tenant_tx(world.tenant_id) as db:
        events.notify(db, world.tenant_id, kind="service_invoice_dispute", severity="action",
                      title="Review the disputed Fieldstone draft invoice", recipient_role=Role.APPROVER,
                      resource_type="fixture_dispute", resource_id=case["id"])
    opened = tasks.list_notifications(finance)
    alert = next(row for row in opened if row["kind"] == "service_invoice_dispute")
    assert all(row["id"] != alert["id"] for row in tasks.list_notifications(dispatcher))
    tasks.acknowledge_notification(finance, alert["id"])
    assert service.invoice_dispute["status"] == "open"
