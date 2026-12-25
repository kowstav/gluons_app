"""From a plan to a rehearsed store: drafts, the exact manifest, one paid test order, the owner's go-ahead.

Everything runs on the offline Shopify and Shippo simulators through the real gateway. It rehearses
Gluons' rules. It is never evidence that Shopify, a customer or a tax office accepted anything.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gluons import approvals, launch
from gluons.api.app import create_app
from gluons.authz import Principal
from gluons.commerce import golive, service
from gluons.commerce import shopify_simulator as store
from gluons.config import get_settings
from gluons.core import GluonsError, utcnow
from gluons.db.models import Approval, Connection, LaunchEvidence, LaunchPlan, Notification
from gluons.db.session import tenant_tx
from gluons.providers import simulator
from helpers import World
from provider_flow import automation, connect

ACTIONS = ["shopify.product.create_draft", "shopify.product.publish"]


class Launch:
    """One business, its plan and its simulated store."""

    def __init__(self, world, *, ships: bool = True):
        self.world, self.owner = world, world.owner
        self.shop_id, self.shipper_id = connect(world, "shopify"), connect(world, "shippo") if ships else ""
        self.automation_id = automation(world, ACTIONS, [self.shop_id])
        plan = launch.create_plan(world.owner, goal="Sell clay mugs", country="US")
        self.plan_id = plan["id"]
        with tenant_tx(world.tenant_id) as db:
            db.get(LaunchPlan, self.plan_id).stage = "STORE_ONBOARDING_REQUIRED"
        self.bind(self.shop_id)

    def bind(self, connection_id: str) -> None:
        plan = launch.get_plan(self.owner, self.plan_id)
        launch.bind_store(self.owner, self.plan_id, connection_id, plan["version"])

    def _approved(self, call):
        pending = call()
        if pending.status == "waiting_approval":
            self.decide(pending.approval_id)
            return call()
        return pending

    def decide(self, approval_id: str) -> None:
        with tenant_tx(self.world.tenant_id, self.world.user_id) as db:
            approvals.decide(db, self.owner, approval_id, "approve")

    def draft(self, title: str = "Mug") -> tuple[str, str]:
        payload = {"title": title, "vendor": "Studio North", "description_text": "Plain clay", "source_evidence": ["https://studio.example.test/a"]}
        result = self._approved(lambda: service.stage_product(self.owner, automation_id=self.automation_id, connection_id=self.shop_id,
                                                              payload=payload, idempotency_key=f"draft-{title}", plan_id=self.plan_id))
        assert result.verified, (result.status, result.reasons, result.warnings)
        return result.receipt_id, result.provider_object_id

    def manifest(self, *receipts: str, **changes) -> dict:
        fields = {"draft_receipt_ids": list(receipts), "publication_id": store.PUBLICATION, "fulfilment": "own_shipping",
                  "fulfilment_connection_id": self.shipper_id, "collects_tax": True, "tax_decided_with": "owner", **changes}
        return golive.set_manifest(self.owner, self.plan_id, golive.Manifest(**fields))

    def order(self, *products: str, **details) -> str:
        return store.place_order(self.world.tenant_id, dict.fromkeys(products, 1), **details)["id"]

    def check(self, order_id: str) -> dict:
        return golive.check(self.owner, self.plan_id, test_order_id=order_id)

    def go(self) -> None:
        self.decide(golive.request_approval(self.owner, self.plan_id)["approval_id"])

    def publish(self, product_id: str, title: str = "Mug", key: str = "go", *, with_plan: bool = True, **changes):
        payload = {"product_id": product_id, "publication_id": store.PUBLICATION, "expected_title": title, "expected_vendor": "Studio North",
                   "expected_description": "Plain clay", **changes}
        return self._approved(lambda: service.execute_commerce_action(
            self.owner, action="shopify.product.publish", automation_id=self.automation_id, connection_id=self.shop_id, payload=payload,
            idempotency_key=f"publish-{title}-{key}", plan_id=self.plan_id if with_plan else None))

    @property
    def readiness(self) -> dict:
        return launch.get_plan(self.owner, self.plan_id)["readiness"]

    def statuses(self) -> dict[str, str]:
        return {name: check["status"] for name, check in self.readiness["checks"].items()}

    def ready_to_go(self) -> str:
        """Everything up to the owner's go-ahead. Returns the product."""
        receipt, product = self.draft()
        store.finish_store_setup(self.world.tenant_id)
        store.activate_product(self.world.tenant_id, product)
        self.manifest(receipt)
        assert self.check(self.order(product))["passed"]
        return product


def _code(call) -> str:
    with pytest.raises(GluonsError) as error:
        call()
    return error.value.code


