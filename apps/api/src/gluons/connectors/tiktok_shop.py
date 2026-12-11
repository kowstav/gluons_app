"""TikTok Shop: change one SKU's stock in one warehouse and nothing else.

TikTok Shop's Partner API lives at `https://open-api.tiktokglobalshop.com`. Every request carries
`app_key`, a Unix `timestamp`, the shop's `shop_cipher` and a `sign` in the query, and the seller's
token in `x-tts-access-token`. The sign is a lowercase hex HMAC-SHA256, keyed with the app secret,
over: the secret, the request path, each query parameter except `sign` and `access_token` sorted
by name as name then value, the exact JSON body, and the secret again. Gluons therefore sends the
exact bytes it signed. The app key and secret belong to the Gluons Partner app; the connection flow
stores them with the shop's token in the vault, and the shop cipher (not a secret) in the
connection metadata. There is no sandbox host, so a connection is either production or the
offline simulator, and a simulator key is refused anywhere else. Production shops can authorize
only after TikTok's Partner Center app review.

`POST /product/202309/products/{id}/inventory/update` must list every warehouse assigned to the
SKU. So Gluons reads the product, changes only the chosen warehouse's quantity, resends the others
as they are, and leaves backorder and handling-time settings out, which leaves them unchanged.
Before writing, the warehouse quantity must equal `expected_quantity`, so a sale or another tool's
change since the owner looked stops the update. TikTok can answer code 0 and still list per-SKU
errors, so any listed error is treated as a write that may have partly landed and is read back.
Readback checks the new quantity and a fingerprint of all other SKUs, warehouses and prices taken
just before the write.

Real TikTok shops cannot be connected yet, so this action runs only against the offline simulator
below. TikTok's documentation pages are rendered in the browser and could not be read on
2026-12-11. The signing rule, paths, body and statuses come from a third-party OpenAPI description
and SDK generated from those docs (github.com/isaackogan/TikTok-Shop-Api-SDKs, spec 2026.11.19),
whose README says its signing has not been checked against the live API. Confirm them in Partner
Center before activation.
"""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.core import sha256_hex
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "tiktok_shop"
SET_INVENTORY = "tiktok_shop.sku.set_inventory"
VERSION = "202309"
# Product statuses that accept an inventory update.
UPDATABLE = ("DRAFT", "PENDING", "FAILED", "ACTIVATE", "SELLER_DEACTIVATED")
SIMULATOR_APP_KEY = "sim_app"
SIMULATOR_CIPHER = "SIMCIPHER"
_ID = r"^\d{1,32}$"

TIKTOK = ProviderAPI(PROVIDER, production="https://open-api.tiktokglobalshop.com",
                     headers=lambda credentials: {"x-tts-access-token": str(credentials.get("access_token") or "")})


