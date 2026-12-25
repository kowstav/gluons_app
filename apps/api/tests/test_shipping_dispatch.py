"""From a label to a Shopify fulfilment and a delivery, through the product's own dispatch producer.

Simulator evidence only. The Shippo simulator plays the carrier and the Shopify answers come from the
existing provider double, so this proves Gluons' rules and records, not that a parcel moved.
"""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from gluons import approvals, gateway, provider_webhooks
from gluons.actions import ProviderError
from gluons.api.app import create_app
from gluons.commerce import service, shipping, shopify
from gluons.connectors import shipping as evidence
from gluons.connectors import shippo
from gluons.connectors import shopify as storefront
from gluons.core import GluonsError, utcnow
from gluons.db.models import ActionReceipt, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from gluons.providers import simulator
from helpers import World, drain
from provider_flow import approve_and_run, automation, connect, objects, posted, request
from test_api_foundation import signed_in_org
from test_commerce_integrations import connected, fulfillment_world
from test_commerce_integrations import fresh_shop as fresh_shop
from test_commerce_integrations import owner as owner
from test_shippo_connector import SHIPMENT_INPUT

ORDER = "gid://shopify/Order/42"
ACTIONS = [shippo.SHIPMENT, shippo.LABEL, shippo.LABEL_REFUND, evidence.DISPATCH, evidence.DELIVERY, "shopify.fulfillment.create"]


class Shop:
    """A business with a Shippo simulator account and one signed policy."""

    def __init__(self, world, *extra_connections: str, actions: list[str] | None = None):
        self.world = world
        self.connection_id = connect(world, "shippo")
        self.automation_id = automation(world, actions or ACTIONS, [self.connection_id, *extra_connections], limit_minor=5_000)

    def run(self, action: str, data: dict, key: str) -> gateway.ActionResult:
        return approve_and_run(self.world, request(self.world, self.automation_id, self.connection_id, action, data, key))

    def label(self, key: str = "label", order_id: str | None = ORDER) -> ActionReceipt:
        rate = self.run(shippo.SHIPMENT, {**SHIPMENT_INPUT, "reference": f"order-42-{key}"}, f"rates-{key}").receipt["rates"][0]
        data = {"rate_id": rate["rate_id"], "max_amount_minor": 700, "reference": "order-42"}
        result = self.run(shippo.LABEL, {**data, **({"order_id": order_id} if order_id else {})}, key)
        assert result.verified, result.warnings
        return self.receipt(result.receipt_id)

    def receipt(self, receipt_id: str) -> ActionReceipt:
        with tenant_tx(self.world.tenant_id) as db:
            row = db.get(ActionReceipt, receipt_id)
            db.expunge(row)
        return row

    def scan(self, label: ActionReceipt, status: str, **details) -> None:
        shippo.simulate_scan(self.world.tenant_id, label.readback["tracking_number"], status, **details)

    def dispatch(self, label: ActionReceipt) -> gateway.ActionResult:
        return shipping.record(self.world.owner, label_receipt_id=label.id, fact="dispatch")

    def deliver(self, label: ActionReceipt) -> gateway.ActionResult:
        return shipping.record(self.world.owner, label_receipt_id=label.id, fact="delivery")


def _failure(shop: Shop, label: ActionReceipt) -> str:
    result = shop.dispatch(label)
    assert result.status == "failed" and not result.verified, result
    return result.warnings[0]


def test_a_label_alone_is_never_a_dispatch(world):
    shop = Shop(world)
    label = shop.label()
    assert label.readback["carrier"] == "simulated_carrier"
    before = shop.dispatch(label)
    assert before.status == "retry" and not before.verified
    parcel = shipping.order_parcels(world.owner, ORDER)["parcels"][0]
    assert parcel["label_verified"] and parcel["dispatch_receipt_id"] is None and parcel["dispatched_at"] is None


