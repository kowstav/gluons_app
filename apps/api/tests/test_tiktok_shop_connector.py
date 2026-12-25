"""TikTok Shop warehouse stock updates through the real gateway against the offline simulator.

Simulator evidence only: no TikTok shop, app or network call is involved. The simulator checks the
request signature and follows the Product API shapes described in a third-party spec generated
from TikTok's docs, so these tests prove connector, gateway and readback behaviour, not that TikTok
accepted anything. The production request is checked against a labelled provider double.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace

import httpx

from gluons import gateway, vault
from gluons.actions import ConnectorContext
from gluons.connectors import tiktok_shop as tts
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.net import write_permit
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "tiktok_shop")
    return connection_id, automation(world, [tts.SET_INVENTORY], [connection_id])


def _seed(world, **kwargs) -> tuple[str, list[dict]]:
    product_id = tts.seed_product(world.tenant_id, [
        {"seller_sku": "CAP-RED", "price": "15.00", "stock": {"7001": 12}},
        {"seller_sku": "CAP-BLUE", "price": "15.00", "stock": {"7001": 4, "7002": 9}}], **kwargs)
    return product_id, simulator.state("tiktok_shop", world.tenant_id).objects[f"product:{product_id}"]["skus"]


def _stock(sku: dict) -> dict[str, int]:
    return {row["warehouse_id"]: row["quantity"] for row in sku["inventory"]}


def _updates(world) -> list[str]:
    return posted("tiktok_shop", world.tenant_id, "/product/202309/products/")


def _set(world, connection_id, automation_id, key, **data) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, tts.SET_INVENTORY, data, key))


def test_the_catalog_reports_the_tiktok_action_and_simulator_but_no_live_connection():
    view = catalog.get("tiktok_shop").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("tiktok_shop") == []


def test_one_warehouse_quantity_changes_and_other_stock_is_resent_untouched(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    result = _set(world, connection_id, automation_id, "blue", product_id=product_id, sku_id=skus[1]["id"],
                  warehouse_id="7002", quantity=3, expected_quantity=9)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert _stock(skus[1]) == {"7001": 4, "7002": 3} and _stock(skus[0]) == {"7001": 12}
    assert len(_updates(world)) == 1


def test_a_single_warehouse_sku_needs_no_warehouse_id_but_a_split_one_does(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    red = _set(world, connection_id, automation_id, "red", product_id=product_id, sku_id=skus[0]["id"], quantity=0,
               expected_quantity=12)
    assert red.verified and _stock(skus[0]) == {"7001": 0}
    blue = _set(world, connection_id, automation_id, "blue", product_id=product_id, sku_id=skus[1]["id"], quantity=1,
                expected_quantity=4)
    assert blue.status == "failed" and "warehouse_required" in blue.warnings[0]
    assert len(_updates(world)) == 1


def test_shadow_reads_the_product_and_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, tts.SET_INVENTORY,
                                              {"product_id": product_id, "sku_id": skus[0]["id"], "quantity": 5,
                                               "expected_quantity": 12}, "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["check"]["current_quantity"] == 12
    assert _updates(world) == []


def test_a_stale_quantity_or_a_frozen_product_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    stale = _set(world, connection_id, automation_id, "stale", product_id=product_id, sku_id=skus[0]["id"], quantity=5,
                 expected_quantity=11)
    assert stale.status == "failed" and "quantity_changed" in stale.warnings[0]
    frozen_id, frozen_skus = _seed(world, status="PLATFORM_DEACTIVATED")
    frozen = _set(world, connection_id, automation_id, "frozen", product_id=frozen_id, sku_id=frozen_skus[0]["id"],
                  quantity=5, expected_quantity=12)
    assert frozen.status == "failed" and "product_status_blocks_update" in frozen.warnings[0]
    assert _updates(world) == []


def test_errors_listed_in_a_successful_reply_are_read_back_before_anything_is_resent(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    original = tts.SetInventoryConnector._check

    def warehouse_added_meanwhile(self, ctx, payload):
        checked = original(self, ctx, payload)
        # Another tool assigns a new warehouse after Gluons read the product.
        if len(skus[0]["inventory"]) == 1:
            skus[0]["inventory"].append({"warehouse_id": "7003", "quantity": 2})
        return checked

    tts.SetInventoryConnector._check = warehouse_added_meanwhile
    try:
        action = request(world, automation_id, connection_id, tts.SET_INVENTORY,
                         {"product_id": product_id, "sku_id": skus[0]["id"], "warehouse_id": "7001", "quantity": 6,
                          "expected_quantity": 12}, "race")
        first = approve_and_run(world, action)
        assert first.status == "retry" and _stock(skus[0]) == {"7001": 12, "7003": 2}
        second = gateway.execute(action)
    finally:
        tts.SetInventoryConnector._check = original
    assert second.verified and second.status == "success", second.reasons
    assert _stock(skus[0]) == {"7001": 6, "7003": 2} and len(_updates(world)) == 2


def test_a_lost_update_response_is_read_back_and_never_resent(world):
    connection_id, automation_id = _setup(world)
    product_id, skus = _seed(world)
    action = request(world, automation_id, connection_id, tts.SET_INVENTORY,
                     {"product_id": product_id, "sku_id": skus[0]["id"], "quantity": 7, "expected_quantity": 12}, "lost")
    simulator.inject_fault("tiktok_shop", world.tenant_id, "POST", r".+/inventory/update", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_updates(world)) == 1 and _stock(skus[0]) == {"7001": 7}


def test_a_simulator_key_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="tiktok_shop", environment="production",
                          external_account_id="tts-fixture", account_display="TikTok Shop (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "tiktok_shop", simulator.credential("tiktok_shop"))))
    automation_id = automation(world, [tts.SET_INVENTORY], [connection_id])
    action = replace(request(world, automation_id, connection_id, tts.SET_INVENTORY,
                             {"product_id": "1", "sku_id": "2", "quantity": 1, "expected_quantity": 2}, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_the_signature_wraps_path_sorted_params_and_body_in_the_secret():
    expected = hmac.new(b"s3cret", b"s3cret/p/1a1b2{\"x\":1}s3cret", hashlib.sha256).hexdigest()
    assert tts.sign("/p/1", {"b": "2", "a": "1", "sign": "old", "access_token": "t"}, b'{"x":1}', "s3cret") == expected


def test_production_signs_the_exact_bytes_it_sends():
    """Provider double, not TikTok: checks the requests Gluons would send in production."""
    seen: list[httpx.Request] = []
    product = {"id": "100", "status": "ACTIVATE", "skus": [{"id": "200", "seller_sku": "A", "price": {"sale_price": "5"},
                                                            "inventory": [{"warehouse_id": "300", "quantity": 4}]}]}

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        data = {"errors": []} if req.method == "POST" else product
        return httpx.Response(200, json={"code": 0, "message": "Success", "request_id": "r", "data": data})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="tiktok_shop", environment="production",
                           external_account_id=None, metadata={"shop_cipher": "ROW_abc"}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"app_key": "appk", "app_secret": "apps", "access_token": "tok"})
    with write_permit("provider double"):
        tts.SetInventoryConnector().execute(ctx, tts.SetInventory(product_id="100", sku_id="200", quantity=1,
                                                                  expected_quantity=4), "k")
    for sent in seen:
        params = dict(sent.url.params)
        assert sent.url.host == "open-api.tiktokglobalshop.com" and sent.headers["x-tts-access-token"] == "tok"
        assert params["app_key"] == "appk" and params["shop_cipher"] == "ROW_abc"
        assert params["sign"] == tts.sign(sent.url.path, params, sent.content, "apps")
    update = seen[1]
    assert update.url.path == "/product/202309/products/100/inventory/update"
    assert json.loads(update.content) == {"skus": [{"id": "200", "inventory": [{"warehouse_id": "300", "quantity": 1}]}]}
