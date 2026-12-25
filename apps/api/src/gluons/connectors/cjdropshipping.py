"""CJdropshipping: save an unpaid supplier order after checking stock and freight, then pay it.

CJ's API 2.0 lives at `https://developers.cjdropshipping.com/api2.0/v1`. Every request carries an
access token in `CJ-Access-Token`. The vault holds the owner's CJ API key, and each step exchanges
it for a token with `POST /authentication/getAccessToken`; the token exists only for that step. CJ
allows one exchange per second and returns the same token for 24 hours, so this costs no extra
quota. CJ has no separate sandbox host, so a connection is either production or the offline
simulator, and a simulator key is refused anywhere else.

CJ answers most refusals as HTTP 200 with its own `code` (200 is success), so Gluons reads that
envelope rather than the HTTP status. Auth codes ask the owner to reconnect, rate-limit and
quota codes are retried, and anything else is a refusal.

Creating an order (R1) uses `createOrderV2` with `payType` 3, "create only", so CJ neither charges
the balance nor opens a payment page. Before sending, Gluons reads CJ's freight quote for the route
and the variant stock in the ship-from country, and refuses if the chosen carrier is not offered or
stock is short. The `orderNumber` is a hash of the gateway key, and CJ refuses a repeated number
(1603003). So after a lost response Gluons reads the order by that number rather than create a
second one.

Paying (R3) takes the order total from CJ's balance with `POST /shopping/pay/payBalance`, the call
CJ documents for paying one order by id. Gluons sends it only for an unpaid order whose CJ total is
within the approved amount and whose balance covers it. CJ reports amounts in USD, so the approval
must be in USD. Readback proves that CJ marks the order paid, never that it shipped or arrived.

Real CJ accounts cannot be connected yet, so these actions run only against the offline simulator
below. Facts checked 2026-12-11 against developers.cjdropshipping.com (API 2.0: authentication,
rate limits, response envelope and error codes, product stock, freight, create order V2, pay
balance, order detail).
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from decimal import Decimal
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
from gluons.providers.money import from_minor, to_minor

PROVIDER = "cjdropshipping"
CREATE = "cjdropshipping.order.create"
PAY = "cjdropshipping.order.pay"
BASE = "https://developers.cjdropshipping.com/api2.0/v1"
# CJ order states before and after payment. PENDING and PROCESSING are sub-states of UNSHIPPED.
UNPAID = ("CREATED", "IN_CART", "UNPAID")
PAID = ("UNSHIPPED", "PENDING", "PROCESSING", "SHIPPED", "DELIVERED")
_AUTH_CODES = frozenset({1600001, 1600002, 1600003, 1600004, 1600005, 1600008, 1600014, 1601000})
_BUSY_CODES = frozenset({1600200, 1600201, 16900500})
DUPLICATE_ORDER = 1603003
ORDER_NOT_FOUND = 1603100
_LINE = r"^[^\r\n]+$"
_ID = r"^[A-Za-z0-9_\-]{1,64}$"


def _token(credentials: dict[str, Any]) -> dict[str, str]:
    token = credentials.get("access_token")
    if not isinstance(token, str) or not token:
        raise ProviderError("auth", "CJ did not issue an access token. Reconnect the account.")
    return {"CJ-Access-Token": token}


CJ = ProviderAPI(PROVIDER, production=BASE, headers=_token)
# The token exchange itself carries no token header.
_EXCHANGE = ProviderAPI(PROVIDER, production=BASE, headers=lambda credentials: {})


def _data(body: Any, *, missing: tuple[int, ...] = ()) -> Any:
    """CJ's envelope: `code` 200 and `result` true mean success; other codes are refusals."""
    if not isinstance(body, dict) or not isinstance(body.get("code"), int):
        raise ProviderError("ambiguous", "CJ returned a reply Gluons could not read.")
    code = body["code"]
    if code == 200 and body.get("result") is not False:
        return body.get("data")
    if code in missing:
        return None
    if code in _AUTH_CODES:
        raise ProviderError("auth", f"CJ rejected the stored API key or token ({code}). Reconnect the account.")
    if code in _BUSY_CODES:
        raise ProviderError("retryable", f"CJ is limiting requests for this account ({code}).")
    if code == DUPLICATE_ORDER:
        # The order number is already used, so an earlier attempt created the order.
        raise ProviderError("ambiguous", "CJ already has an order with this number.")
    raise ProviderError("permanent", f"CJ refused the request ({code}).")