def test_handover_movement_and_delivery_are_separate_facts(world):
    shop = Shop(world)
    label, start = shop.label(), utcnow()
    shop.scan(label, "TRANSIT", substatus="package_accepted", at=start, event_id="scan-accepted")
    dispatched = shop.dispatch(label)
    assert dispatched.verified, dispatched.warnings
    record = shop.receipt(dispatched.receipt_id)
    assert record.environment == "simulator" and record.readback["physical_handoff_verified"] and not record.readback["delivered"]
    assert record.readback["facts"]["handover"]["event_id"] == "scan-accepted" and record.readback["facts"]["delivery"] is None
    assert shop.deliver(label).status == "retry"

    # Carriers resend and reorder scans: the delivery arrives first, then an older scan, then a repeat.
    shop.scan(label, "DELIVERED", at=start + timedelta(hours=30), event_id="scan-delivered")
    shop.scan(label, "TRANSIT", substatus="out_for_delivery", at=start + timedelta(hours=20), event_id="scan-out")
    shop.scan(label, "TRANSIT", at=start + timedelta(hours=40), event_id="scan-out")
    delivered = shop.deliver(label)
    assert delivered.verified and delivered.receipt_id != dispatched.receipt_id
    facts = shop.receipt(delivered.receipt_id).readback["facts"]
    assert facts["handover"]["event_id"] == "scan-accepted" and facts["delivery"]["event_id"] == "scan-delivered"
    assert facts["scans"] == 4
    assert shop.dispatch(label).duplicate and shop.deliver(label).duplicate
    parcel = shipping.order_parcels(world.owner, ORDER)["parcels"][0]
    assert parcel["dispatched_at"] == facts["handover"]["at"] and parcel["delivered_at"] == facts["delivery"]["at"]


def test_a_returned_parcel_is_not_recorded_as_dispatched(world):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT", at=utcnow())
    shop.scan(label, "RETURNED", substatus="return_to_sender", at=utcnow() + timedelta(hours=2))
    assert "returned" in _failure(shop, label)


def test_scans_older_than_the_label_belong_to_another_parcel(world):
    """Carriers reuse tracking numbers. Last year's delivery must not prove today's."""
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "DELIVERED", at=utcnow() - timedelta(days=200))
    track = objects("shippo", world.tenant_id, "tracks")[0]
    track["tracking_status"] = track["tracking_history"][0]
    assert track["tracking_status"]["status"] == "DELIVERED"
    assert shop.dispatch(label).status == "retry"


@pytest.mark.parametrize("change", [
    {"tracking_number": "OTHER-1"}, {"rate": "missing_rate"}, {"object_id": "txn_simother00"}])
def test_a_label_that_changed_at_shippo_is_refused(world, change):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT")
    objects("shippo", world.tenant_id, "transactions")[0].update(change)
    _failure(shop, label)


def test_tracking_tied_to_another_label_or_parcel_is_refused(world):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT")
    track = objects("shippo", world.tenant_id, "tracks")[0]
    track["transaction"] = "txn_simother00"
    assert "different label" in _failure(shop, label)
    track.update(transaction=label.provider_object_id, tracking_number="ANOTHER-9")
    assert "different parcel" in _failure(shop, label)


def test_a_label_bought_without_its_order_cannot_vouch_for_one(world):
    shop = Shop(world)
    label = shop.label(order_id=None)
    assert "order_id" not in label.expected
    shop.scan(label, "TRANSIT")
    with pytest.raises(GluonsError, match="without naming its order"):
        shop.dispatch(label)
    claimed = {"order_id": ORDER, "label_receipt_id": label.id, "carrier": "simulated_carrier",
               "tracking_number": label.readback["tracking_number"]}
    forged = gateway.execute(request(world, shop.automation_id, shop.connection_id, evidence.DISPATCH, claimed, "forged"))
    assert forged.status == "failed" and not forged.verified


def test_another_business_or_account_cannot_use_the_label(world):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT")
    other = Shop(World.create("Other Shop"))
    with pytest.raises(GluonsError) as hidden:
        other.dispatch(label)
    assert hidden.value.status == 404
    claimed = {"order_id": ORDER, "label_receipt_id": label.id, "carrier": "simulated_carrier",
               "tracking_number": label.readback["tracking_number"]}
    stolen = gateway.execute(request(other.world, other.automation_id, other.connection_id, evidence.DISPATCH, claimed, "stolen"))
    assert stolen.status == "failed" and not stolen.verified
    assert shipping.order_parcels(other.world.owner, ORDER)["parcels"] == []


