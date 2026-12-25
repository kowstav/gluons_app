"""Printful orders: save a draft, then submit it for fulfilment under its own approval.

Printful API v1 lives at `https://api.printful.com`. Private tokens and OAuth tokens both
authenticate as Bearer; an account-level token also needs `X-PF-Store-Id`, which Gluons reads from
the stored credential (`store_id`). Printful has no sandbox or test mode, so a connection is either
production or the offline simulator, and a simulator key is refused anywhere else.

A new order is saved as a draft. Gluons never sends the `confirm` flag on create, so Printful keeps
the order in its draft phase, which charges nothing. Its `external_id` is a 32-character hash of
the gateway key (Printful requires it unique per store, at most 32 characters), so a lookup after a
lost response reads `GET /orders/@{external_id}` instead of creating a second order.

Submitting a draft (`POST /orders/{id}/confirm`) charges the store owner's card and starts
production. Gluons does it only under a separate R3 approval, after reading the order and checking
that Printful's calculated total is within the approved amount and currency. Readback proves the
order's state at Printful, never that a charge settled or that anything shipped.

Real Printful stores cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against developers.printful.com/docs (API v1:
authorization, orders, order statuses, errors, rate limits).
"""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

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

PROVIDER = "printful"
DRAFT = "printful.order.create_draft"
SUBMIT = "printful.order.submit"
# Statuses an order reaches once Printful accepted it for fulfilment.
SUBMITTED = ("pending", "inreview", "inprocess", "partial", "fulfilled")
_EXTERNAL_ID = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")
_LINE = r"^[^\r\n]+$"


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    token = credentials.get("access_token") or credentials.get("api_key")
    if not isinstance(token, str) or not token:
        raise ProviderError("auth", "The stored Printful token is incomplete. Reconnect the store.")
    headers = {"Authorization": f"Bearer {token}"}
    store_id = credentials.get("store_id")
    if store_id is not None:
        if not re.fullmatch(r"\d{1,20}", str(store_id)):
            raise ProviderError("auth", "The stored Printful store id is invalid. Reconnect the store.")
        headers["X-PF-Store-Id"] = str(store_id)
    return headers


PRINTFUL = ProviderAPI(PROVIDER, production="https://api.printful.com", headers=_auth)


def _marker(idempotency_key: str) -> str:
    """32 characters of letters, digits and dashes: Printful's limit for an order external_id."""
    return "gl-" + sha256_hex(idempotency_key)[:29]


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("access_token") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Printful token does not match this connection. Reconnect the store.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return PRINTFUL.call(ctx, method, path, **kwargs)


def _order(ctx: ConnectorContext, ref: str) -> dict[str, Any] | None:
    body = _call(ctx, "GET", f"/orders/{ref}", allow_404=True)
    result = (body or {}).get("result")
    return result if isinstance(result, dict) else None


def _total_minor(order: dict[str, Any]) -> tuple[int | None, str | None]:
    costs = order.get("costs") or {}
    currency = costs.get("currency")
    if not isinstance(currency, str):
        return None, None
    return to_minor(costs.get("total"), currency), currency


class _PrintfulConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return PRINTFUL.client(ctx)


class Recipient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, pattern=_LINE)
    address1: str = Field(min_length=1, max_length=200, pattern=_LINE)
    address2: str | None = Field(default=None, max_length=200, pattern=_LINE)
    city: str = Field(min_length=1, max_length=100, pattern=_LINE)
    state_code: str | None = Field(default=None, pattern=r"^[A-Z0-9]{1,3}$")
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    zip: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9 \-]+$")
    phone: str | None = Field(default=None, max_length=40, pattern=r"^[0-9+()\- ]+$")
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class OrderItem(BaseModel):
    """A product already set up in the Printful store, by its sync or external variant id."""

    model_config = ConfigDict(extra="forbid")
    sync_variant_id: int | None = Field(default=None, ge=1)
    external_variant_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_\-.]+$")
    quantity: int = Field(ge=1, le=1000)

    @model_validator(mode="after")
    def one_variant(self) -> OrderItem:
        if (self.sync_variant_id is None) == (self.external_variant_id is None):
            raise ValueError("Give exactly one of sync_variant_id or external_variant_id.")
        return self

    def key(self) -> tuple[str, str]:
        return ("sync", str(self.sync_variant_id)) if self.sync_variant_id is not None else ("external", str(self.external_variant_id))


