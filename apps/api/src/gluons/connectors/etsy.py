"""Etsy: change one listing's stock quantity and nothing else.

Etsy's Open API v3 lives at `https://api.etsy.com/v3/application`. Every request carries the app's
`x-api-key` as `keystring:shared_secret` and the seller's OAuth token as `Bearer <user id>.<token>`.
The inventory endpoints need the `listings_r` and `listings_w` scopes. The connection flow stores
the app key pair and the seller token together in the vault. Etsy has no sandbox, so a connection
is either production or the offline simulator, and a simulator key is refused anywhere else.
Connecting shops other than the developer's own needs Etsy's manual commercial access review.

Etsy has no quantity-only call. `PUT /listings/{id}/inventory` takes the listing's whole set of
products, so Gluons reads the inventory, changes only the quantity of the chosen product's
offerings, and sends everything else back as Etsy returned it: SKUs, property values, prices (as
the decimal Etsy expects on write), enabled flags, readiness states and the `*_on_property` lists.
It drops `product_id`, `offering_id`, `scale_name` and `is_deleted`, which Etsy's tutorial says to
remove before writing.

Before writing, the current quantity must equal `expected_quantity`, so a sale or another tool's
change since the owner looked stops the update rather than being overwritten. When quantity does
not vary by property, the listing has one quantity, and Gluons sets it for every product only if no
SKU was named. Readback checks the new quantity and a fingerprint of everything else taken just
before the write, so any other change shows as a mismatch. Gluons caps quantity at 999.

A real shop connects through the owner's own Etsy app and Etsy's OAuth consent (ADR-059), only
when the deployment switches Etsy on; otherwise this action runs against the offline simulator
below. Facts checked 2026-12-11 against developers.etsy.com (authentication, request standards,
rate limits, listings tutorial) and Etsy's published OpenAPI document (getListingInventory,
updateListingInventory and their schemas).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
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

PROVIDER = "etsy"
SET_QUANTITY = "etsy.listing.set_quantity"
_ON_PROPERTY = ("price_on_property", "quantity_on_property", "sku_on_property", "readiness_state_on_property")


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    sim = credentials.get("api_key")
    if isinstance(sim, str) and sim.startswith(simulator.SIM_PREFIX):
        return {"x-api-key": f"{sim}:simulator", "Authorization": f"Bearer 1.{sim}"}
    token, keystring, secret = (credentials.get(name) for name in ("access_token", "keystring", "shared_secret"))
    if not isinstance(token, str) or not re.fullmatch(r"\d+\.[A-Za-z0-9_\-.~]+", token) \
            or not isinstance(keystring, str) or not keystring or not isinstance(secret, str) or not secret:
        raise ProviderError("auth", "The stored Etsy credentials are incomplete. Reconnect the shop.")
    return {"x-api-key": f"{keystring}:{secret}", "Authorization": f"Bearer {token}"}


ETSY = ProviderAPI(PROVIDER, production="https://api.etsy.com/v3/application", headers=_auth)


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    values = [credentials.get(name) for name in ("api_key", "access_token", "keystring")]
    is_sim = any(isinstance(value, str) and value.startswith(simulator.SIM_PREFIX) for value in values)
    if is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Etsy credentials do not match this connection. Reconnect the shop.")


def _inventory(ctx: ConnectorContext, listing_id: int) -> dict[str, Any] | None:
    _check_key(ctx)
    found = ETSY.call(ctx, "GET", f"/listings/{listing_id}/inventory", allow_404=True)
    return found if isinstance(found, dict) and isinstance(found.get("products"), list) else None


def _live(rows: Any) -> list[dict[str, Any]]:
    return [row for row in rows or [] if isinstance(row, dict) and not row.get("is_deleted")]


def _price(money: Any) -> Decimal:
    try:
        amount, divisor = Decimal(int(money["amount"])), Decimal(int(money["divisor"]))
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ProviderError("permanent", "Etsy returned a price Gluons could not read.") from exc
    if divisor <= 0:
        raise ProviderError("permanent", "Etsy returned a price Gluons could not read.")
    return amount / divisor


class SetQuantity(BaseModel):
    """Set the stock quantity of one product (by SKU) or of the whole listing, and change nothing else."""

    model_config = ConfigDict(extra="forbid")
    listing_id: int = Field(ge=1)
    sku: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\r\n]+$",
                            description="Required when quantity varies by variation; omit for a listing-wide quantity")
    quantity: int = Field(ge=0, le=999)
    expected_quantity: int = Field(ge=0, le=999, description="The quantity the owner saw; the update stops if it changed")


def _targets(inventory: dict[str, Any], payload: SetQuantity) -> tuple[list[int], list[str]]:
    """Indexes of the products whose quantity changes, and any reason not to change them."""
    products = _live(inventory.get("products"))
    per_variation = bool(inventory.get("quantity_on_property")) and len(products) > 1
    if payload.sku is None:
        return ([], ["sku_required"]) if per_variation else (list(range(len(products))), [])
    if not per_variation and len(products) > 1:
        return [], ["quantity_is_listing_wide"]
    hits = [index for index, product in enumerate(products) if product.get("sku") == payload.sku]
    if len(hits) != 1:
        return [], ["sku_not_found" if not hits else "sku_ambiguous"]
    return hits, []


def _current(inventory: dict[str, Any], targets: list[int]) -> set[int]:
    products = _live(inventory.get("products"))
    return {int(offering.get("quantity") or 0) for index in targets for offering in _live(products[index].get("offerings"))}


def _fingerprint(inventory: dict[str, Any], targets: list[int]) -> str:
    """Everything Gluons must leave alone: products, properties, prices, flags and the target's
    place, with the target's quantity left out."""
    products = []
    for index, product in enumerate(_live(inventory.get("products"))):
        products.append({
            "sku": product.get("sku"),
            "properties": sorted((value.get("property_id"), tuple(value.get("value_ids") or []), tuple(value.get("values") or []))
                                 for value in product.get("property_values") or [] if isinstance(value, dict)),
            "offerings": [(str(_price(offering.get("price"))), None if index in targets else offering.get("quantity"),
                           offering.get("is_enabled"), offering.get("readiness_state_id"))
                          for offering in _live(product.get("offerings"))]})
    shape = {"products": products, **{name: sorted(inventory.get(name) or []) for name in _ON_PROPERTY}}
    return sha256_hex(json.dumps(shape, sort_keys=True, default=str))