def test_a_store_is_rehearsed_from_draft_to_publication(world):
    shop = Launch(world)
    receipt, product = shop.draft()
    other_receipt, other = shop.draft("Bowl")
    assert shop.statuses()["store_connection"] == "verified" and shop.statuses()["catalog_drafts"] == "blocked"
    first = shop.manifest(receipt, other_receipt)
    # The store is not finished: the owner has not set up payments, shipping or activated anything.
    problems = shop.check(shop.order(product, other))["problems"]
    assert problems["payment_eligibility"] and problems["tax_and_shipping"] and len(problems["catalog_drafts"]) == 2
    assert _code(lambda: golive.request_approval(shop.owner, shop.plan_id)) == "LAUNCH_NOT_READY"
    store.finish_store_setup(world.tenant_id)
    for item in (product, other):
        store.activate_product(world.tenant_id, item)
    assert shop.check(shop.order(product, other))["passed"]
    assert _code(lambda: shop.publish(product)) == "GO_LIVE_NOT_APPROVED"
    shop.go()
    assert shop.publish(product).verified
    assert shop.statuses()["publication"] == "blocked" and not shop.readiness["rehearsal_complete"]
    assert shop.publish(other, "Bowl").verified
    view = shop.readiness
    assert set(shop.statuses().values()) == {"verified"} and view["rehearsal_complete"] and view["status"] == "rehearsed"
    # A finished rehearsal is still not a live store, and no payment or tax claim is made.
    assert not view["store_live"] and not view["payment_verified"]
    assert not launch.evidence(shop.owner, shop.plan_id)["live_store_verified"]
    assert view == launch.evidence(shop.owner, shop.plan_id)["readiness"]
    assert "not tax advice" in first["notice"]
    with tenant_tx(world.tenant_id) as db:
        assert all(row.is_test for row in db.scalars(select(LaunchEvidence).where(LaunchEvidence.kind.in_(("launch_manifest", "go_live_check")))))


@pytest.mark.parametrize(("details", "area", "words"), [
    ({"test": False}, "test_checkout", "not a rehearsal"),
    ({"paid": False}, "test_checkout", "not paid"),
    ({"tax_minor": 0}, "tax_and_shipping", "charged none"),
    ({"shipping_minor": None}, "tax_and_shipping", "no shipping method"),
])
def test_a_test_order_must_prove_the_whole_checkout(world, details, area, words):
    shop = Launch(world)
    product = shop.ready_to_go()
    result = shop.check(shop.order(product, **details))
    assert not result["passed"] and any(words in text for text in result["problems"][area])
    assert shop.statuses()[area] == "blocked"
    assert _code(lambda: golive.request_approval(shop.owner, shop.plan_id)) == "LAUNCH_NOT_READY"


def test_refunded_older_or_mixed_orders_do_not_count(world):
    shop = Launch(world)
    receipt, product = shop.draft()
    store.finish_store_setup(world.tenant_id)
    store.activate_product(world.tenant_id, product)
    early = shop.order(product)
    shop.manifest(receipt, collects_tax=False)
    assert any("after choosing" in text for text in shop.check(early)["problems"]["test_checkout"])
    refunded = shop.order(product)
    store.refund_order(world.tenant_id, refunded)
    assert any("refunded" in text for text in shop.check(refunded)["problems"]["test_checkout"])
    found = shop.check(shop.order(product, "gid://shopify/Product/999"))["problems"]
    assert any("only products from this launch" in text for text in found["test_checkout"])
    # The owner said they do not collect tax, and the store charged some.
    assert any("not to collect tax" in text for text in found["tax_and_shipping"])
    assert _code(lambda: shop.check("gid://shopify/Order/404")) == "INSUFFICIENT_EVIDENCE"


def test_only_the_approved_products_channel_and_words_can_go_live(world):
    shop = Launch(world)
    _, stranger = shop.draft("Vase")
    product = shop.ready_to_go()
    shop.go()
    store.activate_product(world.tenant_id, stranger)
    assert _code(lambda: shop.publish(stranger, "Vase")) == "NOT_IN_MANIFEST"
    assert _code(lambda: shop.publish(product, publication_id="gid://shopify/Publication/2")) == "NOT_IN_MANIFEST"
    assert _code(lambda: shop.publish(product, expected_description="Glazed clay")) == "NOT_IN_MANIFEST"
    assert _code(lambda: shop.publish(product, expected_vendor=None)) == "NOT_IN_MANIFEST"
    assert ("POST", "/GluonsPublishProduct") not in simulator.state("shopify", world.tenant_id).applied
    # Shopify's own copy changed after the go-ahead. The connector reads it again and stops.
    simulator.state("shopify", world.tenant_id).objects[product]["description"] = "Glazed clay"
    changed = shop.publish(product)
    assert changed.status == "failed" and not changed.verified