def test_dispatch_needs_the_owners_signed_policy(world):
    shop = Shop(world, actions=[shippo.SHIPMENT, shippo.LABEL])
    label = shop.label()
    shop.scan(label, "TRANSIT")
    refused = shop.dispatch(label)
    assert refused.status == "denied" and refused.reasons == ("ACTION_NOT_GRANTED",)


def test_shippos_mock_carrier_never_counts_as_a_handover(world, monkeypatch):
    monkeypatch.setattr(shippo, "SIM_CARRIER", "Shippo")
    shop = Shop(world)
    label = shop.label()
    assert label.readback["carrier"] == "shippo"
    shop.scan(label, "TRANSIT")
    assert "test carrier" in _failure(shop, label)


def test_a_cancelled_order_gives_its_unused_label_back_once(world):
    shop = Shop(world)
    label = shop.label()
    pending = shipping.refund_label(world.owner, label_receipt_id=label.id, reason="order_cancelled")
    assert pending.status == "waiting_approval" and posted("shippo", world.tenant_id, "/refunds") == []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, pending.approval_id, "approve")
    simulator.inject_fault("shippo", world.tenant_id, "POST", r"/refunds/", 0)
    assert shipping.refund_label(world.owner, label_receipt_id=label.id, reason="order_cancelled").status == "retry"
    done = shipping.refund_label(world.owner, label_receipt_id=label.id, reason="order_cancelled")
    assert done.verified and done.receipt["recovered_by_lookup"] and len(posted("shippo", world.tenant_id, "/refunds")) == 1
    readback = shop.receipt(done.receipt_id).readback
    assert readback["label_withdrawn"] and readback["credit_confirmed"] is False
    # The withdrawn label can no longer prove a dispatch, whatever is scanned later.
    shop.scan(label, "TRANSIT")
    assert "refunded" in _failure(shop, label)
    assert shipping.order_parcels(world.owner, ORDER)["parcels"][0]["label_refund_receipt_id"] == done.receipt_id


def test_a_scanned_label_cannot_be_refunded(world):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT")
    refused = shop.run(shippo.LABEL_REFUND, {"transaction_id": label.provider_object_id, "reason": "order_cancelled",
                                             "tracking_number": label.readback["tracking_number"]}, "late-refund")
    assert refused.status == "failed" and "already scanned" in refused.warnings[0]
    assert posted("shippo", world.tenant_id, "/refunds") == []
    assert shop.dispatch(label).verified
    with pytest.raises(GluonsError, match="already has this parcel"):
        shipping.refund_label(world.owner, label_receipt_id=label.id, reason="order_cancelled")


def test_a_corrected_address_ships_under_the_new_label_only(world):
    shop = Shop(world)
    wrong, right = shop.label("wrong-address"), shop.label("right-address")
    refund = {"transaction_id": wrong.provider_object_id, "tracking_number": wrong.readback["tracking_number"], "reason": "address_corrected"}
    assert shop.run(shippo.LABEL_REFUND, refund, "withdraw").verified
    shop.scan(right, "TRANSIT")
    assert shop.dispatch(right).verified
    parcels = {p["label_receipt_id"]: p for p in shipping.order_parcels(world.owner, ORDER)["parcels"]}
    assert parcels[right.id]["dispatch_receipt_id"] and not parcels[wrong.id]["dispatch_receipt_id"]


def test_two_parcels_of_one_order_are_proved_separately(world):
    shop = Shop(world)
    first, second = shop.label("parcel-1"), shop.label("parcel-2")
    shop.scan(first, "TRANSIT")
    assert shop.dispatch(first).verified and shop.dispatch(second).status == "retry"
    assert [bool(p["dispatch_receipt_id"]) for p in shipping.order_parcels(world.owner, ORDER)["parcels"]] == [True, False]