def _session(ctx: ConnectorContext) -> ConnectorContext:
    """A context whose credentials are a CJ access token, held only for this step."""
    key = ctx.credentials().get("api_key")
    is_sim = isinstance(key, str) and key.startswith(simulator.SIM_PREFIX)
    if not isinstance(key, str) or not key or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored CJ API key does not match this connection. Reconnect the account.")
    if is_sim:
        # The simulator accepts its own credential as the token; it has no exchange endpoint.
        return dataclasses.replace(ctx, credentials=lambda: {"access_token": key})
    issued = _data(_EXCHANGE.call(ctx, "POST", "/authentication/getAccessToken", json={"apiKey": key}, read_only=True))
    token = issued.get("accessToken") if isinstance(issued, dict) else None
    if not isinstance(token, str) or not token:
        raise ProviderError("auth", "CJ did not issue an access token for the stored API key. Reconnect the account.")
    return dataclasses.replace(ctx, credentials=lambda: {"access_token": token})


def _call(session: ConnectorContext, method: str, path: str, *, missing: tuple[int, ...] = (), **kwargs: Any) -> Any:
    return _data(CJ.call(session, method, path, **kwargs), missing=missing)


def _marker(idempotency_key: str) -> str:
    """CJ's `orderNumber` is at most 50 characters and must be unique in the account."""
    return "gluons-" + sha256_hex(idempotency_key)[:40]


def _order(session: ConnectorContext, ref: str) -> dict[str, Any] | None:
    """Reads by CJ order id or by Gluons' order number; CJ accepts either."""
    found = _call(session, "GET", "/shopping/order/getOrderDetail", params={"orderId": ref}, missing=(ORDER_NOT_FOUND,))
    return found if isinstance(found, dict) and ref in (found.get("orderId"), found.get("orderNum")) else None


def _usd(value: Any) -> int | None:
    return to_minor(value, "USD")


def _summary(order: dict[str, Any]) -> dict[str, Any]:
    return {"order_id": order.get("orderId"), "order_number": order.get("orderNum"), "status": order.get("orderStatus"),
            "currency": order.get("currency") or "USD", "total_minor": _usd(order.get("orderAmount")),
            "product_minor": _usd(order.get("productAmount")), "postage_minor": _usd(order.get("postageAmount")),
            "logistic_name": order.get("logisticName")}


class _CJConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return CJ.client(ctx)