def _write_body(inventory: dict[str, Any], targets: list[int], quantity: int) -> dict[str, Any]:
    products = []
    for index, product in enumerate(_live(inventory.get("products"))):
        products.append({
            "sku": product.get("sku"),
            "property_values": [{key: value.get(key) for key in ("property_id", "property_name", "scale_id", "value_ids", "values")}
                                for value in product.get("property_values") or [] if isinstance(value, dict)],
            "offerings": [{"price": float(_price(offering.get("price"))),
                           "quantity": quantity if index in targets else offering.get("quantity"),
                           "is_enabled": offering.get("is_enabled"), "readiness_state_id": offering.get("readiness_state_id")}
                          for offering in _live(product.get("offerings"))]})
    return {"products": products, **{name: list(inventory.get(name) or []) for name in _ON_PROPERTY}}


class SetQuantityConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return ETSY.client(ctx)

    def _check(self, ctx: ConnectorContext, payload: SetQuantity) -> tuple[dict[str, Any], list[int], dict[str, Any]]:
        inventory = _inventory(ctx, payload.listing_id)
        if inventory is None:
            raise ProviderError("permanent", "Etsy has no such listing, or this shop cannot edit it.")
        targets, problems = _targets(inventory, payload)
        current = _current(inventory, targets)
        if targets and current != {payload.expected_quantity}:
            problems.append("quantity_changed")
        return inventory, targets, {"products": len(_live(inventory.get("products"))), "changing_products": len(targets),
                                    "current_quantities": sorted(current), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: SetQuantity) -> dict:
        return {"would_set_quantity": payload.quantity, "listing_id": payload.listing_id, "sku": payload.sku,
                "check": self._check(ctx, payload)[2],
                "notice": "Only the quantity changes. Prices, SKUs and variations are sent back exactly as Etsy holds them."}

    def execute(self, ctx: ConnectorContext, payload: SetQuantity, idempotency_key: str) -> ProviderResult:
        inventory, targets, check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Etsy update refused before sending: " + ", ".join(check["problems"]) + ".")
        fingerprint = _fingerprint(inventory, targets)
        ETSY.call(ctx, "PUT", f"/listings/{payload.listing_id}/inventory", json=_write_body(inventory, targets, payload.quantity))
        return ProviderResult(str(payload.listing_id), {"sku": payload.sku, "quantity": payload.quantity,
                                                        "previous_quantity": payload.expected_quantity,
                                                        "others_fingerprint": fingerprint})

    def lookup(self, ctx: ConnectorContext, payload: SetQuantity, idempotency_key: str) -> ProviderResult | None:
        inventory = _inventory(ctx, payload.listing_id)
        if inventory is None:
            raise ProviderError("ambiguous", "Etsy no longer shows this listing. Check the shop by hand.")
        targets, problems = _targets(inventory, payload)
        if problems or _current(inventory, targets) != {payload.quantity}:
            return None
        return ProviderResult(str(payload.listing_id), {"sku": payload.sku, "quantity": payload.quantity,
                                                        "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: SetQuantity, result: ProviderResult) -> Readback:
        inventory = _inventory(ctx, payload.listing_id)
        if inventory is None:
            return Readback(found=False, matches=False, mismatches=("listing not found",))
        targets, problems = _targets(inventory, payload)
        mismatches = list(problems)
        if not problems and _current(inventory, targets) != {payload.quantity}:
            mismatches.append("quantity")
        expected = result.receipt.get("others_fingerprint")
        if expected and not problems and _fingerprint(inventory, targets) != expected:
            mismatches.append("other_fields_changed")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "listing_id": payload.listing_id, "sku": payload.sku, "quantity": payload.quantity,
            "other_fields_checked": bool(expected), "simulator": bool(inventory.get("simulator"))})


