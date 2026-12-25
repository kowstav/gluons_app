"""Shiprocket orders and courier (AWB) assignment for Indian shipments.

Shiprocket's API lives at `https://apiv2.shiprocket.in/v1/external`. It has no sandbox: requests made
with real credentials change the live account. A seller creates a separate API user, and Gluons
stores that user's email and password in the vault. Each step logs in (`POST /auth/login`), uses the
returned token as a Bearer token for its own requests and then drops it; Shiprocket tokens last ten
days, but Gluons keeps no token outside the vault. The offline simulator accepts its own credential
as the Bearer token instead, so the login exchange is covered by a labelled provider-double test.

Creating an order (R2) puts it in the Shiprocket panel as NEW and buys nothing. Its channel
`order_id` is a hash of the gateway key; Shiprocket refuses to reuse an order id, even of a
cancelled order, so a lookup after a lost response searches orders by that id instead of creating
another. Assigning a courier (R3) generates the AWB and commits the shipment to a paid courier.
Shiprocket's reference does not say when the wallet is charged, so Gluons treats this step as the
purchase: it first reads serviceability and refuses if the chosen courier is missing or its quoted
rate exceeds the approved amount, and it never asks Shiprocket to reassign a courier. Readback proves
the AWB is on the shipment, never that the wallet was charged a given amount or that a pickup
happened. Rates are Shiprocket's quotes, labelled estimated.

Tracking is read, never pushed: Shiprocket documents no webhook Gluons could verify (ADR-057). Its help
page names the tracking address but not the reply, so the reply shape here is UNCONFIRMED. A status counts
only when it is one of the exact words below; anything else proves nothing.

Real Shiprocket accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against Shiprocket's API collection at apidocs.shiprocket.in
and its API helpsheet. Some response fields (the login token field, order show, assign AWB) are
documented only by example there and are not confirmed against a live account.
"""
from __future__ import annotations

import dataclasses
import re
from datetime import date
from decimal import Decimal
from typing import Any, Literal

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
from gluons.db.models import ActionReceipt
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI
from gluons.providers.money import to_minor

PROVIDER = "shiprocket"
ORDER = "shiprocket.order.create"
AWB = "shiprocket.awb.assign"
TRACK = "shiprocket.shipment.track"
MOVING = ("PICKED UP", "SHIPPED", "IN TRANSIT", "REACHED AT DESTINATION HUB", "OUT FOR DELIVERY")
RETURNING = ("RTO INITIATED", "RTO IN TRANSIT", "RTO DELIVERED", "UNDELIVERED", "LOST", "DAMAGED")
BASE = "https://apiv2.shiprocket.in"
PREFIX = "/v1/external"
_LINE = r"^[^\r\n]+$"

SHIPROCKET = ProviderAPI(PROVIDER, production=BASE)
_LOGIN = ProviderAPI(PROVIDER, production=BASE, headers=lambda credentials: {})


def _marker(idempotency_key: str) -> str:
    """At most 50 characters, Shiprocket's limit for a channel order id."""
    return "gluons-" + sha256_hex(idempotency_key)[:32]


def _session(ctx: ConnectorContext) -> ConnectorContext:
    """A context whose credentials are a fresh Shiprocket token, held only for this step."""
    credentials = ctx.credentials()
    if ctx.environment == "simulator":
        key = credentials.get("api_key")
        if not isinstance(key, str) or not key.startswith(simulator.SIM_PREFIX):
            raise ProviderError("auth", "The simulator needs its own credential. Reconnect the account.")
        return dataclasses.replace(ctx, credentials=lambda: {"api_key": key})
    email, password = credentials.get("email"), credentials.get("password")
    if ctx.environment != "production" or not isinstance(email, str) or not isinstance(password, str) or not email or not password \
            or simulator.SIM_PREFIX in email or password.startswith(simulator.SIM_PREFIX):
        raise ProviderError("auth", "The stored Shiprocket API user does not match this connection. Reconnect the account.")
    login = _LOGIN.call(ctx, "POST", f"{PREFIX}/auth/login", json={"email": email, "password": password}, read_only=True) or {}
    token = login.get("token")
    if not isinstance(token, str) or not token:
        raise ProviderError("auth", "Shiprocket did not issue a token for the stored API user. Reconnect the account.")
    return dataclasses.replace(ctx, credentials=lambda: {"api_key": token})