class Product(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vid: str = Field(pattern=_ID, description="CJ variant id")
    quantity: int = Field(ge=1, le=1000)


class ShippingAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_name: str = Field(min_length=1, max_length=200, pattern=_LINE)
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    country: str = Field(min_length=1, max_length=100, pattern=_LINE)
    province: str = Field(min_length=1, max_length=100, pattern=_LINE)
    city: str = Field(min_length=1, max_length=100, pattern=_LINE)
    address: str = Field(min_length=1, max_length=200, pattern=_LINE)
    address2: str | None = Field(default=None, max_length=200, pattern=_LINE)
    zip: str | None = Field(default=None, max_length=20, pattern=r"^[A-Za-z0-9 \-]+$")
    phone: str | None = Field(default=None, max_length=40, pattern=r"^[0-9+()\- ]+$")


class CreateOrder(BaseModel):
    """An unpaid CJ order for variants CJ stocks, shipped by a carrier CJ quotes for the route."""

    model_config = ConfigDict(extra="forbid")
    products: list[Product] = Field(min_length=1, max_length=50)
    shipping: ShippingAddress
    logistic_name: str = Field(min_length=1, max_length=100, pattern=_LINE, description="A carrier from CJ's freight quote")
    from_country_code: str = Field(default="CN", pattern=r"^[A-Z]{2}$", description="Warehouse country to ship from")
    reference: str | None = Field(default=None, max_length=200, pattern=_LINE)


def _quantities(products: list[Product]) -> Counter:
    counts: Counter = Counter()
    for product in products:
        counts[product.vid] += product.quantity
    return counts


class CreateOrderConnector(_CJConnector):
    def _check(self, session: ConnectorContext, payload: CreateOrder) -> dict[str, Any]:
        wanted = _quantities(payload.products)
        stock: dict[str, int] = {}
        for vid in wanted:
            rows = _call(session, "GET", "/product/stock/queryByVid", params={"vid": vid}) or []
            stock[vid] = sum(int(row.get("totalInventoryNum") or 0) for row in rows
                             if isinstance(row, dict) and row.get("countryCode") == payload.from_country_code)
        quote = _call(session, "POST", "/logistic/freightCalculate", read_only=True, json={
            "startCountryCode": payload.from_country_code, "endCountryCode": payload.shipping.country_code,
            "products": [{"quantity": qty, "vid": vid} for vid, qty in wanted.items()]}) or []
        options = [{"logistic_name": row.get("logisticName"), "postage_minor": _usd(row.get("logisticPrice")),
                    "aging_days": row.get("logisticAging")} for row in quote if isinstance(row, dict)]
        problems = [f"insufficient_stock:{vid}" for vid, qty in wanted.items() if stock[vid] < qty]
        if not any(option["logistic_name"] == payload.logistic_name for option in options):
            problems.append("logistic_not_offered")
        return {"stock": stock, "freight_options_usd": options, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: CreateOrder) -> dict:
        return {"would_create_unpaid_order": True, "ship_to": payload.shipping.country_code,
                "check": self._check(_session(ctx), payload),
                "notice": "CJ saves the order unpaid. Nothing is charged until a separate approved payment."}

    def execute(self, ctx: ConnectorContext, payload: CreateOrder, idempotency_key: str) -> ProviderResult:
        session = _session(ctx)
        check = self._check(session, payload)
        if check["problems"]:
            raise ProviderError("permanent", "CJ order refused before sending: " + ", ".join(check["problems"]) + ".")
        ship = payload.shipping
        body = {"orderNumber": _marker(idempotency_key), "shippingCustomerName": ship.customer_name,
                "shippingCountryCode": ship.country_code, "shippingCountry": ship.country, "shippingProvince": ship.province,
                "shippingCity": ship.city, "shippingAddress": ship.address, "logisticName": payload.logistic_name,
                "fromCountryCode": payload.from_country_code, "payType": 3,
                "products": [{"vid": vid, "quantity": qty} for vid, qty in _quantities(payload.products).items()]}
        optional = {"shippingAddress2": ship.address2, "shippingZip": ship.zip, "shippingPhone": ship.phone}
        body.update({key: value for key, value in optional.items() if value})
        created = _call(session, "POST", "/shopping/order/createOrderV2", json=body, headers={"platformToken": ""})
        order_id = created.get("orderId") if isinstance(created, dict) else None
        if not isinstance(order_id, str) or not order_id:
            raise ProviderError("ambiguous", "CJ did not return the new order id.")
        return ProviderResult(order_id, {"order_number": body["orderNumber"], "status": created.get("orderStatus"),
                                         "total_minor": _usd(created.get("orderAmount")),
                                         "postage_minor": _usd(created.get("postageAmount")), "currency": "USD",
                                         "paid": False})

    def lookup(self, ctx: ConnectorContext, payload: CreateOrder, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = _order(_session(ctx), marker)
        if found is None:
            return None
        return ProviderResult(str(found.get("orderId")), {**_summary(found), "paid": False, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: CreateOrder, result: ProviderResult) -> Readback:
        found = _order(_session(ctx), str(result.provider_object_id))
        if found is None:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        mismatches = []
        number = result.receipt.get("order_number")
        if number and found.get("orderNum") != number:
            mismatches.append("order_number")
        lines: Counter = Counter()
        for row in found.get("productList") or []:
            if isinstance(row, dict):
                lines[str(row.get("vid"))] += int(row.get("quantity") or 0)
        if lines != _quantities(payload.products):
            mismatches.append("products")
        if found.get("shippingCountryCode") != payload.shipping.country_code:
            mismatches.append("ship_to")
        if found.get("logisticName") != payload.logistic_name:
            mismatches.append("logistic_name")
        if found.get("orderStatus") not in UNPAID:
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches),
                        record={**_summary(found), "charged": False, "simulator": bool(found.get("simulator"))})


class PayOrder(BaseModel):
    """Pay one unpaid CJ order from the CJ balance, up to an approved total in USD."""

    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(pattern=_ID, description="CJ order id from the create receipt")
    max_total_minor: int = Field(ge=1, le=100_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="CJ bills in USD")


class PayOrderConnector(_CJConnector):
    def _check(self, session: ConnectorContext, payload: PayOrder) -> dict[str, Any]:
        found = _order(session, payload.order_id)
        if found is None:
            raise ProviderError("permanent", "CJ has no such order.")
        summary = _summary(found)
        balance = _call(session, "GET", "/shopping/pay/getBalance") or {}
        balance_minor = _usd(balance.get("amount")) if isinstance(balance, dict) else None
        problems = []
        if found.get("orderStatus") not in UNPAID:
            problems.append("order_not_unpaid")
        if payload.currency != "USD" or summary["currency"] != "USD":
            problems.append("currency_mismatch")
        if summary["total_minor"] is None:
            problems.append("total_unknown")
        elif summary["total_minor"] > payload.max_total_minor:
            problems.append("total_exceeds_approved")
        if balance_minor is None or (summary["total_minor"] is not None and balance_minor < summary["total_minor"]):
            problems.append("balance_insufficient")
        return {**summary, "balance_minor": balance_minor, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: PayOrder) -> dict:
        return {"would_pay_order": payload.order_id, "order": self._check(_session(ctx), payload),
                "approved_total": from_minor(payload.max_total_minor, "USD"),
                "notice": "Paying takes the order total from your CJ balance and sends the order to CJ's warehouse."}

    def execute(self, ctx: ConnectorContext, payload: PayOrder, idempotency_key: str) -> ProviderResult:
        session = _session(ctx)
        check = self._check(session, payload)
        if check["problems"]:
            raise ProviderError("permanent", "CJ payment refused before sending: " + ", ".join(check["problems"]) + ".")
        _call(session, "POST", "/shopping/pay/payBalance", json={"orderId": payload.order_id})
        return ProviderResult(payload.order_id, {"total_minor": check["total_minor"], "currency": "USD",
                                                 "paid_from": "cj_balance"})

    def lookup(self, ctx: ConnectorContext, payload: PayOrder, idempotency_key: str) -> ProviderResult | None:
        found = _order(_session(ctx), payload.order_id)
        if found is None:
            raise ProviderError("ambiguous", "CJ no longer shows this order. Reconcile it by hand.")
        if found.get("orderStatus") in UNPAID:
            return None
        if found.get("orderStatus") in PAID:
            return ProviderResult(payload.order_id, {**_summary(found), "recovered_by_lookup": True})
        raise ProviderError("ambiguous", f"CJ shows the order as {found.get('orderStatus')}. Check CJ before trying again.")

    def verify(self, ctx: ConnectorContext, payload: PayOrder, result: ProviderResult) -> Readback:
        found = _order(_session(ctx), payload.order_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        summary = _summary(found)
        mismatches = []
        if found.get("orderStatus") not in PAID:
            mismatches.append("status")
        if summary["total_minor"] is None or summary["total_minor"] > payload.max_total_minor:
            mismatches.append("total")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            **summary, "payment_date": found.get("paymentDate"), "paid_per_cj": found.get("orderStatus") in PAID,
            "tracking_number_present": bool(found.get("trackNumber")), "shipment_verified": False,
            "simulator": bool(found.get("simulator"))})


