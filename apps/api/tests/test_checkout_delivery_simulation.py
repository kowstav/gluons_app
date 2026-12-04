"""A captured fictional checkout and its authoritative shipment and storefront records."""
from __future__ import annotations

import json

import httpx

from commerce_payment_simulator import STORE_TOKEN
from gluons import approvals, gateway
from gluons.commerce import service, shopify
from gluons.config import get_settings
from gluons.connectors import shopify as storefront
from gluons.db.models import ActionReceipt, LaunchPlan
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from test_commerce_payment_simulation import merchant_store as merchant_store
from test_commerce_payment_simulation import mutate, order_event
from test_shipping_simulation import TRACKING_HOST, TRACKING_TOKEN, Carrier, Shipment, dispatch_request

FULFILLMENT_SCOPES = {"read_merchant_managed_fulfillment_orders", "write_merchant_managed_fulfillment_orders"}
FULFILLMENT_ORDER = "gid://shopify/FulfillmentOrder/4301"
FULFILLMENT_LINE = "gid://shopify/FulfillmentOrderLineItem/4301"
ORDER_LINE = "gid://shopify/LineItem/4301"
FULFILLMENT_ID = "gid://shopify/Fulfillment/4301"


class FulfillmentRecords:
    def __init__(self, payment, carrier):
        self.payment = payment
        self.carrier = carrier
        self.fulfillment = None
        self.attempts = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == TRACKING_HOST:
            return self.carrier.response(request)
        if not request.url.path.endswith("/graphql.json"):
            return self.payment.handle_request(request)
        body = json.loads(request.content)
        operation = body["query"].split()[1].split("(")[0]
        if operation not in {"GluonsFulfillmentGate", "GluonsRecordFulfillment", "GluonsFindFulfillment", "GluonsVerifyFulfillment"}:
            return self.payment.handle_request(request)
        if request.headers.get("X-Shopify-Access-Token") != STORE_TOKEN or not FULFILLMENT_SCOPES <= self.payment.scopes:
            return httpx.Response(403)
        order_id = self.payment.scenario["order"]["id"]
        variables = body["variables"]
        if operation == "GluonsFulfillmentGate":
            assert variables["id"] == FULFILLMENT_ORDER
            remaining = 0 if self.fulfillment else 2
            paid = self.payment.checkout == "captured" and not self.payment.refunds
            data = {"fulfillmentOrder": {"id": FULFILLMENT_ORDER, "status": "OPEN" if remaining else "CLOSED",
                "order": {"id": order_id, "displayFinancialStatus": "PAID" if paid else "PENDING",
                          "cancelledAt": None, "risk": {"recommendation": "ACCEPT"}},
                "lineItems": {"nodes": [{"id": FULFILLMENT_LINE, "remainingQuantity": remaining, "lineItem": {"id": ORDER_LINE}}],
                              "pageInfo": {"hasNextPage": False}}}}
        elif operation == "GluonsRecordFulfillment":
            self.attempts += 1
            if self.fulfillment or self.payment.checkout != "captured" or self.payment.refunds or self.carrier.status != "TRANSIT":
                return httpx.Response(409)
            order_lines = {"fulfillmentOrderId": FULFILLMENT_ORDER,
                           "fulfillmentOrderLineItems": [{"id": FULFILLMENT_LINE, "quantity": 2}]}
            approved = {"notifyCustomer": False, "trackingInfo": {"number": self.carrier.shipment.tracking_number, "company": "usps"},
                        "lineItemsByFulfillmentOrder": [order_lines]}
            assert variables["fulfillment"] == approved
            self.fulfillment = {"id": FULFILLMENT_ID, "status": "SUCCESS", "order": {"id": order_id},
                                "trackingInfo": [{"number": self.carrier.shipment.tracking_number}],
                                "fulfillmentLineItems": {"nodes": [{"quantity": 2, "lineItem": {"id": ORDER_LINE}}],
                                                         "pageInfo": {"hasNextPage": False}}}
            return httpx.Response(504, json={"error": "fictional connection lost after recording fulfillment"})
        elif operation == "GluonsFindFulfillment":
            assert variables["id"] == order_id
            data = {"order": {"id": order_id, "fulfillments": [self.fulfillment] if self.fulfillment else []}}
        else:
            assert variables["id"] == FULFILLMENT_ID
            data = {"fulfillment": self.fulfillment}
        return httpx.Response(200, json={"data": data})