def test_changing_the_manifest_or_waiting_too_long_needs_a_new_decision(world):
    shop = Launch(world)
    product = shop.ready_to_go()
    shop.go()
    assert shop.statuses()["publication_approval"] == "verified"
    receipt = launch.get_plan(shop.owner, shop.plan_id)["state"]["staged_product_receipts"][0]
    shop.manifest(receipt)  # Unchanged, so nothing is lost.
    assert shop.statuses()["publication_approval"] == "verified"
    with tenant_tx(world.tenant_id) as db:
        row = db.scalar(select(LaunchEvidence).where(LaunchEvidence.kind == "go_live_check"))
        row.recorded_at = utcnow() - timedelta(hours=25)
    assert shop.statuses()["test_checkout"] == "blocked" and _code(lambda: shop.publish(product)) == "LAUNCH_NOT_READY"
    shop.manifest(receipt, tax_decided_with="Our accountant")
    assert shop.statuses()["publication_approval"] == "blocked"
    with tenant_tx(world.tenant_id) as db:
        assert [row.status for row in db.scalars(select(Approval).where(Approval.kind == golive.APPROVAL_KIND))] == ["cancelled"]
    assert _code(lambda: golive.request_approval(shop.owner, shop.plan_id)) == "conflict".upper()


def test_a_refused_or_assistant_decision_is_not_a_go_ahead(world):
    shop = Launch(world)
    product = shop.ready_to_go()
    asked = golive.request_approval(shop.owner, shop.plan_id)
    assert golive.request_approval(shop.owner, shop.plan_id)["approval_id"] == asked["approval_id"]
    assistant = replace(shop.owner, kind="assistant")
    with tenant_tx(world.tenant_id, world.user_id) as db, pytest.raises(GluonsError):
        approvals.decide(db, assistant, asked["approval_id"], "approve")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, shop.owner, asked["approval_id"], "deny")
    assert _code(lambda: shop.publish(product)) == "GO_LIVE_NOT_APPROVED"
    # The owner may change their mind, with a new decision.
    shop.go()
    assert shop.publish(product).verified


def test_a_real_store_can_never_publish_without_the_gate(world):
    """No real store is touched: the simulated one is only labelled as production to reach the rule."""
    shop = Launch(world)
    _, product = shop.draft()
    store.activate_product(world.tenant_id, product)
    with tenant_tx(world.tenant_id) as db:
        db.get(Connection, shop.shop_id).environment = "production"
    assert _code(lambda: shop.publish(product)) == "GO_LIVE_NOT_APPROVED"
    assert _code(lambda: shop.publish(product, with_plan=False)) == "GO_LIVE_NOT_APPROVED"


def test_leaving_out_the_plan_is_no_way_around_its_gate(world):
    shop = Launch(world)
    _, later = shop.draft("Vase")
    store.activate_product(world.tenant_id, later)
    product = shop.ready_to_go()
    assert _code(lambda: shop.publish(product, with_plan=False)) == "GO_LIVE_NOT_APPROVED"
    shop.go()
    assert shop.publish(product).verified
    # After the launch, one more product needs only its own approval.
    assert shop.publish(later, "Vase", with_plan=False).verified


def test_shipping_must_be_confirmed_and_from_the_same_world_as_the_store(world):
    shop = Launch(world)
    product = shop.ready_to_go()
    shop.go()
    with tenant_tx(world.tenant_id) as db:
        db.get(Connection, shop.shipper_id).environment = "sandbox"
    assert "both be real" in shop.readiness["checks"]["operations_and_fulfillment"]["next_action"]
    assert _code(lambda: shop.publish(product)) == "LAUNCH_NOT_READY"
    receipt = launch.get_plan(shop.owner, shop.plan_id)["state"]["staged_product_receipts"][0]
    assert _code(lambda: shop.manifest(receipt, fulfilment="supplier_ships")) == "NOT_FOUND"
    assert _code(lambda: shop.manifest("rct_unknown")) == "INSUFFICIENT_EVIDENCE"


def test_another_business_cannot_read_or_change_the_launch(world):
    shop = Launch(world)
    shop.ready_to_go()
    stranger = World.create().owner
    assert _code(lambda: golive.check(stranger, shop.plan_id, test_order_id="gid://shopify/Order/1")) == "NOT_FOUND"
    assert _code(lambda: golive.request_approval(stranger, shop.plan_id)) == "NOT_FOUND"