def _endpoint(world, shop: Shop) -> str:
    browser = world.owner.__class__(**{**world.owner.__dict__, "session_id": "ses_shipping"})
    return provider_webhooks.create_endpoint(browser, "shippo", connection_id=shop.connection_id)["id"]


def _update(world, endpoint_id: str, label: ActionReceipt, status: str) -> None:
    provider_webhooks.simulate(world.owner, endpoint_id, event_type="track_updated", obj={
        "carrier": "simulated_carrier", "tracking_number": label.readback["tracking_number"], "status": status})
    drain()


def _parcel(world) -> dict:
    return shipping.order_parcels(world.owner, ORDER)["parcels"][0]


def test_a_signed_carrier_update_makes_gluons_check_and_a_repeat_changes_nothing(world):
    shop = Shop(world)
    label, endpoint_id = shop.label(), _endpoint(world, shop)
    shop.scan(label, "TRANSIT")
    _update(world, endpoint_id, label, "TRANSIT")
    receipt_id = _parcel(world)["dispatch_receipt_id"]
    assert receipt_id and _parcel(world)["delivery_receipt_id"] is None
    shop.scan(label, "DELIVERED", at=utcnow() + timedelta(hours=1))
    _update(world, endpoint_id, label, "DELIVERED")
    _update(world, endpoint_id, label, "TRANSIT")
    parcel = _parcel(world)
    assert parcel["dispatch_receipt_id"] == receipt_id and parcel["delivery_receipt_id"]


def test_a_signed_update_is_not_evidence_when_the_carrier_disagrees(world):
    shop = Shop(world)
    label, endpoint_id = shop.label(), _endpoint(world, shop)
    _update(world, endpoint_id, label, "DELIVERED")
    assert _parcel(world)["dispatch_receipt_id"] is None and _parcel(world)["delivery_receipt_id"] is None
    # The carrier page catches up, and the waiting job finds it.
    shop.scan(label, "DELIVERED")
    shipping.on_tracking_event(world.tenant_id, shop.connection_id, {"tracking_number": label.readback["tracking_number"], "status": "DELIVERED"})
    assert _parcel(world)["dispatch_receipt_id"] and _parcel(world)["delivery_receipt_id"]


def _store(world, owner, monkeypatch, shop_ids: list[str]):
    merchant_id = connected(world, owner, monkeypatch)
    _, payload, ctx, writes = fulfillment_world(world, owner, monkeypatch, fault="missing_receipt")

    def guarded_client(hosts, **kwargs):
        return GuardedClient(hosts, **{**kwargs, "transport": httpx.MockTransport(ctx.transport.handle_request)})

    monkeypatch.setattr(shopify, "GuardedClient", guarded_client)
    monkeypatch.setattr(storefront, "GuardedClient", guarded_client)
    with tenant_tx(world.tenant_id, world.user_id) as db:
        merchant = db.get(Connection, merchant_id)
        merchant.account_confirmed_at, merchant.environment = utcnow(), "simulator"
        merchant.granted_scopes = ["read_orders", "read_merchant_managed_fulfillment_orders", "write_merchant_managed_fulfillment_orders"]
    shop_ids.append(merchant_id)
    return payload, writes


def _fulfil(world, owner, shop: Shop, merchant_id: str, payload, receipt_id: str, number: str, key: str) -> gateway.ActionResult:
    body = payload.model_copy(update={"shipment_receipt_id": receipt_id, "tracking_number": number, "carrier": "simulated_carrier"})
    arguments = {"action": "shopify.fulfillment.create", "automation_id": shop.automation_id, "connection_id": merchant_id,
                 "payload": body.model_dump(), "idempotency_key": key}
    pending = service.execute_commerce_action(owner, **arguments)
    assert pending.status == "waiting_approval", pending
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, owner, pending.approval_id, "approve")
    return service.execute_commerce_action(owner, **arguments)


