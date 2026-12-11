"""Printify orders: place one order for existing products, then send it to production.

Printify's API lives at `https://api.printify.com/v1`. Personal access tokens and OAuth tokens both
authenticate as Bearer, and every request must carry a `User-Agent`. Printify has no sandbox, so a
connection is either production or the offline simulator, and a simulator token is refused
anywhere else.

Placing an order is treated as a purchase (R3): by default a new Printify store approves orders
automatically after 24 hours and charges for them then, without any further call. The order's
`external_id` is a hash of the gateway key; Printify refuses a second order with the same
external_id (409, code 8503) and reports it back as `metadata.shop_order_id`, so a lookup after a
lost response lists orders by that id instead of placing another. Printify prices the order after it
exists, so readback fails, and the owner is told, if the cost exceeds the approved amount.

Sending an order to production is a separate R3 approval for stores that approve orders by hand. It
is sent only when the order is still waiting and its cost is within the approved amount. Readback
proves the order's state at Printify, never that a charge settled or that anything shipped. Printify
order totals carry no currency field; they are taken to be in the approved currency, which the owner
confirms when connecting the store.

Real Printify shops cannot be connected yet, so these actions run only against the offline simulator
below. Facts checked 2026-12-11 against developers.printify.com (authentication, orders: create, list,
get, send to production, cancel; errors and rate limits).
"""
from __future__ import annotations

import re
from collections import Counter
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

PROVIDER = "printify"
CREATE = "printify.order.create"
SEND = "printify.order.send_to_production"
USER_AGENT = "Gluons/1.0"
WAITING = ("pending", "on-hold")
IN_PRODUCTION = ("sending-to-production", "in-production", "partially-fulfilled", "fulfilled")
_ORDER_ID = re.compile(r"^[0-9a-f]{24}$")
_LINE = r"^[^\r\n]+$"

PRINTIFY = ProviderAPI(PROVIDER, production="https://api.printify.com", static_headers=(("User-Agent", USER_AGENT),))


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:32]


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("access_token") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Printify token does not match this connection. Reconnect the shop.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return PRINTIFY.call(ctx, method, path, **kwargs)


def _order(ctx: ConnectorContext, shop_id: int, order_id: str) -> dict[str, Any] | None:
    if not _ORDER_ID.fullmatch(order_id):
        raise ProviderError("permanent", "Printify order identity is invalid.")
    order = _call(ctx, "GET", f"/v1/shops/{shop_id}/orders/{order_id}.json", allow_404=True)
    return order if isinstance(order, dict) and order.get("id") == order_id else None


def _cost_minor(order: dict[str, Any]) -> int | None:
    parts = [order.get(name) for name in ("total_price", "total_shipping", "total_tax")]
    if any(isinstance(part, bool) or not isinstance(part, int) or part < 0 for part in parts):
        return None
    return sum(parts)


class _PrintifyConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return PRINTIFY.client(ctx)


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = Field(min_length=1, max_length=100, pattern=_LINE)
    last_name: str = Field(min_length=1, max_length=100, pattern=_LINE)
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str | None = Field(default=None, max_length=40, pattern=r"^[0-9+()\- ]+$")
    country: str = Field(pattern=r"^[A-Z]{2}$")
    region: str | None = Field(default=None, max_length=100, pattern=_LINE)
    address1: str = Field(min_length=1, max_length=200, pattern=_LINE)
    address2: str | None = Field(default=None, max_length=200, pattern=_LINE)
    city: str = Field(min_length=1, max_length=100, pattern=_LINE)
    zip: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9 \-]+$")


class LineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    variant_id: int = Field(ge=1)
    quantity: int = Field(ge=1, le=1000)


def _counts(rows: list[Any]) -> Counter:
    counts: Counter = Counter()
    for row in rows:
        data = row.model_dump() if isinstance(row, BaseModel) else row
        counts[(str(data.get("product_id")), int(data.get("variant_id") or 0))] += int(data.get("quantity") or 0)
    return counts