def sign(path: str, params: dict[str, str], body: bytes, app_secret: str) -> str:
    pairs = sorted((key, value) for key, value in params.items() if key not in ("sign", "access_token"))
    text = app_secret + path + "".join(key + value for key, value in pairs) + body.decode() + app_secret
    return hmac.new(app_secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def simulator_secret(token: str) -> str:
    """The simulator's app secret, derived from its credential so requests are really signed."""
    return "simsecret_" + sha256_hex(token)[:32]


def _keys(ctx: ConnectorContext) -> tuple[str, str, str, str]:
    """(app_key, app_secret, access_token, shop_cipher) for this connection."""
    credentials = ctx.credentials()
    sim = credentials.get("api_key")
    is_sim = isinstance(sim, str) and sim.startswith(simulator.SIM_PREFIX)
    if is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored TikTok Shop credentials do not match this connection. Reconnect the shop.")
    if is_sim:
        return SIMULATOR_APP_KEY, simulator_secret(sim), sim, SIMULATOR_CIPHER
    values = [credentials.get(name) for name in ("app_key", "app_secret", "access_token")]
    cipher = ctx.metadata.get("shop_cipher")
    if not all(isinstance(value, str) and value and not value.startswith(simulator.SIM_PREFIX) for value in values):
        raise ProviderError("auth", "The stored TikTok Shop credentials are incomplete. Reconnect the shop.")
    if not isinstance(cipher, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{1,256}", cipher):
        raise ProviderError("permanent", "The TikTok Shop connection has no shop cipher. Reconnect the shop.")
    return values[0], values[1], values[2], cipher


def _call(ctx: ConnectorContext, method: str, path: str, body: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    app_key, app_secret, token, cipher = _keys(ctx)
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode() if body is not None else b""
    params = {"app_key": app_key, "timestamp": str(int(time.time())), "shop_cipher": cipher}
    params["sign"] = sign(path, params, raw, app_secret)
    session = dataclasses.replace(ctx, credentials=lambda: {"access_token": token})
    answer = TIKTOK.call(session, method, path, params=params, content=raw if body is not None else None,
                         headers={"Content-Type": "application/json"}, **kwargs)
    if answer is None:
        return None
    if not isinstance(answer, dict) or not isinstance(answer.get("code"), int):
        raise ProviderError("ambiguous" if method != "GET" else "retryable", "TikTok Shop returned a reply Gluons could not read.")
    if answer["code"] != 0:
        raise ProviderError("permanent", f"TikTok Shop refused the request ({answer['code']}).")
    return answer.get("data")


def _product(ctx: ConnectorContext, product_id: str) -> dict[str, Any] | None:
    data = _call(ctx, "GET", f"/product/{VERSION}/products/{product_id}", allow_404=True)
    return data if isinstance(data, dict) and str(data.get("id")) == product_id else None


def _sku(product: dict[str, Any], sku_id: str) -> dict[str, Any] | None:
    hits = [sku for sku in product.get("skus") or [] if isinstance(sku, dict) and str(sku.get("id")) == sku_id]
    return hits[0] if len(hits) == 1 else None


def _stock(sku: dict[str, Any]) -> dict[str, int]:
    return {str(row.get("warehouse_id")): int(row.get("quantity") or 0) for row in sku.get("inventory") or []
            if isinstance(row, dict)}


def _fingerprint(product: dict[str, Any], sku_id: str, warehouse_id: str) -> str:
    """All SKUs, warehouses, quantities and prices except the one quantity Gluons changes."""
    shape = []
    for sku in product.get("skus") or []:
        if not isinstance(sku, dict):
            continue
        stock = {warehouse: None if str(sku.get("id")) == sku_id and warehouse == warehouse_id else quantity
                 for warehouse, quantity in _stock(sku).items()}
        shape.append({"id": str(sku.get("id")), "seller_sku": sku.get("seller_sku"), "price": sku.get("price"),
                      "stock": sorted(stock.items())})
    return sha256_hex(json.dumps(sorted(shape, key=lambda row: row["id"]), sort_keys=True, default=str))


class SetInventory(BaseModel):
    """Set one SKU's quantity in one warehouse, leaving every other quantity and setting as it is."""

    model_config = ConfigDict(extra="forbid")
    product_id: str = Field(pattern=_ID)
    sku_id: str = Field(pattern=_ID)
    warehouse_id: str | None = Field(default=None, pattern=_ID, description="Required when the SKU has several warehouses")
    quantity: int = Field(ge=0, le=99_999)
    expected_quantity: int = Field(ge=0, le=99_999, description="The quantity the owner saw; the update stops if it changed")


def _target(product: dict[str, Any], payload: SetInventory) -> tuple[dict[str, Any] | None, str | None, list[str]]:
    sku = _sku(product, payload.sku_id)
    if sku is None:
        return None, None, ["sku_not_found"]
    stock = _stock(sku)
    if payload.warehouse_id is None:
        if len(stock) != 1:
            return sku, None, ["warehouse_required"]
        return sku, next(iter(stock)), []
    if payload.warehouse_id not in stock:
        return sku, None, ["warehouse_not_found"]
    return sku, payload.warehouse_id, []


class SetInventoryConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return TIKTOK.client(ctx)

    def _check(self, ctx: ConnectorContext, payload: SetInventory) -> tuple[dict[str, Any], dict[str, Any], str, dict[str, Any]]:
        product = _product(ctx, payload.product_id)
        if product is None:
            raise ProviderError("permanent", "TikTok Shop has no such product in this shop.")
        sku, warehouse, problems = _target(product, payload)
        if product.get("status") not in UPDATABLE:
            problems.append("product_status_blocks_update")
        current = _stock(sku).get(warehouse) if sku is not None and warehouse is not None else None
        if warehouse is not None and current != payload.expected_quantity:
            problems.append("quantity_changed")
        return product, sku or {}, warehouse or "", {"product_status": product.get("status"), "warehouse_id": warehouse,
                                                     "current_quantity": current, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: SetInventory) -> dict:
        return {"would_set_quantity": payload.quantity, "sku_id": payload.sku_id, "check": self._check(ctx, payload)[3],
                "notice": "Only this warehouse quantity changes. Other warehouses are resent as TikTok Shop holds them."}

    def execute(self, ctx: ConnectorContext, payload: SetInventory, idempotency_key: str) -> ProviderResult:
        product, sku, warehouse, check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "TikTok Shop update refused before sending: " + ", ".join(check["problems"]) + ".")
        fingerprint = _fingerprint(product, payload.sku_id, warehouse)
        inventory = [{"warehouse_id": wid, "quantity": payload.quantity if wid == warehouse else quantity}
                     for wid, quantity in _stock(sku).items()]
        answer = _call(ctx, "POST", f"/product/{VERSION}/products/{payload.product_id}/inventory/update",
                       {"skus": [{"id": payload.sku_id, "inventory": inventory}]})
        if isinstance(answer, dict) and answer.get("errors"):
            raise ProviderError("ambiguous", "TikTok Shop listed errors for this update; part of it may have landed.")
        return ProviderResult(payload.sku_id, {"product_id": payload.product_id, "warehouse_id": warehouse,
                                               "quantity": payload.quantity, "previous_quantity": payload.expected_quantity,
                                               "others_fingerprint": fingerprint})

    def lookup(self, ctx: ConnectorContext, payload: SetInventory, idempotency_key: str) -> ProviderResult | None:
        product = _product(ctx, payload.product_id)
        if product is None:
            raise ProviderError("ambiguous", "TikTok Shop no longer shows this product. Check the shop by hand.")
        sku, warehouse, problems = _target(product, payload)
        if problems or sku is None or warehouse is None or _stock(sku).get(warehouse) != payload.quantity:
            return None
        return ProviderResult(payload.sku_id, {"product_id": payload.product_id, "warehouse_id": warehouse,
                                               "quantity": payload.quantity, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: SetInventory, result: ProviderResult) -> Readback:
        product = _product(ctx, payload.product_id)
        if product is None:
            return Readback(found=False, matches=False, mismatches=("product not found",))
        sku, warehouse, problems = _target(product, payload)
        mismatches = list(problems)
        if not problems and sku is not None and _stock(sku).get(warehouse or "") != payload.quantity:
            mismatches.append("quantity")
        expected = result.receipt.get("others_fingerprint")
        if expected and not problems and _fingerprint(product, payload.sku_id, warehouse or "") != expected:
            mismatches.append("other_fields_changed")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "product_id": payload.product_id, "sku_id": payload.sku_id, "warehouse_id": warehouse,
            "quantity": payload.quantity, "other_fields_checked": bool(expected), "simulator": bool(product.get("simulator"))})


register_action(ActionSpec(
    name=SET_INVENTORY, permission="update_inventory", risk_tier="R2", capability="inventory", input_model=SetInventory,
    description="Set one TikTok Shop SKU's quantity in one warehouse, leaving other stock and settings as they are",
    irreversible=False, resources=lambda payload: {"product": payload.product_id, "sku": payload.sku_id}))
register_connector(PROVIDER, SET_INVENTORY, SetInventoryConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It checks the query signature, timestamp and shop cipher as described above,
# then answers the product read and inventory update with the `{code, message, request_id, data}`
# envelope, per-SKU `data.errors`, and the rule that an update lists exactly the SKU's warehouses.
# Its refusal codes (99xxxx) and ids are invented; everything it returns carries `simulator: true`.
# ---------------------------------------------------------------------------------------------


def _envelope(status: int, code: int, message: str, data: Any = None) -> httpx.Response:
    return simulator.json_response(status, {"code": code, "message": message, "request_id": "simulator", "data": data})


class TikTokShopSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        params = dict(request.url.params)
        token = request.headers.get("x-tts-access-token", "")
        expected = sign(request.url.path, params, request.content or b"", simulator_secret(token))
        if params.get("app_key") != SIMULATOR_APP_KEY or not hmac.compare_digest(params.get("sign", ""), expected):
            return _envelope(401, 990001, "simulator_invalid_signature")
        if not params.get("timestamp", "").isdigit() or abs(time.time() - int(params["timestamp"])) > 300:
            return _envelope(401, 990002, "simulator_stale_timestamp")
        if params.get("shop_cipher") != SIMULATOR_CIPHER:
            return _envelope(403, 990003, "simulator_unknown_shop")
        match = re.fullmatch(rf"/product/{VERSION}/products/(\d+)(/inventory/update)?", request.url.path)
        product = state.objects.get(f"product:{match.group(1)}") if match else None
        if product is None:
            return _envelope(404, 990004, "simulator_product_not_found")
        if request.method == "GET" and not match.group(2):
            return _envelope(200, 0, "Success", json.loads(json.dumps(product)))
        if request.method == "POST" and match.group(2):
            return self._update(simulator.body(request), product)
        return _envelope(404, 990004, "simulator_unknown_path")

    @staticmethod
    def _update(body: dict[str, Any], product: dict[str, Any]) -> httpx.Response:
        if product["status"] not in UPDATABLE:
            return _envelope(400, 990005, "simulator_product_status_blocks_update")
        errors, changes = [], []
        for row in body.get("skus") or []:
            sku = _sku(product, str(row.get("id")))
            if sku is None:
                return _envelope(400, 990006, "simulator_sku_not_in_product")
            given = {str(entry.get("warehouse_id")): entry.get("quantity") for entry in row.get("inventory") or []}
            if set(given) != set(_stock(sku)):
                errors.append({"code": 990007, "message": "simulator_all_assigned_warehouses_required",
                               "detail": {"sku_id": sku["id"]}})
                continue
            if any(not isinstance(quantity, int) or not 0 <= quantity <= 99_999 for quantity in given.values()):
                errors.append({"code": 990008, "message": "simulator_quantity_out_of_range", "detail": {"sku_id": sku["id"]}})
                continue
            changes.append((sku, given))
        for sku, given in changes:
            for entry in sku["inventory"]:
                entry["quantity"] = given[entry["warehouse_id"]]
        product["updates"] = product.get("updates", 0) + 1
        return _envelope(200, 0, "Success", {"errors": errors})


def seed_product(tenant_id: str, skus: list[dict[str, Any]], *, status: str = "ACTIVATE") -> str:
    """Add one simulated TikTok Shop product. Each SKU is `{seller_sku, price, stock: {warehouse_id: qty}}`;
    returns the product id, and SKU ids follow it. Tests and demos only."""
    with simulator._LOCK:
        sim = simulator.state(PROVIDER, tenant_id)
        sim.counters["id"] = sim.counters.get("id", 0) + 1
        product_id = f"17290000{sim.counters['id']:06d}"
        rows = []
        for sku in skus:
            sim.counters["id"] += 1
            rows.append({"id": f"17290000{sim.counters['id']:06d}", "seller_sku": sku["seller_sku"],
                         "price": {"currency": "USD", "sale_price": sku["price"]},
                         "inventory": [{"warehouse_id": wid, "quantity": qty} for wid, qty in sku["stock"].items()]})
        sim.objects[f"product:{product_id}"] = {"id": product_id, "status": status, "skus": rows, "simulator": True}
        return product_id


simulator.register(PROVIDER, TikTokShopSimulator)
