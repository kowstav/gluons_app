"""Fixture carrier evidence through the real gateway and Shopify fulfillment."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict

from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderError, ProviderResult, Readback
from gluons.commerce import service, shopify
from gluons.config import get_settings
from gluons.connectors import shopify as storefront
from gluons.core import new_id, utcnow
from gluons.db.models import ActionReceipt, Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from test_commerce_integrations import connected, fulfillment_world
from test_commerce_integrations import fresh_shop as fresh_shop
from test_commerce_integrations import owner as owner

DISPATCH = "shipping.shipment.dispatch"
TRACKING_HOST = "api.goshippo.com"
TRACKING_SCOPE = "read_fixture_shipment"
TRACKING_TOKEN = "fixture-carrier-reader"


class Shipment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str
    carrier: str
    tracking_number: str


@dataclass
class Carrier:
    shipment: Shipment
    label_issued: bool = False
    status: str = "UNKNOWN"
    last_sequence: int = 0

    def issue_label(self):
        self.label_issued = True
        self.status = "PRE_TRANSIT"

    def scan(self, sequence: int, status: str):
        assert self.label_issued
        if sequence > self.last_sequence:
            self.last_sequence, self.status = sequence, status

    def response(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.headers.get("Authorization") != f"ShippoToken {TRACKING_TOKEN}":
            return httpx.Response(403)
        if not self.label_issued or request.url.path != f"/tracks/{self.shipment.carrier}/{self.shipment.tracking_number}":
            return httpx.Response(404)
        return httpx.Response(200, json={
            **self.shipment.model_dump(),
            "tracking_status": {"status": self.status},
            "object_id": "fixture-track-1",
        })


class DispatchObservation:
    """Test-tier action. A signed read policy and two carrier reads produce the receipt."""

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        assert ctx.environment == "simulator" and ctx.transport is not None
        return GuardedClient((TRACKING_HOST,), transport=ctx.transport)

    def prepare(self, ctx: ConnectorContext, payload: Shipment) -> dict:
        return {"would_observe_dispatch": payload.model_dump()}

    def _read(self, ctx: ConnectorContext, payload: Shipment) -> dict:
        client = self.client(ctx)
        try:
            response = client.get(f"https://{TRACKING_HOST}/tracks/{payload.carrier}/{payload.tracking_number}",
                                  headers={"Authorization": f"ShippoToken {ctx.credentials()['api_token']}"})
            return response.raise_for_status().json()
        finally:
            client.close()

    def execute(self, ctx: ConnectorContext, payload: Shipment, idempotency_key: str) -> ProviderResult:
        record = self._read(ctx, payload)
        if record["tracking_status"]["status"] not in {"TRANSIT", "DELIVERED"}:
            raise ProviderError("retryable", "The fixture carrier has not accepted the parcel yet.")
        return ProviderResult(record["object_id"])

    def lookup(self, ctx: ConnectorContext, payload: Shipment, idempotency_key: str) -> ProviderResult | None:
        return self.execute(ctx, payload, idempotency_key)

    def verify(self, ctx: ConnectorContext, payload: Shipment, result: ProviderResult) -> Readback:
        record = self._read(ctx, payload)
        status = record["tracking_status"]["status"]
        matches = (record["object_id"] == result.provider_object_id and status in {"TRANSIT", "DELIVERED"}
                   and all(record.get(key) == value for key, value in payload.model_dump().items()))
        return Readback(found=True, matches=matches,
                        record={**payload.model_dump(), "physical_handoff_verified": matches, "carrier_status": status})


def dispatch_request(world, owner, monkeypatch, merchant_id, shipment, transport):
    spec = ActionSpec(name=DISPATCH, permission="read", risk_tier="R0", capability="shipping",
                      input_model=Shipment, is_write=False, description="Read fictional carrier dispatch",
                      required_scopes={"fictional_carrier": (TRACKING_SCOPE,)})
    monkeypatch.setitem(actions._ACTIONS, spec.name, spec)
    monkeypatch.setitem(actions._CONNECTORS, ("fictional_carrier", spec.name), DispatchObservation())

    automation = world.order_automation()
    tracking_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=tracking_id, tenant_id=world.tenant_id, provider="fictional_carrier", account_display="Fictional carrier",
            external_account_id=tracking_id,
            status="connected", account_confirmed_at=utcnow(), environment="simulator", granted_scopes=[TRACKING_SCOPE],
            credential_ref=vault.store(db, world.tenant_id, "fictional_carrier", {"api_token": TRACKING_TOKEN}),
            created_by=world.user_id,
        ))
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        db.flush()
        policy_row = policy.propose(db, owner, row.id, {"mode": "supervised", "allowed_actions": [DISPATCH, "shopify.fulfillment.create"],
                                                       "connection_ids": [tracking_id, merchant_id]})
        policy.sign(db, owner, policy_row.id)

    return gateway.ActionRequest(tenant_id=world.tenant_id, automation_id=automation["id"], connection_id=tracking_id,
                                 mode="supervised", action=DISPATCH, input=shipment.model_dump(),
                                 idempotency_key="fictional-dispatch-read", skill_actions=(DISPATCH,), transport=transport)


def test_fictional_label_dispatch_and_fulfillment_are_separately_verified(world, owner, monkeypatch):
    merchant_id = connected(world, owner, monkeypatch)
    _, fulfillment, ctx, writes = fulfillment_world(world, owner, monkeypatch, fault="missing_receipt")
    shipment = Shipment(order_id=fulfillment.order_id, carrier=fulfillment.carrier, tracking_number=fulfillment.tracking_number)
    carrier = Carrier(shipment)

    def provider(request):
        if request.url.host == TRACKING_HOST:
            return carrier.response(request)
        return ctx.transport.handle_request(request)

    transport = httpx.MockTransport(provider)

    def guarded_client(hosts, **kwargs):
        return GuardedClient(hosts, **{**kwargs, "transport": transport})

    monkeypatch.setattr(shopify, "GuardedClient", guarded_client)
    monkeypatch.setattr(storefront, "GuardedClient", guarded_client)
    monkeypatch.setattr(get_settings(), "shippo_api_token", TRACKING_TOKEN)
    with tenant_tx(world.tenant_id, world.user_id) as db:
        merchant = db.get(Connection, merchant_id)
        merchant.account_confirmed_at = utcnow()
        merchant.environment = "simulator"
        merchant.granted_scopes = ["read_orders", "read_merchant_managed_fulfillment_orders", "write_merchant_managed_fulfillment_orders"]

    request = dispatch_request(world, owner, monkeypatch, merchant_id, shipment, transport)
    carrier.issue_label()
    before_pickup = gateway.execute(request)
    assert before_pickup.status == "retry" and not before_pickup.verified and writes == []
    carrier.scan(1, "TRANSIT")
    dispatched = gateway.execute(request)
    assert dispatched.verified and dispatched.receipt_id
    with tenant_tx(world.tenant_id) as db:
        readback = db.get(ActionReceipt, dispatched.receipt_id)
        assert readback.environment == "simulator" and readback.readback["carrier_status"] == "TRANSIT"

    payload = fulfillment.model_copy(update={"shipment_receipt_id": dispatched.receipt_id})
    arguments = {"action": "shopify.fulfillment.create", "automation_id": request.automation_id, "connection_id": merchant_id,
                 "payload": payload.model_dump(), "idempotency_key": "fictional-store-fulfillment"}
    pending = service.execute_commerce_action(owner, **arguments)
    assert pending.status == "waiting_approval" and writes == []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, owner, pending.approval_id, "approve")
    result = service.execute_commerce_action(owner, **arguments)
    assert result.verified and len(writes) == 1
    assert service.execute_commerce_action(owner, **arguments).duplicate and len(writes) == 1
    with tenant_tx(world.tenant_id) as db:
        stored = db.get(ActionReceipt, result.receipt_id)
        assert stored.environment == "simulator" and stored.readback["delivered"] is False
    carrier.scan(3, "DELIVERED")
    carrier.scan(2, "TRANSIT")
    assert carrier.status == "DELIVERED" and carrier.last_sequence == 3
