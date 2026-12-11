"""Etsy quantity-only inventory updates through the real gateway against the offline simulator.

Simulator evidence only: no Etsy shop, key or network call is involved. The simulator follows the
inventory schema in Etsy's OpenAPI document, so these tests prove connector, gateway and readback
behaviour, not that Etsy accepted anything. The production request is checked against a labelled
provider double.
"""
from __future__ import annotations

import json
from dataclasses import replace

import httpx

from gluons import gateway, vault
from gluons.actions import ConnectorContext
from gluons.connectors import etsy
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, receipt_environment, request

SIZES = [{"sku": "TEE-S", "price": "19.99", "quantity": 3, "size": "S"},
         {"sku": "TEE-M", "price": "19.99", "quantity": 5, "size": "M"},
         {"sku": "TEE-L", "price": "21.50", "quantity": 0, "size": "L"}]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "etsy")
    return connection_id, automation(world, [etsy.SET_QUANTITY], [connection_id])


def _listing(world, listing_id: int) -> dict:
    return simulator.state("etsy", world.tenant_id).objects[f"listing:{listing_id}"]


def _by_sku(world, listing_id: int) -> dict[str, tuple[int, int]]:
    return {product["sku"]: (product["offerings"][0]["quantity"], product["offerings"][0]["price"]["amount"])
            for product in _listing(world, listing_id)["inventory"]["products"]}


def _puts(world) -> list[str]:
    return [path for method, path in simulator.state("etsy", world.tenant_id).requests if method == "PUT"]


def _set(world, connection_id, automation_id, key, **data) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, etsy.SET_QUANTITY, data, key))


def test_the_catalog_reports_the_etsy_action_and_simulator_but_no_live_connection():
    view = catalog.get("etsy").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("etsy") == ["listings_r", "listings_w"]


def test_one_variation_quantity_changes_and_everything_else_is_sent_back_untouched(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, SIZES)
    old_ids = [product["product_id"] for product in _listing(world, listing_id)["inventory"]["products"]]
    result = _set(world, connection_id, automation_id, "m", listing_id=listing_id, sku="TEE-M", quantity=2,
                  expected_quantity=5)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert _by_sku(world, listing_id) == {"TEE-S": (3, 1999), "TEE-M": (2, 1999), "TEE-L": (0, 2150)}
    inventory = _listing(world, listing_id)["inventory"]
    assert inventory["quantity_on_property"] == [100] and inventory["sku_on_property"] == [100]
    assert [product["product_id"] for product in inventory["products"]] != old_ids and len(_puts(world)) == 1


def test_shadow_reads_the_inventory_and_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, SIZES)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, etsy.SET_QUANTITY,
                                              {"listing_id": listing_id, "sku": "TEE-M", "quantity": 2,
                                               "expected_quantity": 5}, "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["check"]["current_quantities"] == [5]
    assert _puts(world) == []


def test_a_stale_quantity_or_an_unclear_target_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, SIZES)
    stale = _set(world, connection_id, automation_id, "stale", listing_id=listing_id, sku="TEE-M", quantity=2,
                 expected_quantity=4)
    assert stale.status == "failed" and "quantity_changed" in stale.warnings[0]
    unnamed = _set(world, connection_id, automation_id, "unnamed", listing_id=listing_id, quantity=2, expected_quantity=5)
    assert unnamed.status == "failed" and "sku_required" in unnamed.warnings[0]
    wide_id = etsy.seed_listing(world.tenant_id, [{**variant, "quantity": 10} for variant in SIZES], quantity_on_property=[])
    named = _set(world, connection_id, automation_id, "named", listing_id=wide_id, sku="TEE-M", quantity=4, expected_quantity=10)
    assert named.status == "failed" and "quantity_is_listing_wide" in named.warnings[0]
    assert _puts(world) == []


def test_a_listing_wide_quantity_is_set_for_every_variation(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, [{**variant, "quantity": 10} for variant in SIZES], quantity_on_property=[])
    result = _set(world, connection_id, automation_id, "wide", listing_id=listing_id, quantity=4, expected_quantity=10)
    assert result.verified and result.status == "success", result.reasons
    assert _by_sku(world, listing_id) == {"TEE-S": (4, 1999), "TEE-M": (4, 1999), "TEE-L": (4, 2150)}


def test_any_other_change_found_on_readback_is_a_mismatch(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, SIZES)
    original = etsy._write_body

    def price_drift(inventory, targets, quantity):
        body = original(inventory, targets, quantity)
        body["products"][0]["offerings"][0]["price"] = 9.99  # a bug or another writer changing a price
        return body

    etsy._write_body = price_drift
    try:
        result = _set(world, connection_id, automation_id, "drift", listing_id=listing_id, sku="TEE-M", quantity=2,
                      expected_quantity=5)
    finally:
        etsy._write_body = original
    assert result.status == "mismatch" and not result.verified
    assert any("other_fields_changed" in warning for warning in result.warnings)


def test_a_lost_write_response_is_read_back_and_never_resent(world):
    connection_id, automation_id = _setup(world)
    listing_id = etsy.seed_listing(world.tenant_id, SIZES)
    action = request(world, automation_id, connection_id, etsy.SET_QUANTITY,
                     {"listing_id": listing_id, "sku": "TEE-M", "quantity": 2, "expected_quantity": 5}, "lost")
    simulator.inject_fault("etsy", world.tenant_id, "PUT", r"/v3/application/listings/\d+/inventory", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_puts(world)) == 1 and _by_sku(world, listing_id)["TEE-M"] == (2, 1999)


def test_a_simulator_key_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="etsy", environment="production",
                          external_account_id="etsy-fixture", account_display="Etsy (fixture)",
                          granted_scopes=["listings_r", "listings_w"], account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "etsy", simulator.credential("etsy"))))
    automation_id = automation(world, [etsy.SET_QUANTITY], [connection_id])
    action = replace(request(world, automation_id, connection_id, etsy.SET_QUANTITY,
                             {"listing_id": 1, "sku": "A", "quantity": 1, "expected_quantity": 2}, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_production_sends_the_key_pair_and_a_decimal_price_without_read_only_ids():
    """Provider double, not Etsy: checks the requests Gluons would send in production."""
    seen: list[httpx.Request] = []
    inventory = {"products": [{"product_id": 11, "sku": "MUG", "is_deleted": False, "property_values": [],
                               "offerings": [{"offering_id": 12, "quantity": 7, "is_enabled": True, "is_deleted": False,
                                              "readiness_state_id": 3,
                                              "price": {"amount": 1250, "divisor": 100, "currency_code": "USD"}}]}],
                 "price_on_property": [], "quantity_on_property": [], "sku_on_property": [], "readiness_state_on_property": []}

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=inventory)

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="etsy", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"access_token": "12345.tok-abc", "keystring": "ks1", "shared_secret": "ss1"})
    with write_permit("provider double"):
        etsy.SetQuantityConnector().execute(ctx, etsy.SetQuantity(listing_id=77, quantity=3, expected_quantity=7), "k")
    get, put = seen
    assert get.url.host == "api.etsy.com" and get.url.path == "/v3/application/listings/77/inventory"
    assert put.method == "PUT" and put.headers["x-api-key"] == "ks1:ss1" and put.headers["authorization"] == "Bearer 12345.tok-abc"
    product = json.loads(put.content)["products"][0]
    assert "product_id" not in product and "is_deleted" not in product
    assert product["offerings"] == [{"price": 12.5, "quantity": 3, "is_enabled": True, "readiness_state_id": 3}]