register_action(ActionSpec(
    name=CREATE, permission="draft", risk_tier="R1", capability="fulfillment", input_model=CreateOrder,
    description="Save an unpaid CJdropshipping order after checking stock and freight; nothing is charged",
    resources=lambda payload: {"vids": sorted({product.vid for product in payload.products})}))
register_connector(PROVIDER, CREATE, CreateOrderConnector())
register_action(ActionSpec(
    name=PAY, permission="purchase", risk_tier="R3", capability="fulfillment", input_model=PayOrder,
    description="Pay one unpaid CJdropshipping order from the CJ balance, up to an approved total", irreversible=True,
    resources=lambda payload: {"order": payload.order_id}, amount_minor=lambda payload: payload.max_total_minor))
register_connector(PROVIDER, PAY, PayOrderConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above under `/api2.0/v1` with CJ's envelope (`code` 200
# and `result` true on success, CJ's documented codes inside an HTTP 200 reply otherwise), USD
# amounts as numbers, the order states CJ documents, and its refusal of a repeated order number.
# Carriers, prices and ids are invented: "Simulated Economy" and "Simulated Express", order ids
# `SIM` plus 12 digits. Everything it returns carries `simulator: true`.
# ---------------------------------------------------------------------------------------------

_PREFIX = "/api2.0/v1"
_CARRIERS = (("Simulated Economy", Decimal("3.50"), Decimal("0.50"), "8-15"),
             ("Simulated Express", Decimal("9.00"), Decimal("1.20"), "3-6"))


def _ok(data: Any) -> httpx.Response:
    return simulator.json_response(200, {"code": 200, "result": True, "message": "Success", "data": data,
                                         "requestId": "simulator"})


def _fail(code: int, message: str) -> httpx.Response:
    return simulator.json_response(200, {"code": code, "result": False, "message": message, "data": None,
                                         "requestId": "simulator"})


def _postage(quantity: int, base: Decimal, extra: Decimal) -> Decimal:
    return base + extra * (quantity - 1)


class CJSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.url.path.startswith(_PREFIX + "/"):
            return simulator.json_response(404, {"code": 404, "result": False, "message": "simulator_unknown_path"})
        path, method, params = request.url.path[len(_PREFIX):], request.method, request.url.params
        if method == "GET" and path == "/product/stock/queryByVid":
            variant = state.objects.get(f"variant:{params.get('vid')}")
            if variant is None:
                return _ok([])
            return _ok([{"vid": variant["vid"], "areaId": 1, "areaEn": "Simulated warehouse",
                         "countryCode": variant["country"], "totalInventoryNum": variant["stock"],
                         "cjInventoryNum": variant["stock"], "factoryInventoryNum": 0}])
        if method == "POST" and path == "/logistic/freightCalculate":
            return self._freight(simulator.body(request), state)
        if method == "POST" and path == "/shopping/order/createOrderV2":
            return self._create(simulator.body(request), state)
        if method == "GET" and path == "/shopping/order/getOrderDetail":
            ref = params.get("orderId")
            if not ref:
                return _fail(1600100, "Param error")
            order_id = state.objects.get(f"number:{ref}", {}).get("order_id", ref)
            order = state.objects.get(f"order:{order_id}")
            return _ok(dict(order)) if order else _fail(ORDER_NOT_FOUND, "Order not found")
        if method == "GET" and path == "/shopping/pay/getBalance":
            balance = state.objects.get("balance", {"amount": Decimal("0")})["amount"]
            return _ok({"amount": float(balance), "noWithdrawalAmount": 0.0, "freezeAmount": 0.0})
        if method == "POST" and path == "/shopping/pay/payBalance":
            return self._pay(simulator.body(request), state)
        return simulator.json_response(404, {"code": 404, "result": False, "message": "simulator_unknown_path"})

    @staticmethod
    def _freight(body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        products = body.get("products")
        if not body.get("startCountryCode") or not body.get("endCountryCode") or not isinstance(products, list) or not products:
            return _fail(1600100, "Param error")
        quantity = 0
        for row in products:
            variant = state.objects.get(f"variant:{row.get('vid')}") if isinstance(row, dict) else None
            if variant is None or variant["country"] != body["startCountryCode"]:
                return _ok([])
            quantity += int(row.get("quantity") or 0)
        return _ok([{"logisticName": name, "logisticPrice": float(_postage(quantity, base, extra)),
                     "logisticPriceCn": None, "logisticAging": aging} for name, base, extra, aging in _CARRIERS])

    @staticmethod
    def _create(body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        required = ("orderNumber", "shippingCountryCode", "shippingCountry", "shippingProvince", "shippingCity",
                    "shippingCustomerName", "shippingAddress", "logisticName", "fromCountryCode", "products")
        if any(not body.get(name) for name in required):
            return _fail(1600100, "Param error")
        number = str(body["orderNumber"])
        if len(number) > 50:
            return _fail(1600100, "Param error")
        if f"number:{number}" in state.objects:
            return _fail(DUPLICATE_ORDER, "Order exist, please do not duplicate create")
        carriers = {name: (base, extra) for name, base, extra, _ in _CARRIERS}
        if body["logisticName"] not in carriers:
            return _fail(1605001, "Logistic invalid")
        lines, product_amount, quantity = [], Decimal("0"), 0
        for row in body["products"]:
            variant = state.objects.get(f"variant:{row.get('vid')}")
            if variant is None or int(row.get("quantity") or 0) < 1:
                return _fail(1603000, "Order create fail")
            if variant["stock"] < int(row["quantity"]):
                return _fail(1603000, "Order create fail")
            quantity += int(row["quantity"])
            product_amount += variant["price"] * int(row["quantity"])
            lines.append({"vid": variant["vid"], "quantity": int(row["quantity"]), "sellPrice": float(variant["price"])})
        for row in lines:
            state.objects[f"variant:{row['vid']}"]["stock"] -= row["quantity"]
        postage = _postage(quantity, *carriers[body["logisticName"]])
        state.counters["order"] = state.counters.get("order", 0) + 1
        order_id = f"SIM{state.counters['order']:012d}"
        order = {"orderId": order_id, "orderNum": number, "cjOrderId": order_id,
                 "shippingCountryCode": body["shippingCountryCode"], "shippingCustomerName": body["shippingCustomerName"],
                 "orderStatus": "UNPAID" if body.get("payType") == 2 else "CREATED", "subStatus": None,
                 "productAmount": float(product_amount), "postageAmount": float(postage),
                 "orderAmount": float(product_amount + postage), "currency": "USD", "logisticName": body["logisticName"],
                 "trackNumber": None, "paymentDate": None, "productList": lines, "simulator": True}
        state.objects[f"order:{order_id}"] = order
        state.objects[f"number:{number}"] = {"order_id": order_id}
        return _ok({"orderId": order_id, "orderNumber": number, "shipmentOrderId": f"{order_id}-S",
                    "orderStatus": order["orderStatus"], "productAmount": order["productAmount"],
                    "postageAmount": order["postageAmount"], "orderAmount": order["orderAmount"]})

    @staticmethod
    def _pay(body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        order = state.objects.get(f"order:{body.get('orderId')}")
        if order is None:
            return _fail(ORDER_NOT_FOUND, "Order not found")
        if order["orderStatus"] not in UNPAID:
            return _fail(1603101, "Order pay fail")
        balance = state.objects.setdefault("balance", {"amount": Decimal("0")})
        total = Decimal(str(order["orderAmount"]))
        if balance["amount"] < total:
            return _fail(1604000, "Balance is insufficient")
        balance["amount"] -= total
        order["orderStatus"], order["subStatus"], order["paymentDate"] = "UNSHIPPED", "PENDING", "2026-12-11 00:00:00"
        return _ok(None)


def seed_variant(tenant_id: str, vid: str, *, price: str, stock: int, country: str = "CN") -> None:
    """Put one variant into a simulated CJ catalogue. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"variant:{vid}"] = {
            "vid": vid, "price": Decimal(price), "stock": stock, "country": country}


def seed_balance(tenant_id: str, amount: str) -> None:
    """Set the simulated CJ balance in USD. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects["balance"] = {"amount": Decimal(amount)}


simulator.register(PROVIDER, CJSimulator)