def _call(session: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    return SHIPROCKET.call(session, method, PREFIX + path, **kwargs)


def _order(session: ConnectorContext, order_id: int) -> dict[str, Any] | None:
    found = _call(session, "GET", f"/orders/show/{order_id}", allow_404=True)
    data = (found or {}).get("data")
    return data if isinstance(data, dict) and data.get("id") == order_id else None


def _shipment(order: dict[str, Any]) -> dict[str, Any]:
    shipments = order.get("shipments")
    if isinstance(shipments, list):
        shipments = shipments[0] if shipments else {}
    return shipments if isinstance(shipments, dict) else {}


class _ShiprocketConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return SHIPROCKET.client(ctx)


class Customer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = Field(min_length=1, max_length=100, pattern=_LINE)
    last_name: str | None = Field(default=None, max_length=100, pattern=_LINE)
    address: str = Field(min_length=1, max_length=200, pattern=_LINE)
    address_2: str | None = Field(default=None, max_length=200, pattern=_LINE)
    city: str = Field(min_length=1, max_length=30, pattern=_LINE)
    pincode: str = Field(pattern=r"^[1-9][0-9]{5}$")
    state: str = Field(min_length=1, max_length=60, pattern=_LINE)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = Field(pattern=r"^[6-9][0-9]{9}$")


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, pattern=_LINE)
    sku: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_\-./]+$")
    units: int = Field(ge=1, le=1000)
    selling_price_minor: int = Field(ge=100, le=10_000_000, description="Paise per unit, including GST, in whole rupees")


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pickup_location: str = Field(min_length=1, max_length=100, pattern=_LINE, description="A pickup location already in Shiprocket")
    order_date: date
    customer: Customer
    items: list[Item] = Field(min_length=1, max_length=50)
    payment_method: str = Field(pattern=r"^(Prepaid|COD)$")
    length_cm: Decimal = Field(gt=0, le=500)
    breadth_cm: Decimal = Field(gt=0, le=500)
    height_cm: Decimal = Field(gt=0, le=500)
    weight_kg: Decimal = Field(gt=0, le=500)
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    def sub_total_minor(self) -> int:
        return sum(item.selling_price_minor * item.units for item in self.items)


def _rupees(minor: int) -> int:
    if minor % 100:
        raise ProviderError("permanent", "Shiprocket takes whole-rupee prices. Round the item price before sending.")
    return minor // 100