def test_a_shopify_fulfilment_uses_the_products_own_dispatch_receipt(world, owner, monkeypatch):
    merchants: list[str] = []
    payload, writes = _store(world, owner, monkeypatch, merchants)
    shop = Shop(world, merchants[0])
    label = shop.label()
    # The Shopify double answers with this tracking number.
    for kind in ("transactions", "tracks"):
        for row in objects("shippo", world.tenant_id, kind):
            row["tracking_number"] = "TRACK123"
    state = simulator.state("shippo", world.tenant_id).objects
    state["tracks:TRACK123"] = state.pop(f"tracks:{label.readback['tracking_number']}")
    with tenant_tx(world.tenant_id) as db:
        row = db.get(ActionReceipt, label.id)
        row.readback = {**row.readback, "tracking_number": "TRACK123"}
    refused = _fulfil(world, owner, shop, merchants[0], payload, label.id, "TRACK123", "label-is-not-enough")
    assert refused.status == "failed" and writes == []
    shippo.simulate_scan(world.tenant_id, "TRACK123", "TRANSIT")
    dispatched = shop.dispatch(label)
    assert dispatched.verified, dispatched.warnings
    done = _fulfil(world, owner, shop, merchants[0], payload, dispatched.receipt_id, "TRACK123", "real-dispatch")
    assert done.verified and len(writes) == 1, done
    assert done.receipt["carrier_evidence"]["shipment_receipt_id"] == dispatched.receipt_id
    assert shop.receipt(done.receipt_id).readback["delivered"] is False


@pytest.mark.parametrize("change", ["returned", "refunded", "disconnected"])
def test_a_dispatch_receipt_is_checked_again_when_shopify_relies_on_it(world, owner, monkeypatch, change):
    merchants: list[str] = []
    payload, writes = _store(world, owner, monkeypatch, merchants)
    shop = Shop(world, merchants[0])
    label = shop.label()
    shop.scan(label, "TRANSIT")
    dispatched = shop.dispatch(label)
    assert dispatched.verified
    if change == "returned":
        shop.scan(label, "RETURNED", at=utcnow() + timedelta(hours=3))
    elif change == "refunded":
        objects("shippo", world.tenant_id, "transactions")[0]["status"] = "REFUNDED"
    else:
        with tenant_tx(world.tenant_id) as db:
            db.get(Connection, shop.connection_id).status = "needs_reauth"
    result = _fulfil(world, owner, shop, merchants[0], payload, dispatched.receipt_id, label.readback["tracking_number"], f"stale-{change}")
    assert result.status == "failed" and writes == []


def test_a_reused_or_unreadable_scan_history_is_ordered_safely():
    since = utcnow()
    same = since.isoformat()
    track = {"tracking_status": {"object_id": "end", "status": "DELIVERED", "status_date": same}, "tracking_history": [
        {"object_id": "end", "status": "DELIVERED", "status_date": same}, {"object_id": "move", "status": "TRANSIT", "status_date": same},
        {"object_id": "undated", "status": "TRANSIT"}, "garbage", {"status": "TRANSIT", "status_date": same}]}
    assert [row["event_id"] for row in evidence.scans(track, since=since)] == ["move", "end"]
    assert evidence.scans({"tracking_history": {"not": "a list"}}, since=since) == []
    with pytest.raises(ProviderError):
        evidence.require_with_carrier({"label": {"valid": True}, "handover": None, "movement": None})


def test_the_shipping_routes_take_the_order_from_the_label(world):
    shop = Shop(world)
    label = shop.label()
    shop.scan(label, "TRANSIT")
    with TestClient(create_app()) as client:
        headers = signed_in_org(client, world)
        assert client.post("/v1/shipping/dispatches", headers=headers,
                           json={"label_receipt_id": label.id, "order_id": "another"}).status_code == 422
        assert client.post("/v1/shipping/dispatches", headers=headers, json={"label_receipt_id": label.id}).json()["verified"] is True
        parcel = client.get("/v1/shipping/parcels", params={"order_id": ORDER}, headers=headers).json()["parcels"][0]
        assert parcel["dispatch_receipt_id"] and parcel["delivery_receipt_id"] is None