def _items_match(rows: list[dict[str, Any]], expected: Counter) -> bool:
    """Printful returns both variant ids on each item, so match on whichever one the order named."""
    seen: Counter = Counter()
    for row in rows:
        quantity = int(row.get("quantity") or 0)
        seen[("sync", str(row.get("sync_variant_id")))] += quantity
        seen[("external", str(row.get("external_variant_id")))] += quantity
    total = sum(int(row.get("quantity") or 0) for row in rows)
    return total == sum(expected.values()) and all(seen[key] == count for key, count in expected.items())


class DraftOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: Recipient
    items: list[OrderItem] = Field(min_length=1, max_length=100)
    shipping: str = Field(default="STANDARD", pattern=r"^[A-Z0-9_]{1,40}$")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    def counts(self) -> Counter:
        counts: Counter = Counter()
        for item in self.items:
            counts[item.key()] += item.quantity
        return counts


class DraftOrderConnector(_PrintfulConnector):
    def prepare(self, ctx: ConnectorContext, payload: DraftOrder) -> dict:
        _check_key(ctx)
        return {"would_create": "Printful draft order (not submitted, not charged)", "items": len(payload.items),
                "ship_to_country": payload.recipient.country_code, "shipping": payload.shipping, "charges": False,
                "notice": "A draft order charges nothing. Submitting it for fulfilment is a separate approval."}

    def execute(self, ctx: ConnectorContext, payload: DraftOrder, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        body = {"external_id": marker, "shipping": payload.shipping,
                "recipient": payload.recipient.model_dump(exclude_none=True),
                "items": [item.model_dump(exclude_none=True) for item in payload.items]}
        created = _call(ctx, "POST", "/orders", json=body) or {}
        return self._result(created.get("result") or {}, marker)

    def _result(self, order: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not isinstance(order.get("id"), int) or order.get("external_id") != marker:
            raise ProviderError("ambiguous", "Printful did not confirm the draft order.")
        total, currency = _total_minor(order)
        receipt = {"gluons_key": marker, "status": order.get("status"), "total_minor": total, "currency": currency,
                   "cost_source": "printful_calculated", "charged": False}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(str(order["id"]), receipt)

    def lookup(self, ctx: ConnectorContext, payload: DraftOrder, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        order = _order(ctx, f"@{marker}")
        return self._result(order, marker, recovered=True) if order else None

    def verify(self, ctx: ConnectorContext, payload: DraftOrder, result: ProviderResult) -> Readback:
        if not (result.provider_object_id or "").isdigit():
            raise ProviderError("permanent", "Printful order identity is invalid.")
        order = _order(ctx, result.provider_object_id)
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        mismatches = []
        if order.get("external_id") != result.receipt.get("gluons_key"):
            mismatches.append("external_id")
        if order.get("status") != "draft":
            mismatches.append("status")
        if not _items_match([row for row in order.get("items") or [] if isinstance(row, dict)], payload.counts()):
            mismatches.append("items")
        recipient = order.get("recipient") or {}
        if recipient.get("country_code") != payload.recipient.country_code or recipient.get("zip") != payload.recipient.zip:
            mismatches.append("recipient")
        total, currency = _total_minor(order)
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": order.get("id"), "status": order.get("status"), "total_minor": total, "currency": currency,
            "cost_source": "printful_calculated", "charged": False, "submitted_for_fulfilment": False})


class SubmitOrder(BaseModel):
    """Submit one draft for fulfilment. `max_total_minor` is the most the owner agreed to be charged."""

    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(ge=1)
    max_total_minor: int = Field(ge=1, le=10_000_000)
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


class SubmitOrderConnector(_PrintfulConnector):
    def _check(self, ctx: ConnectorContext, payload: SubmitOrder) -> dict[str, Any]:
        order = _order(ctx, str(payload.order_id))
        if not order:
            raise ProviderError("permanent", "Printful has no such order in this store.")
        total, currency = _total_minor(order)
        problems = []
        if order.get("status") != "draft":
            problems.append("order_not_a_draft")
        if currency != payload.currency:
            problems.append("currency_mismatch")
        if total is None:
            problems.append("total_not_calculated")
        elif total > payload.max_total_minor:
            problems.append("total_exceeds_approved")
        return {"status": order.get("status"), "total_minor": total, "currency": currency, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: SubmitOrder) -> dict:
        return {"would_submit": payload.order_id, "order": self._check(ctx, payload),
                "approved_max": from_minor(payload.max_total_minor, payload.currency),
                "notice": "Submitting charges the card on your Printful account and starts production. "
                          "A pending order can still be cancelled; once in process it cannot."}

    def execute(self, ctx: ConnectorContext, payload: SubmitOrder, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Printful submission refused before sending: " + ", ".join(check["problems"]) + ".")
        confirmed = _call(ctx, "POST", f"/orders/{payload.order_id}/confirm") or {}
        return self._result(confirmed.get("result") or {}, payload)

    def _result(self, order: dict[str, Any], payload: SubmitOrder, *, recovered: bool = False) -> ProviderResult:
        if order.get("id") != payload.order_id:
            raise ProviderError("ambiguous", "Printful did not confirm the submission.")
        total, currency = _total_minor(order)
        receipt = {"status": order.get("status"), "total_minor": total, "currency": currency, "charge_verified": False}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(str(order["id"]), receipt)

    def lookup(self, ctx: ConnectorContext, payload: SubmitOrder, idempotency_key: str) -> ProviderResult | None:
        order = _order(ctx, str(payload.order_id))
        if not order:
            raise ProviderError("ambiguous", "Printful no longer shows this order. Reconcile it by hand.")
        # Still a draft means the earlier submission never landed, so sending it again is safe.
        return None if order.get("status") == "draft" else self._result(order, payload, recovered=True)

    def verify(self, ctx: ConnectorContext, payload: SubmitOrder, result: ProviderResult) -> Readback:
        order = _order(ctx, str(payload.order_id))
        if not order:
            return Readback(found=False, matches=False, mismatches=("order not found",))
        total, currency = _total_minor(order)
        mismatches = []
        if order.get("status") not in SUBMITTED:
            mismatches.append("status")
        if currency != payload.currency:
            mismatches.append("currency")
        if total is None or total > payload.max_total_minor:
            mismatches.append("total")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": order.get("id"), "status": order.get("status"), "total_minor": total, "currency": currency,
            "submitted_for_fulfilment": order.get("status") in SUBMITTED, "charge_verified": False,
            "shipped": order.get("status") in ("partial", "fulfilled")})