class PlaceOrder(BaseModel):
    """One order for products already in the Printify shop. `max_cost_minor` covers items, shipping and tax."""

    model_config = ConfigDict(extra="forbid")
    shop_id: int = Field(ge=1)
    line_items: list[LineItem] = Field(min_length=1, max_length=100)
    address_to: Address
    shipping_method: int = Field(default=1, ge=1, le=4, description="1 standard, 2 priority, 3 express, 4 economy")
    max_cost_minor: int = Field(ge=1, le=10_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


class PlaceOrderConnector(_PrintifyConnector):
    def prepare(self, ctx: ConnectorContext, payload: PlaceOrder) -> dict:
        _check_key(ctx)
        return {"would_place": "Printify order", "shop_id": payload.shop_id, "line_items": len(payload.line_items),
                "ship_to_country": payload.address_to.country, "max_cost_minor": payload.max_cost_minor,
                "currency": payload.currency, "customer_notified_by_printify": False,
                "notice": "Printify charges for an order when it goes to production. A store with automatic approval "
                          "sends it there after 24 hours unless you cancel it in Printify."}

    def execute(self, ctx: ConnectorContext, payload: PlaceOrder, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        body = {"external_id": marker, "label": payload.reference, "line_items": [item.model_dump() for item in payload.line_items],
                "shipping_method": payload.shipping_method, "send_shipping_notification": False,
                "address_to": payload.address_to.model_dump(exclude_none=True)}
        created = _call(ctx, "POST", f"/v1/shops/{payload.shop_id}/orders.json", json=body) or {}
        order_id = str(created.get("id", ""))
        if not _ORDER_ID.fullmatch(order_id):
            raise ProviderError("ambiguous", "Printify did not confirm an order id.")
        return ProviderResult(order_id, {"gluons_key": marker, "shop_id": payload.shop_id})

    def lookup(self, ctx: ConnectorContext, payload: PlaceOrder, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        listing = _call(ctx, "GET", f"/v1/shops/{payload.shop_id}/orders.json", params={"external_id": marker, "limit": 10}) or {}
        rows = [row for row in listing.get("data") or [] if isinstance(row, dict)
                and (row.get("metadata") or {}).get("shop_order_id") == marker]
        if len(rows) > 1:
            raise ProviderError("ambiguous", "Printify holds more than one order for this attempt. Reconcile it by hand.")
        if not rows:
            return None
        if not _ORDER_ID.fullmatch(str(rows[0].get("id", ""))):
            raise ProviderError("ambiguous", "Printify listed the order without a valid id.")
        return ProviderResult(rows[0]["id"], {"gluons_key": marker, "shop_id": payload.shop_id, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: PlaceOrder, result: ProviderResult) -> Readback:
        order = _order(ctx, payload.shop_id, result.provider_object_id or "")
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        if order.get("status") == "cost-calculation":
            raise ProviderError("retryable", "Printify is still pricing the order.")
        cost = _cost_minor(order)
        mismatches = []
        if (order.get("metadata") or {}).get("shop_order_id") != result.receipt.get("gluons_key"):
            mismatches.append("external_id")
        if _counts(order.get("line_items") or []) != _counts(payload.line_items):
            mismatches.append("line_items")
        if (order.get("address_to") or {}).get("country") != payload.address_to.country:
            mismatches.append("address")
        if order.get("status") in ("canceled", "has-issues", "unfulfillable", "payment-not-received"):
            mismatches.append("status")
        if cost is None or cost > payload.max_cost_minor:
            mismatches.append("cost_exceeds_approved")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": order.get("id"), "status": order.get("status"), "cost_minor": cost, "currency_assumed": payload.currency,
            "sent_to_production": bool(order.get("sent_to_production_at")), "charge_verified": False})


class SendToProduction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_id: int = Field(ge=1)
    order_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    max_cost_minor: int = Field(ge=1, le=10_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")


class SendToProductionConnector(_PrintifyConnector):
    def _check(self, ctx: ConnectorContext, payload: SendToProduction) -> dict[str, Any]:
        order = _order(ctx, payload.shop_id, payload.order_id)
        if not order:
            raise ProviderError("permanent", "Printify has no such order in this shop.")
        cost = _cost_minor(order)
        problems = []
        if order.get("status") not in WAITING:
            problems.append("order_not_waiting_for_approval")
        if cost is None or order.get("status") == "cost-calculation":
            problems.append("cost_not_calculated")
        elif cost > payload.max_cost_minor:
            problems.append("cost_exceeds_approved")
        return {"status": order.get("status"), "cost_minor": cost, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: SendToProduction) -> dict:
        return {"would_send_to_production": payload.order_id, "order": self._check(ctx, payload),
                "notice": "Printify charges for the order and starts production. It cannot be cancelled after that."}

    def execute(self, ctx: ConnectorContext, payload: SendToProduction, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Printify send to production refused before sending: " + ", ".join(check["problems"]) + ".")
        sent = _call(ctx, "POST", f"/v1/shops/{payload.shop_id}/orders/{payload.order_id}/send_to_production.json") or {}
        if sent.get("id") != payload.order_id:
            raise ProviderError("ambiguous", "Printify did not confirm the order it sent to production.")
        return ProviderResult(payload.order_id, {"cost_minor": check["cost_minor"], "charge_verified": False})

    def lookup(self, ctx: ConnectorContext, payload: SendToProduction, idempotency_key: str) -> ProviderResult | None:
        order = _order(ctx, payload.shop_id, payload.order_id)
        if not order:
            raise ProviderError("ambiguous", "Printify no longer shows this order. Reconcile it by hand.")
        if order.get("status") in WAITING:
            return None
        return ProviderResult(payload.order_id, {"cost_minor": _cost_minor(order), "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: SendToProduction, result: ProviderResult) -> Readback:
        order = _order(ctx, payload.shop_id, payload.order_id)
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        cost = _cost_minor(order)
        mismatches = []
        if order.get("status") not in IN_PRODUCTION:
            mismatches.append("status")
        if cost is None or cost > payload.max_cost_minor:
            mismatches.append("cost_exceeds_approved")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": order.get("id"), "status": order.get("status"), "cost_minor": cost, "currency_assumed": payload.currency,
            "sent_to_production": order.get("status") in IN_PRODUCTION, "charge_verified": False,
            "shipped": order.get("status") in ("partially-fulfilled", "fulfilled")})


register_action(ActionSpec(
    name=CREATE, permission="create_order", risk_tier="R3", capability="fulfillment", input_model=PlaceOrder,
    description="Place one Printify order for products already in the shop, up to an approved cost",
    required_scopes={PROVIDER: ("orders.read", "orders.write")}, irreversible=True,
    resources=lambda payload: {"shop": payload.shop_id, "reference": payload.reference},
    amount_minor=lambda payload: payload.max_cost_minor))
register_connector(PROVIDER, CREATE, PlaceOrderConnector())
register_action(ActionSpec(
    name=SEND, permission="submit_order", risk_tier="R3", capability="fulfillment", input_model=SendToProduction,
    description="Send one waiting Printify order to production, charging at most the approved cost",
    required_scopes={PROVIDER: ("orders.read", "orders.write")}, irreversible=True,
    resources=lambda payload: {"shop": payload.shop_id, "order": payload.order_id},
    amount_minor=lambda payload: payload.max_cost_minor))
register_connector(PROVIDER, SEND, SendToProductionConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Printify's shapes: the `{id}` create reply,
# the paginated order list, `metadata.shop_order_id`, and the `{status, code, message, errors}`
# error body, including 409 with code 8503 for a reused external_id. It prices orders from seeded
# variant costs plus a flat shipping charge and puts new orders on hold, as a shop with manual
# approval would. Codes Printify does not document start with `simulator_`. Order ids are hex but
# begin with `5151` and every order carries `simulator: true`.
# ---------------------------------------------------------------------------------------------

SIM_SHIPPING_MINOR = 450


def _error(status: int, code: int | str, reason: str) -> httpx.Response:
    return simulator.json_response(status, {"status": "error", "code": code, "message": reason,
                                            "errors": {"reason": reason, "code": code}})


class PrintifySimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        # Printify requires every client to name itself; a library's default agent does not count.
        agent = request.headers.get("user-agent", "").strip()
        if not agent or agent.startswith("python-httpx/"):
            return _error(400, "simulator_user_agent_required", "User-Agent header is required.")
        match = re.fullmatch(r"/v1/shops/(\d+)/orders(?:/([0-9a-f]{24}))?(/send_to_production)?\.json", request.url.path)
        if not match:
            return _error(404, "simulator_not_found", "Not found.")
        shop_id, order_id, send = int(match.group(1)), match.group(2), match.group(3)
        if f"shop:{shop_id}" not in state.objects:
            return _error(404, "simulator_shop_not_found", "Shop not found.")
        if request.method == "POST" and not order_id:
            return self._create(shop_id, simulator.body(request), state)
        if request.method == "POST" and order_id and send:
            return self._send(shop_id, order_id, state)
        if request.method == "GET" and order_id and not send:
            order = state.objects.get(f"order:{order_id}")
            if order is None or order["shop_id"] != shop_id:
                return _error(404, "simulator_order_not_found", "Order not found.")
            return simulator.json_response(200, order)
        if request.method == "GET" and not order_id:
            return self._list(shop_id, request.url.params, state)
        return _error(405, "simulator_method_not_allowed", "Method not allowed.")

    def _create(self, shop_id: int, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        external_id = body.get("external_id")
        existing = [row for key, row in state.objects.items() if key.startswith("order:")
                    and row["shop_id"] == shop_id and external_id and row["metadata"]["shop_order_id"] == external_id]
        if existing:
            return simulator.json_response(409, {"status": "error", "code": 8503,
                                                 "message": "Order already exists for the given external_id.",
                                                 "errors": {"reason": "Order already exists for the given external_id.", "code": 8503},
                                                 "id": existing[0]["id"], "external_id": external_id})
        address = body.get("address_to") or {}
        if any(not address.get(name) for name in ("first_name", "last_name", "country", "address1", "city", "zip")):
            return _error(400, 8103, "Validation failed.")
        line_items, total = [], 0
        for row in body.get("line_items") or []:
            variant = state.objects.get(f"variant:{row.get('product_id')}:{row.get('variant_id')}")
            quantity = row.get("quantity")
            if variant is None or not isinstance(quantity, int) or quantity < 1:
                return _error(400, 8103, "Validation failed.")
            line_items.append({"product_id": row["product_id"], "variant_id": row["variant_id"], "quantity": quantity,
                               "cost": variant["cost"], "shipping_cost": 0, "status": "on-hold", "metadata": {}})
            total += variant["cost"] * quantity
        if not line_items or body.get("shipping_method", 1) not in (1, 2, 3, 4):
            return _error(400, 8103, "Validation failed.")
        state.counters["order"] = state.counters.get("order", 0) + 1
        order_id = f"5151{state.counters['order']:020x}"
        state.objects[f"order:{order_id}"] = {
            "id": order_id, "shop_id": shop_id, "address_to": address, "line_items": line_items,
            "metadata": {"order_type": "api", "shop_order_id": external_id, "shop_order_label": body.get("label")},
            "total_price": total, "total_shipping": SIM_SHIPPING_MINOR, "total_tax": 0, "status": "on-hold",
            "shipping_method": body.get("shipping_method", 1), "shipments": [], "created_at": state.counters["order"],
            "sent_to_production_at": None, "fulfilled_at": None, "simulator": True}
        return simulator.json_response(200, {"id": order_id})

    def _send(self, shop_id: int, order_id: str, state: simulator.SimState) -> httpx.Response:
        order = state.objects.get(f"order:{order_id}")
        if order is None or order["shop_id"] != shop_id:
            return _error(404, "simulator_order_not_found", "Order not found.")
        if order["status"] not in WAITING:
            return _error(400, "simulator_order_not_waiting", "Order is not waiting for approval.")
        order["status"] = "sending-to-production"
        order["sent_to_production_at"] = state.counters.get("order", 0)
        return simulator.json_response(202, {"id": order_id})

    @staticmethod
    def _list(shop_id: int, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        limit, page = int(params.get("limit", 10)), int(params.get("page", 1))
        if not 1 <= limit <= 50 or page < 1:
            return _error(400, 8103, "Validation failed.")
        rows = [row for key, row in state.objects.items() if key.startswith("order:") and row["shop_id"] == shop_id]
        if params.get("external_id"):
            rows = [row for row in rows if row["metadata"]["shop_order_id"] == params["external_id"]]
        if params.get("status"):
            rows = [row for row in rows if row["status"] == params["status"]]
        chunk = rows[(page - 1) * limit: page * limit]
        last = max(1, -(-len(rows) // limit))
        return simulator.json_response(200, {"current_page": page, "data": chunk, "last_page": last, "per_page": limit,
                                             "total": len(rows), "next_page_url": None if page >= last else f"?page={page + 1}"})


def seed_product(tenant_id: str, *, shop_id: int, product_id: str, variants: dict[int, int]) -> None:
    """Put one product with variant costs (minor units) into a simulated Printify shop. Tests and demos only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        state.objects[f"shop:{shop_id}"] = {"id": shop_id}
        for variant_id, cost in variants.items():
            state.objects[f"variant:{product_id}:{variant_id}"] = {"cost": cost}


simulator.register(PROVIDER, PrintifySimulator)