register_action(ActionSpec(
    name=SET_QUANTITY, permission="update_inventory", risk_tier="R2", capability="inventory", input_model=SetQuantity,
    description="Set one Etsy listing's stock quantity, leaving prices, SKUs and variations as they are",
    required_scopes={PROVIDER: ("listings_r", "listings_w")}, irreversible=False,
    resources=lambda payload: {"listing": payload.listing_id, "sku": payload.sku}))
register_connector(PROVIDER, SET_QUANTITY, SetQuantityConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers GET and PUT `/v3/application/listings/{id}/inventory` with the
# schema in Etsy's OpenAPI document: prices as `{amount, divisor, currency_code}` on read and a
# decimal on write, `readiness_state_id` required on every written offering, the `*_on_property`
# lists, and a write that replaces the whole product set and issues new product and offering ids.
# It refuses an `x-api-key` without the `:shared_secret` part, and a write that still carries
# `product_id`, `offering_id` or `is_deleted`. Listing ids start at 930000001; everything it
# returns carries `simulator: true`.
# ---------------------------------------------------------------------------------------------


def _etsy_error(status: int, message: str) -> httpx.Response:
    return simulator.json_response(status, {"error": message})


class EtsySimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if ":" not in request.headers.get("x-api-key", ""):
            return _etsy_error(403, "x-api-key must be keystring:shared_secret")
        match = re.fullmatch(r"/v3/application/listings/(\d+)/inventory", request.url.path)
        listing = state.objects.get(f"listing:{match.group(1)}") if match else None
        if listing is None:
            return _etsy_error(404, "Listing not found")
        if request.method == "GET":
            return simulator.json_response(200, {**listing["inventory"], "simulator": True})
        if request.method == "PUT":
            return self._write(simulator.body(request), listing, state)
        return _etsy_error(405, "Method not allowed")

    @staticmethod
    def _write(body: dict[str, Any], listing: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        products = body.get("products")
        if not isinstance(products, list) or not products:
            return _etsy_error(400, "products is required")
        written = []
        for product in products:
            if not isinstance(product, dict) or {"product_id", "is_deleted"} & product.keys() or "offerings" not in product:
                return _etsy_error(400, "Invalid product")
            offerings = []
            for offering in product["offerings"]:
                if not isinstance(offering, dict) or "offering_id" in offering or "is_deleted" in offering \
                        or any(name not in offering for name in ("price", "quantity", "is_enabled", "readiness_state_id")):
                    return _etsy_error(400, "Invalid offering")
                state.counters["offering"] = state.counters.get("offering", 0) + 1
                price = Decimal(str(offering["price"]))
                offerings.append({"offering_id": state.counters["offering"], "quantity": int(offering["quantity"]),
                                  "is_enabled": bool(offering["is_enabled"]), "is_deleted": False,
                                  "readiness_state_id": offering["readiness_state_id"],
                                  "price": {"amount": int(price * 100), "divisor": 100,
                                            "currency_code": listing["currency"]}})
            state.counters["product"] = state.counters.get("product", 0) + 1
            written.append({"product_id": state.counters["product"], "sku": product.get("sku"), "is_deleted": False,
                            "property_values": [{**value, "scale_name": None} for value in product.get("property_values") or []],
                            "offerings": offerings})
        listing["inventory"] = {"products": written, **{name: list(body.get(name) or []) for name in _ON_PROPERTY}}
        listing["writes"] = listing.get("writes", 0) + 1
        return simulator.json_response(200, {**listing["inventory"], "simulator": True})


def seed_listing(tenant_id: str, variants: list[dict[str, Any]], *, quantity_on_property: list[int] | None = None,
                 currency: str = "USD") -> int:
    """Add one simulated Etsy listing. Each variant is `{sku, price, quantity, size?}`; a `size`
    becomes property 100 ("Size"). Tests and demos only."""
    with simulator._LOCK:
        sim = simulator.state(PROVIDER, tenant_id)
        sim.counters["listing"] = sim.counters.get("listing", 0) + 1
        listing_id = 930_000_000 + sim.counters["listing"]
        products = []
        for variant in variants:
            sim.counters["product"] = sim.counters.get("product", 0) + 1
            sim.counters["offering"] = sim.counters.get("offering", 0) + 1
            price = Decimal(variant["price"])
            size = variant.get("size")
            products.append({"product_id": sim.counters["product"], "sku": variant["sku"], "is_deleted": False,
                             "property_values": [{"property_id": 100, "property_name": "Size", "scale_id": None,
                                                  "scale_name": None, "value_ids": [len(products) + 1], "values": [size]}]
                             if size else [],
                             "offerings": [{"offering_id": sim.counters["offering"], "quantity": variant["quantity"],
                                            "is_enabled": True, "is_deleted": False, "readiness_state_id": 7001,
                                            "price": {"amount": int(price * 100), "divisor": 100, "currency_code": currency}}]})
        has_sizes = any(variant.get("size") for variant in variants)
        sim.objects[f"listing:{listing_id}"] = {"currency": currency, "inventory": {
            "products": products, "price_on_property": [100] if has_sizes else [],
            "quantity_on_property": quantity_on_property if quantity_on_property is not None else ([100] if has_sizes else []),
            "sku_on_property": [100] if has_sizes else [], "readiness_state_on_property": []}}
        return listing_id


simulator.register(PROVIDER, EtsySimulator)