def test_fictional_checkout_reaches_carrier_and_recovers_store_fulfillment(merchant_store, world, monkeypatch):
    payment, browser, headers, plan_id, merchant_id = merchant_store
    order_id = payment.scenario["order"]["id"]
    amount = {"amount_minor": payment.order_total, "currency": payment.scenario["currency"]}
    shipment = Shipment(order_id=order_id, carrier="usps", tracking_number="FIXTURE-NORTHLINE-4301")
    carrier = Carrier(shipment)
    fulfillment = FulfillmentRecords(payment, carrier)
    transport = httpx.MockTransport(fulfillment.handle)
    read_path = f"/v1/commerce/plans/{plan_id}/readiness"

    def guarded_client(allowed_hosts, **kwargs):
        return GuardedClient(allowed_hosts, **{**kwargs, "transport": transport})

    monkeypatch.setattr(shopify, "GuardedClient", guarded_client)
    monkeypatch.setattr(storefront, "GuardedClient", guarded_client)
    monkeypatch.setattr(get_settings(), "shippo_api_token", TRACKING_TOKEN)
    payment.scopes.update(FULFILLMENT_SCOPES)
    service.verify_connection(world.owner, merchant_id)
    with httpx.Client(base_url=payment.origin, transport=transport) as buyer:
        mutate(buyer, "apply", "merchant", "physical-apply", business_record="fixture_registration",
               representative_record="fixture_person", destination="fixture_payout_account").raise_for_status()
        mutate(buyer, "review", "reviewer", "physical-review", decision="approve").raise_for_status()
        mutate(buyer, "checkout", "buyer", "physical-checkout", **amount, method="fixture_challenge").raise_for_status()
        mutate(buyer, "challenge", "buyer", "physical-challenge", decision="confirm").raise_for_status()
        pre_capture = browser.post(read_path, headers=headers, params={"order_id": order_id}).raise_for_status().json()
        assert not pre_capture["test_order_payment_observed"]
        mutate(buyer, "capture", "processor", "physical-capture", **amount).raise_for_status()

    event = {"admin_graphql_api_id": order_id, "financial_status": "paid", "updated_at": "2026-12-04T10:00:00Z"}
    assert order_event(browser, payment, "physical-paid-callback", **event).raise_for_status().json()["evidence"]["payment_confirmed"]
    assert order_event(browser, payment, "physical-paid-callback", **event).raise_for_status().json()["status"] == "duplicate"
    observed = browser.post(read_path, headers=headers, params={"order_id": order_id}).raise_for_status().json()
    assert observed["test_order_payment_observed"] and not observed["store_live"]

    dispatch = dispatch_request(world, world.owner, monkeypatch, merchant_id, shipment, transport)
    carrier.issue_label()
    assert not gateway.execute(dispatch).verified
    assert fulfillment.attempts == 0
    carrier.scan(1, "TRANSIT")
    receipt = gateway.execute(dispatch)
    assert receipt.verified
    payload = {"order_id": order_id, "fulfillment_order_id": FULFILLMENT_ORDER,
               "line_items": [{"id": FULFILLMENT_LINE, "quantity": 2}],
               "carrier": shipment.carrier, "tracking_number": shipment.tracking_number, "shipment_receipt_id": receipt.receipt_id}
    arguments = {"action": "shopify.fulfillment.create", "automation_id": dispatch.automation_id, "connection_id": merchant_id,
                 "payload": payload, "idempotency_key": "physical-store-fulfillment", "plan_id": plan_id}
    queued = service.execute_commerce_action(world.owner, **arguments)
    assert queued.status == "waiting_approval" and fulfillment.attempts == 0
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, queued.approval_id, "approve")
    assert service.execute_commerce_action(world.owner, **arguments).status == "retry"
    verified = service.execute_commerce_action(world.owner, **arguments)
    assert verified.verified and verified.provider_object_id == FULFILLMENT_ID and fulfillment.attempts == 1
    assert service.execute_commerce_action(world.owner, **arguments).duplicate
    with tenant_tx(world.tenant_id) as db:
        row = db.get(ActionReceipt, verified.receipt_id)
        assert row.environment == "simulator" and row.readback["order_id"] == order_id and not row.readback["delivered"]
        assert db.get(LaunchPlan, plan_id).state["fulfillment_receipts"] == [verified.receipt_id]
    carrier.scan(5, "DELIVERED")
    carrier.scan(4, "TRANSIT")
    with httpx.Client(base_url=f"https://{TRACKING_HOST}", transport=transport) as tracker:
        observed_delivery = tracker.get(f"/tracks/usps/{shipment.tracking_number}",
                                        headers={"Authorization": f"ShippoToken {TRACKING_TOKEN}"}).raise_for_status().json()
    assert observed_delivery["order_id"] == order_id and observed_delivery["tracking_status"]["status"] == "DELIVERED"
