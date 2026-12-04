"""A stateful fictional storefront exercises product drafts and exact publication approvals."""

from __future__ import annotations

import html
import json

import httpx

from gluons import approvals, launch, policy
from gluons.commerce import service, shopify
from gluons.connectors.shopify import PublishProduct
from gluons.core import utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from test_commerce_integrations import connected
from test_commerce_integrations import fresh_shop as fresh_shop
from test_commerce_integrations import owner as owner

PUBLICATION = "gid://shopify/Publication/4"


class CatalogProvider:
    def __init__(self):
        self.products = {}
        self.attempts = []
        self.drop_first_publish_response = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        operation = body["query"].split()[1].split("(")[0]
        variables = body["variables"]
        if operation == "GluonsStageProduct":
            supplied = variables["product"]
            product_id = f"gid://shopify/Product/{len(self.products) + 1}"
            product = {"id": product_id, "title": supplied["title"], "vendor": supplied["vendor"], "handle": supplied["handle"],
                       "description": html.unescape(supplied["descriptionHtml"].replace("<br>", "\n")),
                       "status": "DRAFT", "publishedOnPublication": False}
            self.products[product_id] = product
            data = {"productCreate": {"product": product, "userErrors": []}}
        elif operation in {"GluonsVerifyProduct", "GluonsPublicationState"}:
            data = {"product": self.products[variables["id"]]}
            if operation == "GluonsPublicationState":
                assert variables["publication"] == PUBLICATION
                data["publication"] = {"id": PUBLICATION, "name": "Fictional shop"}
        elif operation == "GluonsPublishProduct":
            assert variables["input"] == [{"publicationId": PUBLICATION}]
            product = self.products[variables["id"]]
            assert product["status"] == "ACTIVE"
            self.attempts.append(product["id"])
            product["publishedOnPublication"] = True
            if self.drop_first_publish_response:
                self.drop_first_publish_response = False
                return httpx.Response(504, json={"error": "fictional lost response after publication"})
            data = {"publishablePublish": {"userErrors": []}}
        else:
            raise AssertionError(f"Unexpected simulated catalog operation: {operation}")
        return httpx.Response(200, json={"data": data})


def test_fictional_catalog_recovers_partial_publication_with_exact_content(world, owner, monkeypatch):
    merchant_id = connected(world, owner, monkeypatch)
    automation = world.order_automation()
    plan = launch.create_plan(owner, goal="Launch the fictional Northline kit catalog", country="IN")
    started = launch.start(owner, plan["id"], plan["version"])
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, owner, started["state"]["approval_id"], "approve")
        merchant = db.get(Connection, merchant_id)
        merchant.account_confirmed_at = utcnow()
        merchant.environment = "simulator"
        merchant.granted_scopes = ["read_products", "write_products", "read_publications", "write_publications"]
        row = db.get(Automation, automation["id"])
        row.mode, row.status = "supervised", "active"
        signed = policy.propose(db, owner, row.id, {"mode": "supervised", "allowed_actions": [
            "shopify.product.create_draft", "shopify.product.publish",
        ], "connection_ids": [merchant_id]})
        policy.sign(db, owner, signed.id)
    resumed = launch.resume(owner, plan["id"], started["version"])
    launch.bind_store(owner, plan["id"], merchant_id, resumed["version"])
    catalog = CatalogProvider()
    transport = httpx.MockTransport(catalog.handle)
    original_request = shopify.request
    monkeypatch.setattr(shopify, "request", lambda *args, **kwargs: original_request(*args, **{**kwargs, "transport": transport}))
    scope = {"automation_id": automation["id"], "connection_id": merchant_id, "plan_id": plan["id"]}

    def approve(result):
        assert result.status == "waiting_approval"
        with tenant_tx(world.tenant_id, world.user_id) as db:
            approvals.decide(db, owner, result.approval_id, "approve")

    def stage(title):
        args = {**scope, "payload": {"title": title, "vendor": "Northline", "description_text": "Reviewed kit details.",
                "source_evidence": ["https://suppliers.example.test/catalog/kits"]}, "idempotency_key": f"draft-{title}"}
        approve(service.stage_product(owner, **args))
        drafted = service.stage_product(owner, **args)
        assert drafted.verified
        return drafted.provider_object_id

    def publish(product_id, title, key, description="Reviewed kit details."):
        payload = {"product_id": product_id, "expected_title": title, "publication_id": PUBLICATION,
                   "expected_vendor": "Northline", "expected_description": description}
        return service.execute_commerce_action(owner, **scope, action="shopify.product.publish", payload=payload, idempotency_key=key)

    first = stage("Starter Kit")
    second = stage("Workshop Kit")
    assert all(item["status"] == "DRAFT" and not item["publishedOnPublication"] for item in catalog.products.values())
    for product in catalog.products.values():
        product["status"] = "ACTIVE"
    approve(publish(first, "Starter Kit", "publication-first"))
    approve(publish(second, "Workshop Kit", "publication-second"))
    assert catalog.attempts == []

    uncertain = publish(first, "Starter Kit", "publication-first")
    assert uncertain.status == "retry" and catalog.attempts == [first]
    recovered = publish(first, "Starter Kit", "publication-first")
    assert recovered.verified and publish(first, "Starter Kit", "publication-first").duplicate
    catalog.products[second]["description"] = "New kit details after review."
    changed = publish(second, "Workshop Kit", "publication-second")
    assert not changed.verified and catalog.attempts == [first]

    projection = launch.get_plan(owner, plan["id"])["readiness"]
    assert [item["resource_id"] for item in projection["checks"]["publication"]["recent_individual_receipts"]] == [first]
    assert projection["store_live"] is False
    approve(publish(second, "Workshop Kit", "publication-second-reviewed", "New kit details after review."))
    result = publish(second, "Workshop Kit", "publication-second-reviewed", "New kit details after review.")
    assert result.verified and catalog.attempts == [first, second]
    projection = launch.get_plan(owner, plan["id"])["readiness"]
    receipts = projection["checks"]["publication"]["recent_individual_receipts"]
    assert {item["resource_id"] for item in receipts if item["environment"] == "simulator"} == {first, second}
    assert projection["store_live"] is False


def test_unset_publication_snapshot_preserves_original_approval_input():
    fields = {"product_id": "gid://shopify/Product/18", "publication_id": PUBLICATION, "expected_title": "Fictional product"}
    assert PublishProduct(**fields).model_dump(mode="json") == fields