register_action(ActionSpec(
    name=DRAFT, permission="draft", risk_tier="R1", capability="fulfillment", input_model=DraftOrder,
    description="Save a Printful draft order for products already in the store, without submitting or paying",
    required_scopes={PROVIDER: ("orders",)}, irreversible=False,
    resources=lambda payload: {"reference": payload.reference, "country": payload.recipient.country_code}))
register_connector(PROVIDER, DRAFT, DraftOrderConnector())
register_action(ActionSpec(
    name=SUBMIT, permission="submit_order", risk_tier="R3", capability="fulfillment", input_model=SubmitOrder,
    description="Submit one Printful draft order for fulfilment, charging at most the approved total",
    required_scopes={PROVIDER: ("orders",)}, irreversible=True,
    resources=lambda payload: {"order": payload.order_id}, amount_minor=lambda payload: payload.max_total_minor))
register_connector(PROVIDER, SUBMIT, SubmitOrderConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Printful's `{code, result}` envelope and its
# `error.reason` body, keeps external ids unique per store, prices orders from seeded variants plus
# a flat shipping charge, and only submits drafts. Error reasons Printful does not document start
# with `simulator_`. Order ids start at 900000001 and every order carries `simulator: true`, so
# nothing here can pass for a Printful order.
# ---------------------------------------------------------------------------------------------

SIM_SHIPPING = Decimal("4.99")


def _envelope(status: int, result: Any) -> httpx.Response:
    return simulator.json_response(status, {"code": status, "result": result})


def _error(status: int, reason: str) -> httpx.Response:
    return simulator.json_response(status, {"code": status, "result": reason, "error": {"reason": reason, "message": reason}})


class PrintfulSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return _error(401, "Unauthorized")
        path, method = request.url.path.rstrip("/"), request.method
        if path == "/orders" and method == "POST":
            return self._create(simulator.body(request), request.url.params, state)
        match = re.fullmatch(r"/orders/(\d+)/confirm", path)
        if match and method == "POST":
            return self._confirm(int(match.group(1)), state)
        match = re.fullmatch(r"/orders/(@?[A-Za-z0-9_\-]+)", path)
        if match and method == "GET":
            order = self._find(match.group(1), state)
            return _envelope(200, order) if order else _error(404, "NotFound")
        return _error(404, "NotFound")

    @staticmethod
    def _find(ref: str, state: simulator.SimState) -> dict[str, Any] | None:
        if ref.startswith("@"):
            return next((row for key, row in state.objects.items() if key.startswith("order:")
                         and row["external_id"] == ref[1:]), None)
        return state.objects.get(f"order:{ref}")

    def _create(self, body: dict[str, Any], params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        external_id = body.get("external_id")
        if external_id is not None and (not isinstance(external_id, str) or not _EXTERNAL_ID.fullmatch(external_id)):
            return _error(400, "BadRequest")
        if external_id and self._find(f"@{external_id}", state):
            return _error(400, "simulator_external_id_taken")
        recipient = body.get("recipient") or {}
        if any(not recipient.get(name) for name in ("name", "address1", "city", "country_code", "zip")):
            return _error(400, "BadRequest")
        items, subtotal = [], Decimal(0)
        for row in body.get("items") or []:
            variant = self._variant(row, state)
            quantity = row.get("quantity")
            if variant is None or not isinstance(quantity, int) or quantity < 1:
                return _error(400, "BadRequest")
            items.append({"id": len(items) + 1, "sync_variant_id": variant["sync_variant_id"],
                          "external_variant_id": variant["external_variant_id"], "quantity": quantity,
                          "price": variant["price"], "name": variant["name"]})
            subtotal += Decimal(variant["price"]) * quantity
        if not items:
            return _error(400, "BadRequest")
        state.counters["order"] = state.counters.get("order", 0) + 1
        order_id = 900_000_000 + state.counters["order"]
        confirm = params.get("confirm", "").lower() in ("1", "true")
        total = subtotal + SIM_SHIPPING
        order = {"id": order_id, "external_id": external_id, "store": 1, "status": "pending" if confirm else "draft",
                 "shipping": body.get("shipping", "STANDARD"), "recipient": recipient, "items": items,
                 "costs": {"currency": state.objects.get("store", {}).get("currency", "USD"), "subtotal": f"{subtotal:.2f}",
                           "shipping": f"{SIM_SHIPPING:.2f}", "tax": "0.00", "vat": "0.00", "total": f"{total:.2f}"},
                 "created": state.counters["order"], "updated": state.counters["order"], "simulator": True}
        state.objects[f"order:{order_id}"] = order
        return _envelope(200, order)

    @staticmethod
    def _variant(row: dict[str, Any], state: simulator.SimState) -> dict[str, Any] | None:
        for key, variant in state.objects.items():
            if not key.startswith("variant:"):
                continue
            if row.get("sync_variant_id") is not None and variant["sync_variant_id"] == row["sync_variant_id"]:
                return variant
            if row.get("external_variant_id") is not None and variant["external_variant_id"] == row["external_variant_id"]:
                return variant
        return None

    def _confirm(self, order_id: int, state: simulator.SimState) -> httpx.Response:
        order = state.objects.get(f"order:{order_id}")
        if order is None:
            return _error(404, "NotFound")
        if order["status"] != "draft":
            return _error(400, "simulator_order_not_a_draft")
        order["status"] = "pending"
        return _envelope(200, order)


def seed_variant(tenant_id: str, *, sync_variant_id: int, external_variant_id: str, price: str, name: str = "Tee",
                 currency: str = "USD") -> None:
    """Put one store product variant into a simulated Printful store. Tests and demos only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        state.objects.setdefault("store", {"currency": currency})
        state.objects[f"variant:{sync_variant_id}"] = {"sync_variant_id": sync_variant_id, "external_variant_id": external_variant_id,
                                                       "price": price, "name": name}


simulator.register(PROVIDER, PrintfulSimulator)