class OrderConnector(_ShiprocketConnector):
    def prepare(self, ctx: ConnectorContext, payload: Order) -> dict:
        _session(ctx)
        return {"would_create": "Shiprocket order (NEW, no courier yet)", "pickup_location": payload.pickup_location,
                "items": len(payload.items), "payment_method": payload.payment_method,
                "sub_total_minor": payload.sub_total_minor(), "charges": False,
                "notice": "Creating the order buys nothing. Assigning a courier is a separate approval. Shiprocket may "
                          "notify the buyer according to your Shiprocket settings."}

    def execute(self, ctx: ConnectorContext, payload: Order, idempotency_key: str) -> ProviderResult:
        session = _session(ctx)
        marker = _marker(idempotency_key)
        customer = payload.customer
        body = {
            "order_id": marker, "order_date": payload.order_date.isoformat(), "pickup_location": payload.pickup_location,
            "comment": payload.reference, "billing_customer_name": customer.first_name, "billing_last_name": customer.last_name or "",
            "billing_address": customer.address, "billing_address_2": customer.address_2 or "", "billing_city": customer.city,
            "billing_pincode": int(customer.pincode), "billing_state": customer.state, "billing_country": "India",
            "billing_email": customer.email, "billing_phone": int(customer.phone), "shipping_is_billing": True,
            "order_items": [{"name": item.name, "sku": item.sku, "units": item.units,
                             "selling_price": _rupees(item.selling_price_minor)} for item in payload.items],
            "payment_method": payload.payment_method, "sub_total": _rupees(payload.sub_total_minor()),
            "length": float(payload.length_cm), "breadth": float(payload.breadth_cm), "height": float(payload.height_cm),
            "weight": float(payload.weight_kg),
        }
        return self._result(_call(session, "POST", "/orders/create/adhoc", json=body) or {}, marker)

    def _result(self, created: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        order_id, shipment_id = created.get("order_id"), created.get("shipment_id")
        if not isinstance(order_id, int) or not isinstance(shipment_id, int):
            raise ProviderError("ambiguous", "Shiprocket did not confirm the order and shipment ids.")
        receipt = {"gluons_key": marker, "shipment_id": shipment_id, "status": created.get("status"), "charged": False}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(str(order_id), receipt)

    def lookup(self, ctx: ConnectorContext, payload: Order, idempotency_key: str) -> ProviderResult | None:
        session = _session(ctx)
        marker = _marker(idempotency_key)
        listing = _call(session, "GET", "/orders", params={"search": marker, "per_page": 10}) or {}
        rows = [row for row in listing.get("data") or [] if isinstance(row, dict) and row.get("channel_order_id") == marker]
        if len(rows) > 1:
            raise ProviderError("ambiguous", "Shiprocket holds more than one order for this attempt. Reconcile it by hand.")
        if not rows:
            return None
        order = _order(session, rows[0].get("id")) if isinstance(rows[0].get("id"), int) else None
        if not order:
            raise ProviderError("ambiguous", "Shiprocket listed the order but could not show it. Try again later.")
        return self._result({"order_id": order["id"], "shipment_id": _shipment(order).get("id"), "status": order.get("status")},
                            marker, recovered=True)

    def verify(self, ctx: ConnectorContext, payload: Order, result: ProviderResult) -> Readback:
        if not (result.provider_object_id or "").isdigit():
            raise ProviderError("permanent", "Shiprocket order identity is invalid.")
        order = _order(_session(ctx), int(result.provider_object_id))
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        mismatches = []
        if order.get("channel_order_id") != result.receipt.get("gluons_key"):
            mismatches.append("channel_order_id")
        if _shipment(order).get("id") != result.receipt.get("shipment_id"):
            mismatches.append("shipment")
        if str(order.get("status", "")).upper() in ("CANCELED", "CANCELLED"):
            mismatches.append("status")
        if str(order.get("payment_method") or "").lower() != payload.payment_method.lower():
            mismatches.append("payment_method")
        units = sum(int(row.get("quantity") or row.get("units") or 0) for row in order.get("products") or [] if isinstance(row, dict))
        if units != sum(item.units for item in payload.items):
            mismatches.append("items")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": order.get("id"), "shipment_id": _shipment(order).get("id"), "status": order.get("status"),
            "awb_assigned": bool(_shipment(order).get("awb")), "charged": False})


class AssignCourier(BaseModel):
    """Generate the AWB for one shipment with one courier. `max_freight_minor` is the most the owner agreed to pay."""

    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(ge=1, description="Shiprocket's order id")
    shipment_id: int = Field(ge=1)
    courier_id: int = Field(ge=1, description="courier_company_id from serviceability")
    pickup_postcode: str = Field(pattern=r"^[1-9][0-9]{5}$")
    delivery_postcode: str = Field(pattern=r"^[1-9][0-9]{5}$")
    weight_kg: Decimal = Field(gt=0, le=500)
    cod: bool = False
    max_freight_minor: int = Field(ge=100, le=10_000_000)
    currency: str = Field(default="INR", pattern=r"^INR$")