# --- Losing the store, in part or whole ------------------------------------------------------------

@pytest.fixture
def shopify_app(monkeypatch):
    monkeypatch.setattr(get_settings(), "shopify_client_secret", "launch-test-secret")

    def deliver(topic: str, body: dict, shop: str, delivery: str = "delivery-0001") -> dict:
        raw = json.dumps(body).encode()
        signature = base64.b64encode(hmac.new(b"launch-test-secret", raw, hashlib.sha256).digest()).decode()
        return service.app_webhook(raw, signature, delivery, topic, shop)

    return deliver


def test_losing_a_permission_stops_publishing_until_it_returns(world, shopify_app):
    shop = Launch(world)
    product = shop.ready_to_go()
    shop.go()
    domain, settings = store.shop_for(world.tenant_id), store.store(world.tenant_id)
    everything = list(settings["scopes"])
    # The event alone changes nothing: Gluons asks the store, which still grants everything.
    claim = {"previous": everything, "current": []}
    assert shopify_app("app/scopes_update", claim, domain)["outcome"] == {"added": [], "removed": []}
    settings["scopes"] = [scope for scope in everything if scope != "write_publications"]
    assert shopify_app("app/scopes_update", claim, domain)["outcome"]["removed"] == ["write_publications"]
    with tenant_tx(world.tenant_id) as db:
        note = db.scalar(select(Notification).where(Notification.kind == "connection_changed"))
        assert "write_publications" in note.body
    refused = shop.publish(product)
    assert refused.status == "denied" and not refused.verified
    assert _code(lambda: shop.check("gid://shopify/Order/1")) == "SCOPE_INSUFFICIENT"
    settings["scopes"] = everything
    assert shopify_app("app/scopes_update", claim, domain)["outcome"]["added"] == ["write_publications"]
    assert shop.publish(product, key="again").verified
    assert shopify_app("app/scopes_update", claim, "nobody.myshopify.com")["status"] == "ignored_unknown_store"
    with pytest.raises(GluonsError):
        service.app_webhook(b"{}", "bad", "delivery-0002", "app/scopes_update", domain)


def test_a_removed_app_ends_the_launch_and_a_new_install_starts_the_checks_again(world, shopify_app):
    shop = Launch(world)
    product = shop.ready_to_go()
    shop.go()
    receipt = launch.get_plan(shop.owner, shop.plan_id)["state"]["staged_product_receipts"][0]
    domain = store.shop_for(world.tenant_id)
    assert shopify_app("app/uninstalled", {"id": 1, "myshopify_domain": domain}, domain)["outcome"] == {"connections_closed": 1}
    statuses = shop.statuses()
    assert statuses.pop("store_connection") == "needs_reauth" and statuses.pop("internal_draft") == "verified"
    assert set(statuses.values()) == {"blocked"}
    assert not shop.publish(product).verified
    assert _code(lambda: shop.manifest(receipt)) == "CONNECTION_REQUIRED"
    # Installed again: a new connection to the same store, confirmed and bound by the owner.
    shop.shop_id = connect(world, "shopify")
    shop.automation_id = automation(world, ACTIONS, [shop.shop_id])
    plan = launch.get_plan(shop.owner, shop.plan_id)
    with tenant_tx(world.tenant_id) as db:
        db.get(LaunchPlan, shop.plan_id).state = {**plan["state"], "started": True}
    assert launch.resume(shop.owner, shop.plan_id, plan["version"])["stage"] == "STORE_ONBOARDING_REQUIRED"
    shop.bind(shop.shop_id)
    assert shop.statuses()["store_connection"] == "verified" and shop.statuses()["publication_approval"] == "blocked"
    assert _code(lambda: shop.publish(product, key="again")) == "GO_LIVE_NOT_APPROVED"
    # The drafts are still in the store, so they are checked again, not made again.
    shop.manifest(receipt)
    assert shop.check(shop.order(product))["passed"]
    shop.go()
    assert shop.publish(product, key="again").verified and shop.readiness["rehearsal_complete"]


def test_the_gate_is_reachable_over_http_and_needs_a_signed_in_person(world):
    client = TestClient(create_app())
    assert client.post("/v1/commerce/plans/lpl_x/go-live-approval").status_code in (401, 403)


def test_a_reader_cannot_start_a_launch(world):
    shop = Launch(world)
    reader = Principal(**{**shop.owner.__dict__, "role": None, "scopes": frozenset({"launch:read"}), "kind": "assistant"})
    assert _code(lambda: golive.request_approval(reader, shop.plan_id)) in ("FORBIDDEN", "SCOPE_REQUIRED", "INSUFFICIENT_SCOPE")