class AssignCourierConnector(_ShiprocketConnector):
    def _check(self, session: ConnectorContext, payload: AssignCourier) -> dict[str, Any]:
        order = _order(session, payload.order_id)
        if not order:
            raise ProviderError("permanent", "Shiprocket has no such order on this account.")
        problems = []
        shipment = _shipment(order)
        if shipment.get("id") != payload.shipment_id:
            problems.append("shipment_not_on_order")
        if shipment.get("awb"):
            problems.append("awb_already_assigned")
        quote = _call(session, "GET", "/courier/serviceability/", params={
            "pickup_postcode": payload.pickup_postcode, "delivery_postcode": payload.delivery_postcode,
            "weight": str(payload.weight_kg), "cod": 1 if payload.cod else 0}) or {}
        couriers = ((quote.get("data") or {}).get("available_courier_companies")) or []
        chosen = next((row for row in couriers if isinstance(row, dict) and row.get("courier_company_id") == payload.courier_id), None)
        rate = to_minor(chosen.get("rate"), "INR") if chosen else None
        if chosen is None:
            problems.append("courier_not_serviceable")
        elif rate is None:
            problems.append("rate_unreadable")
        elif rate > payload.max_freight_minor:
            problems.append("rate_exceeds_approved")
        return {"courier": chosen.get("courier_name") if chosen else None, "quoted_rate_minor": rate, "rate_source": "estimated",
                "etd": chosen.get("etd") if chosen else None, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: AssignCourier) -> dict:
        return {"would_assign_courier": payload.courier_id, "shipment_id": payload.shipment_id,
                "quote": self._check(_session(ctx), payload),
                "notice": "Assigning a courier generates the AWB and commits the shipment to a paid courier on your "
                          "Shiprocket wallet."}

    def execute(self, ctx: ConnectorContext, payload: AssignCourier, idempotency_key: str) -> ProviderResult:
        session = _session(ctx)
        check = self._check(session, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Shiprocket courier assignment refused before sending: " + ", ".join(check["problems"]) + ".")
        assigned = _call(session, "POST", "/courier/assign/awb",
                         json={"shipment_id": payload.shipment_id, "courier_id": payload.courier_id}) or {}
        data = ((assigned.get("response") or {}).get("data")) or {}
        if assigned.get("awb_assign_status") != 1 or not data.get("awb_code"):
            raise ProviderError("permanent", "Shiprocket did not assign an AWB. Nothing was booked.")
        return ProviderResult(str(data["awb_code"]), {"shipment_id": payload.shipment_id, "courier_name": data.get("courier_name"),
                                                      "quoted_rate_minor": check["quoted_rate_minor"], "rate_source": "estimated"})

    def lookup(self, ctx: ConnectorContext, payload: AssignCourier, idempotency_key: str) -> ProviderResult | None:
        order = _order(_session(ctx), payload.order_id)
        if not order:
            raise ProviderError("ambiguous", "Shiprocket no longer shows this order. Reconcile it by hand.")
        shipment = _shipment(order)
        if not shipment.get("awb"):
            return None
        return ProviderResult(str(shipment["awb"]), {"shipment_id": shipment.get("id"), "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: AssignCourier, result: ProviderResult) -> Readback:
        order = _order(_session(ctx), payload.order_id)
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        shipment = _shipment(order)
        mismatches = []
        if shipment.get("id") != payload.shipment_id:
            mismatches.append("shipment")
        if not shipment.get("awb") or str(shipment.get("awb")) != result.provider_object_id:
            mismatches.append("awb")
        if shipment.get("courier_company_id") not in (None, payload.courier_id):
            mismatches.append("courier")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "shipment_id": shipment.get("id"), "awb": shipment.get("awb"), "courier": shipment.get("courier"),
            "status": order.get("status"), "wallet_charge_verified": False, "pickup_verified": False})


register_action(ActionSpec(
    name=ORDER, permission="create_order", risk_tier="R2", capability="shipping", input_model=Order,
    description="Create one Shiprocket order for an Indian delivery, without assigning a courier",
    irreversible=False, resources=lambda payload: {"reference": payload.reference, "pickup_location": payload.pickup_location}))
register_connector(PROVIDER, ORDER, OrderConnector())
register_action(ActionSpec(
    name=AWB, permission="purchase", risk_tier="R3", capability="shipping", input_model=AssignCourier,
    description="Assign one courier and generate the AWB for a Shiprocket shipment, up to an approved freight",
    irreversible=True, resources=lambda payload: {"shipment": payload.shipment_id, "courier": payload.courier_id},
    amount_minor=lambda payload: payload.max_freight_minor))
register_connector(PROVIDER, AWB, AssignCourierConnector())


ParcelState = Literal["moving", "delivered", "problem"]


class Track(BaseModel):
    """Confirm one parcel state from the carrier status Shiprocket shows. The AWB comes from its receipt."""

    model_config = ConfigDict(extra="forbid")
    awb_receipt_id: str = Field(min_length=5, max_length=40)
    state: ParcelState


def read_parcel(ctx: ConnectorContext, awb_receipt_id: str) -> tuple[str, ParcelState | None, str]:
    """The AWB, its state if Gluons knows the word, and the word itself."""
    with tenant_tx(ctx.tenant_id) as db:
        receipt = db.get(ActionReceipt, awb_receipt_id)
        awb = receipt.provider_object_id if receipt is not None and receipt.action == AWB and receipt.verified and (
            receipt.connection_id == ctx.connection_id and receipt.environment == ctx.environment) else None
    if not awb or not re.fullmatch(r"[A-Za-z0-9\-]{4,60}", awb):
        raise ProviderError("permanent", "A verified courier receipt from this same Shiprocket account is required.")
    body = _call(_session(ctx), "GET", f"/courier/track/awb/{awb}", allow_404=True) or {}
    rows = (body.get("tracking_data") or {}).get("shipment_track") if isinstance(body.get("tracking_data"), dict) else None
    row = next((row for row in rows or [] if isinstance(row, dict) and str(row.get("awb_code")) == awb), {})
    word = " ".join(str(row.get("current_status") or "").upper().split())[:60]
    state: ParcelState | None = "delivered" if word == "DELIVERED" else "moving" if word in MOVING else "problem" if word in RETURNING else None
    return awb, state, word


class TrackConnector(_ShiprocketConnector):
    def prepare(self, ctx: ConnectorContext, payload: Track) -> dict:
        return {"would_check": payload.awb_receipt_id, "notice": "This only reads the carrier status Shiprocket shows."}

    def _seen(self, ctx: ConnectorContext, payload: Track) -> tuple[str, str]:
        awb, state, word = read_parcel(ctx, payload.awb_receipt_id)
        if state != payload.state:
            raise ProviderError("retryable", "Shiprocket does not show this parcel state now.")
        return awb, word

    def execute(self, ctx: ConnectorContext, payload: Track, idempotency_key: str) -> ProviderResult:
        awb, word = self._seen(ctx, payload)
        return ProviderResult(awb, {"state": payload.state, "carrier_status": word})

    def lookup(self, ctx: ConnectorContext, payload: Track, idempotency_key: str) -> ProviderResult | None:
        return None  # A read changes nothing, so reading again is always safe.

    def verify(self, ctx: ConnectorContext, payload: Track, result: ProviderResult) -> Readback:
        awb, word = self._seen(ctx, payload)
        return Readback(found=True, matches=awb == result.provider_object_id, record={
            "awb": awb, "state": payload.state, "carrier_status": word, "awb_receipt_id": payload.awb_receipt_id})


register_action(ActionSpec(
    name=TRACK, permission="read", risk_tier="R0", capability="shipping", input_model=Track, is_write=False,
    description="Confirm one parcel state from the carrier status Shiprocket shows", resources=lambda payload: {"awb_receipt": payload.awb_receipt_id}))
register_connector(PROVIDER, TRACK, TrackConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Shiprocket's shapes: the adhoc order reply,
# `data`/`meta` order lists, the serviceability courier list and the assign-AWB envelope, and its
# `{message, errors, status_code}` validation body. Order ids are never reused, even after a
# cancellation; pickup locations must be seeded first; an AWB is assigned once. Codes Shiprocket
# does not document start with `simulator_`. Couriers are named `Simulated …` and AWBs start `SIM`.
# ---------------------------------------------------------------------------------------------

SIM_COURIERS = ((901, "Simulated Surface", Decimal("62.00"), 5), (902, "Simulated Air", Decimal("118.00"), 2))
_REQUIRED = ("order_id", "order_date", "pickup_location", "billing_customer_name", "billing_address", "billing_city",
             "billing_pincode", "billing_state", "billing_country", "billing_email", "billing_phone", "order_items",
             "payment_method", "sub_total", "length", "breadth", "height", "weight")


def _invalid(fields: list[str], message: str = "Oops! Invalid Data.") -> httpx.Response:
    return simulator.json_response(422, {"message": message, "errors": {name: [f"The {name} field is invalid."] for name in fields},
                                         "status_code": 422})


class ShiprocketSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return simulator.json_response(401, {"message": "Unauthenticated."})
        path, method = request.url.path.rstrip("/"), request.method
        if not path.startswith(PREFIX):
            return simulator.json_response(404, {"message": "Not found.", "status_code": 404})
        path = path[len(PREFIX):]
        if method == "POST" and path == "/orders/create/adhoc":
            return self._create(simulator.body(request), state)
        if method == "POST" and path == "/courier/assign/awb":
            return self._assign(simulator.body(request), state)
        if method == "GET" and path == "/orders":
            return self._list(request.url.params, state)
        if method == "GET" and path == "/courier/serviceability":
            return self._serviceability(request.url.params)
        tracked = re.fullmatch(r"/courier/track/awb/([A-Za-z0-9\-]+)", path)
        if method == "GET" and tracked:
            word = (state.objects.get(f"track:{tracked.group(1)}") or {}).get("status")
            return simulator.json_response(200, {"tracking_data": {"track_status": int(word is not None), "shipment_track": [
                {"awb_code": tracked.group(1), "current_status": word or ""}]}})
        match = re.fullmatch(r"/orders/show/(\d+)", path)
        if method == "GET" and match:
            order = state.objects.get(f"order:{match.group(1)}")
            if order is None:
                return simulator.json_response(404, {"message": "Order does not exist!", "status_code": 404})
            return simulator.json_response(200, {"data": order})
        return simulator.json_response(404, {"message": "Not found.", "status_code": 404})

    def _create(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        missing = [name for name in _REQUIRED if body.get(name) in (None, "", [])]
        if missing:
            return _invalid(missing)
        channel_id = str(body["order_id"])
        if len(channel_id) > 50:
            return _invalid(["order_id"])
        if any(row["channel_order_id"] == channel_id for key, row in state.objects.items() if key.startswith("order:")):
            return _invalid(["order_id"], "Order Id already exists.")
        if f"pickup:{body['pickup_location']}" not in state.objects:
            return _invalid(["pickup_location"])
        items = body["order_items"]
        try:
            total = sum(int(item["selling_price"]) * int(item["units"]) for item in items)
        except (KeyError, TypeError, ValueError):
            return _invalid(["order_items"])
        if total != body["sub_total"] or body["payment_method"] not in ("Prepaid", "COD"):
            return _invalid(["sub_total"])
        state.counters["order"] = state.counters.get("order", 0) + 1
        order_id, shipment_id = 700_000_000 + state.counters["order"], 800_000_000 + state.counters["order"]
        state.objects[f"order:{order_id}"] = {
            "id": order_id, "channel_order_id": channel_id, "status": "NEW", "status_code": 1,
            "payment_method": "prepaid" if body["payment_method"] == "Prepaid" else "cod", "total": str(total),
            "pickup_location": body["pickup_location"], "customer_pincode": str(body["billing_pincode"]),
            "products": [{"name": item["name"], "sku": item["sku"], "quantity": int(item["units"]),
                          "price": str(item["selling_price"])} for item in items],
            "shipments": {"id": shipment_id, "awb": None, "courier": None, "courier_company_id": None,
                          "weight": body["weight"]}, "simulator": True}
        return simulator.json_response(200, {"order_id": order_id, "shipment_id": shipment_id, "status": "NEW", "status_code": 1,
                                             "onboarding_completed_now": 0, "awb_code": "", "courier_company_id": "",
                                             "courier_name": ""})

    @staticmethod
    def _list(params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        rows = [row for key, row in state.objects.items() if key.startswith("order:")]
        search = params.get("search")
        if search:
            rows = [row for row in rows if search in (row["channel_order_id"], row["shipments"]["awb"])]
        per_page = int(params.get("per_page", 15))
        brief = [{"id": row["id"], "channel_order_id": row["channel_order_id"], "status": row["status"],
                  "status_code": row["status_code"], "payment_method": row["payment_method"]} for row in rows[:per_page]]
        return simulator.json_response(200, {"data": brief, "meta": {"pagination": {"total": len(rows), "count": len(brief),
                                                                                    "per_page": per_page, "current_page": 1}}})

    @staticmethod
    def _serviceability(params: httpx.QueryParams) -> httpx.Response:
        missing = [name for name in ("pickup_postcode", "delivery_postcode") if not params.get(name)]
        if not params.get("order_id"):
            missing += [name for name in ("weight", "cod") if params.get(name) in (None, "")]
        if missing:
            return simulator.json_response(422, {"message": "Required field missing", "status_code": 422,
                                                 "errors": {name: [f"The {name} field is required."] for name in missing}})
        weight = Decimal(params.get("weight") or "0.5")
        couriers = [{"courier_company_id": company, "courier_name": name, "rate": float(base + 20 * weight),
                     "freight_charge": float(base + 20 * weight), "etd": f"in {days} days", "estimated_delivery_days": str(days),
                     "cod": 1} for company, name, base, days in SIM_COURIERS]
        return simulator.json_response(200, {"status": 200, "data": {"available_courier_companies": couriers,
                                                                     "recommended_courier_company_id": SIM_COURIERS[0][0]}})

    @staticmethod
    def _assign(body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        if body.get("status") == "reassign":
            return simulator.json_response(400, {"message": "simulator_reassign_not_supported", "status_code": 400})
        order = next((row for key, row in state.objects.items() if key.startswith("order:")
                      and row["shipments"]["id"] == body.get("shipment_id")), None)
        courier = next((row for row in SIM_COURIERS if row[0] == body.get("courier_id")), None)
        if order is None or courier is None:
            return simulator.json_response(400, {"message": "simulator_invalid_shipment_or_courier", "status_code": 400})
        shipment = order["shipments"]
        if shipment["awb"]:
            return simulator.json_response(400, {"message": "simulator_awb_already_assigned", "status_code": 400})
        state.counters["awb"] = state.counters.get("awb", 0) + 1
        awb = f"SIM{state.counters['awb']:010d}"
        shipment.update(awb=awb, courier=courier[1], courier_company_id=courier[0])
        order.update(status="READY TO SHIP", status_code=3)
        return simulator.json_response(200, {"awb_assign_status": 1, "response": {"data": {
            "awb_code": awb, "courier_company_id": courier[0], "courier_name": courier[1], "shipment_id": shipment["id"],
            "order_id": order["id"], "applied_weight": shipment["weight"], "awb_code_status": 1}}})


def seed_pickup_location(tenant_id: str, name: str, pincode: str = "110001") -> None:
    """Add a pickup location to a simulated Shiprocket account. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"pickup:{name}"] = {"name": name, "pincode": pincode}


def simulate_status(tenant_id: str, awb: str, status: str) -> None:
    """Play the courier updating a parcel. Tests and demos only; no API path."""
    simulator.state(PROVIDER, tenant_id).objects[f"track:{awb}"] = {"status": status}


simulator.register(PROVIDER, ShiprocketSimulator)
