"""Stripe hosted checkout and approved refunds for one connected account.

Production and test mode share `https://api.stripe.com`; the key decides the mode, so a sandbox
connection must hold a test key and a production connection a live key, and every readback checks
`livemode`. A Connect platform reaches a connected account with the `Stripe-Account` header.
Writes carry the gateway key as Stripe's `Idempotency-Key` and a hash of it in metadata, so a
lookup after a lost response can find the earlier attempt by listing, without writing again.

A checkout session is a payment page, not a payment: its readback proves the page exists with the
approved amount, never that a customer paid. Payment arrives later as a signed webhook, which is
itself only a prompt to read the provider again. Real Stripe accounts cannot be connected yet (the
Connect OAuth flow and platform key are configuration still to come), so today these actions run
only against the offline simulator below. Facts checked 2026-12-11 against
docs.stripe.com/api/checkout/sessions/list, /api/refunds/list and /api/idempotent_requests.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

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

PROVIDER = "stripe"
CHECKOUT = "stripe.checkout.create_session"
REFUND = "stripe.refund.create"
STRIPE = ProviderAPI(PROVIDER, production="https://api.stripe.com", sandbox="https://api.stripe.com",
                     idempotency_header="Idempotency-Key")
LOOKUP_PAGES = 3
_KEY_PREFIX = {"production": ("sk_live_", "rk_live_"), "sandbox": ("sk_test_", "rk_test_"), "simulator": (simulator.SIM_PREFIX,)}
_ACCOUNT = re.compile(r"^acct_[A-Za-z0-9]{6,64}$")
_SESSION = re.compile(r"^cs_[A-Za-z0-9_]{6,250}$")
_REFUND_ID = re.compile(r"^re_[A-Za-z0-9_]{6,250}$")


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:40]


def _headers(ctx: ConnectorContext) -> dict[str, str]:
    """Refuse a key from the wrong mode before any request leaves, and address the connected account."""
    credentials = ctx.credentials()
    key = credentials.get("access_token") or credentials.get("api_key")
    if not isinstance(key, str) or not key.startswith(_KEY_PREFIX.get(ctx.environment, ("\0",))):
        raise ProviderError("auth", "The stored Stripe key does not match this connection's mode. Reconnect the account.")
    account = (ctx.metadata or {}).get("stripe_account")
    if account is None:
        return {}
    if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
        raise ProviderError("permanent", "The connected Stripe account id is invalid.")
    return {"Stripe-Account": account}


def _get(ctx: ConnectorContext, path: str, params: dict[str, Any] | None = None, *, allow_404: bool = False) -> Any:
    return STRIPE.call(ctx, "GET", path, params=params, headers=_headers(ctx), allow_404=allow_404)


def _expected_livemode(ctx: ConnectorContext) -> bool:
    return ctx.environment == "production"


def _find(ctx: ConnectorContext, path: str, params: dict[str, Any], marker: str) -> dict[str, Any] | None:
    """Scan a bounded number of newest-first pages for the object carrying our marker."""
    cursor: str | None = None
    for _ in range(LOOKUP_PAGES):
        page = _get(ctx, path, {**params, "limit": 100, **({"starting_after": cursor} if cursor else {})}) or {}
        rows = page.get("data") or []
        matches = [row for row in rows if (row.get("metadata") or {}).get("gluons_key") == marker]
        if len(matches) > 1:
            raise ProviderError("ambiguous", "Stripe holds more than one object for this attempt. Reconcile it by hand.")
        if matches:
            return matches[0]
        if not page.get("has_more") or not rows:
            return None
        cursor = rows[-1].get("id")
    raise ProviderError("ambiguous", "Stripe lookup is inconclusive. Reconcile the earlier attempt before retrying.")


def account_status(ctx: ConnectorContext) -> dict[str, Any]:
    """Capability readback for the connected account. Read only."""
    account = _get(ctx, "/v1/account") or {}
    return {"id": account.get("id"), "charges_enabled": account.get("charges_enabled") is True,
            "payouts_enabled": account.get("payouts_enabled") is True, "details_submitted": account.get("details_submitted") is True}


class _StripeConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return STRIPE.client(ctx)


class CheckoutSession(BaseModel):
    """One hosted payment page for a single product line."""

    model_config = ConfigDict(extra="forbid")
    product_name: str = Field(min_length=1, max_length=250, pattern=r"^[^\r\n]+$")
    unit_amount_minor: int = Field(ge=1, le=99_999_999)
    quantity: int = Field(default=1, ge=1, le=999)
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")
    success_url: str = Field(max_length=2000)
    cancel_url: str | None = Field(default=None, max_length=2000)

    @field_validator("success_url", "cancel_url")
    @classmethod
    def https_only(cls, value: str | None) -> str | None:
        if value is not None and (urlsplit(value).scheme != "https" or not urlsplit(value).hostname):
            raise ValueError("Use an https URL on your own site.")
        return value

    @property
    def total_minor(self) -> int:
        return self.unit_amount_minor * self.quantity


class CheckoutConnector(_StripeConnector):
    def prepare(self, ctx: ConnectorContext, payload: CheckoutSession) -> dict:
        status = account_status(ctx)
        return {"would_create": "Stripe hosted checkout session (one-time payment)", "amount_minor": payload.total_minor,
                "currency": payload.currency, "reference": payload.reference, "account": status,
                "notice": "A checkout page asks a customer to pay. Creating it moves no money, and its readback is not proof of payment."}

    def execute(self, ctx: ConnectorContext, payload: CheckoutSession, idempotency_key: str) -> ProviderResult:
        if not account_status(ctx)["charges_enabled"]:
            raise ProviderError("permanent", "This Stripe account cannot accept charges yet. Finish its Stripe onboarding first.")
        marker = _marker(idempotency_key)
        data = {
            "mode": "payment", "client_reference_id": payload.reference, "success_url": payload.success_url,
            "line_items[0][quantity]": str(payload.quantity),
            "line_items[0][price_data][currency]": payload.currency.lower(),
            "line_items[0][price_data][unit_amount]": str(payload.unit_amount_minor),
            "line_items[0][price_data][product_data][name]": payload.product_name,
            "metadata[gluons_key]": marker,
        }
        if payload.cancel_url:
            data["cancel_url"] = payload.cancel_url
        session = STRIPE.call(ctx, "POST", "/v1/checkout/sessions", data=data, idempotency_key=idempotency_key,
                              headers=_headers(ctx)) or {}
        return self._result(session, marker)

    def _result(self, session: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _SESSION.fullmatch(str(session.get("id", ""))):
            raise ProviderError("ambiguous", "Stripe did not confirm a checkout session id.")
        receipt = {"gluons_key": marker, "status": session.get("status"), "payment_status": session.get("payment_status"),
                   "amount_total": session.get("amount_total"), "currency": session.get("currency"),
                   "livemode": session.get("livemode"), "checkout_url": session.get("url"), "expires_at": session.get("expires_at")}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(session["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: CheckoutSession, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = _find(ctx, "/v1/checkout/sessions", {}, marker)
        return self._result(found, marker, recovered=True) if found else None

    def verify(self, ctx: ConnectorContext, payload: CheckoutSession, result: ProviderResult) -> Readback:
        if not _SESSION.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Stripe checkout session identity is invalid.")
        session = _get(ctx, f"/v1/checkout/sessions/{result.provider_object_id}", allow_404=True)
        if not session:
            return Readback(found=False, matches=False, mismatches=("checkout session not found",))
        expected = {"id": result.provider_object_id, "mode": "payment", "amount_total": payload.total_minor,
                    "currency": payload.currency.lower(), "client_reference_id": payload.reference,
                    "livemode": _expected_livemode(ctx), "success_url": payload.success_url}
        mismatches = [name for name, value in expected.items() if session.get(name) != value]
        if (session.get("metadata") or {}).get("gluons_key") != result.receipt.get("gluons_key"):
            mismatches.append("metadata")
        if session.get("status") not in ("open", "complete"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": session.get("id"), "status": session.get("status"), "payment_status": session.get("payment_status"),
            "amount_total": session.get("amount_total"), "currency": session.get("currency"), "livemode": session.get("livemode"),
            "verified_scope": "checkout_session_created", "payment_received_verified": False})


class Refund(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_intent: str = Field(pattern=r"^pi_[A-Za-z0-9_]{6,250}$")
    amount_minor: int = Field(ge=1, le=99_999_999)
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reason: Literal["duplicate", "fraudulent", "requested_by_customer"] = "requested_by_customer"


class RefundConnector(_StripeConnector):
    def _refundable(self, ctx: ConnectorContext, payload: Refund) -> dict[str, Any]:
        intent = _get(ctx, f"/v1/payment_intents/{payload.payment_intent}", allow_404=True)
        if not intent:
            raise ProviderError("permanent", "Stripe has no such payment on this account.")
        refunds = _get(ctx, "/v1/refunds", {"payment_intent": payload.payment_intent, "limit": 100}) or {}
        if refunds.get("has_more"):
            raise ProviderError("permanent", "This payment has too many refunds to check automatically. Review it in Stripe.")
        refunded = sum(int(row.get("amount") or 0) for row in refunds.get("data") or []
                       if row.get("status") in ("succeeded", "pending", "requires_action"))
        received = int(intent.get("amount_received") or 0)
        problems = []
        if intent.get("status") != "succeeded":
            problems.append("payment_not_succeeded")
        if intent.get("currency") != payload.currency.lower():
            problems.append("currency_mismatch")
        if intent.get("livemode") is not _expected_livemode(ctx):
            problems.append("mode_mismatch")
        if payload.amount_minor > received - refunded:
            problems.append("amount_exceeds_refundable")
        return {"amount_received": received, "already_refunded": refunded, "refundable_minor": max(received - refunded, 0),
                "currency": intent.get("currency"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: Refund) -> dict:
        return {"would_refund": payload.model_dump(), "payment": self._refundable(ctx, payload),
                "notice": "A refund returns money to the customer and cannot be undone."}

    def execute(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult:
        check = self._refundable(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Stripe refund refused before sending: " + ", ".join(check["problems"]) + ".")
        marker = _marker(idempotency_key)
        refund = STRIPE.call(ctx, "POST", "/v1/refunds", idempotency_key=idempotency_key, headers=_headers(ctx), data={
            "payment_intent": payload.payment_intent, "amount": str(payload.amount_minor), "reason": payload.reason,
            "metadata[gluons_key]": marker}) or {}
        return self._result(refund, marker)

    def _result(self, refund: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _REFUND_ID.fullmatch(str(refund.get("id", ""))):
            raise ProviderError("ambiguous", "Stripe did not confirm a refund id.")
        receipt = {"gluons_key": marker, "status": refund.get("status"), "amount": refund.get("amount"),
                   "currency": refund.get("currency")}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(refund["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = _find(ctx, "/v1/refunds", {"payment_intent": payload.payment_intent}, marker)
        return self._result(found, marker, recovered=True) if found else None

    def verify(self, ctx: ConnectorContext, payload: Refund, result: ProviderResult) -> Readback:
        if not _REFUND_ID.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Stripe refund identity is invalid.")
        refund = _get(ctx, f"/v1/refunds/{result.provider_object_id}", allow_404=True)
        if not refund:
            return Readback(found=False, matches=False, mismatches=("refund not found",))
        expected = {"id": result.provider_object_id, "payment_intent": payload.payment_intent,
                    "amount": payload.amount_minor, "currency": payload.currency.lower()}
        mismatches = [name for name, value in expected.items() if refund.get(name) != value]
        if (refund.get("metadata") or {}).get("gluons_key") != result.receipt.get("gluons_key"):
            mismatches.append("metadata")
        if refund.get("status") not in ("succeeded", "pending"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": refund.get("id"), "status": refund.get("status"), "amount": refund.get("amount"),
            "currency": refund.get("currency"), "settled": refund.get("status") == "succeeded"})


register_action(ActionSpec(
    name=CHECKOUT, permission="create_payment_link", risk_tier="R2", capability="payments", input_model=CheckoutSession,
    description="Create a Stripe hosted checkout page for one approved product line",
    required_scopes={PROVIDER: ("read_write",)}, irreversible=False,
    resources=lambda payload: {"reference": payload.reference}, amount_minor=lambda payload: payload.total_minor))
register_connector(PROVIDER, CHECKOUT, CheckoutConnector())
register_action(ActionSpec(
    name=REFUND, permission="refund", risk_tier="R3", capability="payments", input_model=Refund,
    description="Refund an approved amount of one Stripe payment", required_scopes={PROVIDER: ("read_write",)},
    irreversible=True, resources=lambda payload: {"payment": payload.payment_intent}, amount_minor=lambda payload: payload.amount_minor))
register_connector(PROVIDER, REFUND, RefundConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Stripe's response shapes and error codes,
# replays a reused Idempotency-Key and refuses one reused with different parameters. Every id
# carries `sim`, every object `livemode: false`, and checkout pages point at a reserved
# `.invalid` host, so nothing it returns can pass for a real Stripe object.
# ---------------------------------------------------------------------------------------------

SIM_CHECKOUT_HOST = "https://simulator.gluons.invalid/stripe/checkout/"


def _error(status: int, kind: str, code: str) -> httpx.Response:
    return simulator.json_response(status, {"error": {"type": kind, "code": code}})


def _missing() -> httpx.Response:
    return _error(404, "invalid_request_error", "resource_missing")


def _listing(rows: list[dict[str, Any]], params: httpx.QueryParams) -> httpx.Response:
    rows = sorted(rows, key=lambda row: row["created"], reverse=True)
    if params.get("starting_after"):
        ids = [row["id"] for row in rows]
        if params["starting_after"] not in ids:
            return _missing()
        rows = rows[ids.index(params["starting_after"]) + 1:]
    limit = max(1, min(int(params.get("limit", 10)), 100))
    return simulator.json_response(200, {"object": "list", "data": rows[:limit], "has_more": len(rows) > limit})


def _metadata(form: dict[str, str]) -> dict[str, str]:
    return {key[len("metadata["):-1]: value for key, value in form.items() if key.startswith("metadata[") and key.endswith("]")}


class StripeSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        path, method = request.url.path, request.method
        if method == "POST":
            return self._idempotent(request, state)
        if path == "/v1/account":
            return simulator.json_response(200, self._account(state))
        if path == "/v1/checkout/sessions":
            return _listing(self._all(state, "cs"), request.url.params)
        if path == "/v1/refunds":
            intent = request.url.params.get("payment_intent")
            if intent and f"pi:{intent}" not in state.objects:
                return _missing()
            return _listing([row for row in self._all(state, "re") if not intent or row["payment_intent"] == intent],
                            request.url.params)
        if path == "/v1/disputes":
            intent = request.url.params.get("payment_intent")
            return _listing([row for row in self._all(state, "du") if not intent or row["payment_intent"] == intent], request.url.params)
        for prefix, kind in (("/v1/checkout/sessions/", "cs"), ("/v1/payment_intents/", "pi"), ("/v1/refunds/", "re")):
            if path.startswith(prefix):
                row = state.objects.get(f"{kind}:{path[len(prefix):]}")
                return simulator.json_response(200, row) if row else _missing()
        return _missing()

    def _account(self, state: simulator.SimState) -> dict[str, Any]:
        return state.objects.setdefault("account", {
            "id": "acct_sim000001", "object": "account", "charges_enabled": True, "payouts_enabled": True,
            "details_submitted": True, "livemode": False})

    @staticmethod
    def _all(state: simulator.SimState, kind: str) -> list[dict[str, Any]]:
        return [row for key, row in state.objects.items() if key.startswith(f"{kind}:")]

    def _idempotent(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        key = request.headers.get("idempotency-key")
        fingerprint = hashlib.sha256(request.method.encode() + request.url.path.encode() + request.content).hexdigest()
        if key:
            earlier = state.objects.get(f"idem:{key}")
            if earlier is not None:
                if earlier["fingerprint"] != fingerprint:
                    return _error(400, "idempotency_error", "idempotency_key_in_use")
                return httpx.Response(earlier["status"], content=earlier["body"], headers={"content-type": "application/json",
                                                                                          "idempotent-replayed": "true"})
        response = self._write(request, state)
        if key and response.status_code < 500:
            state.objects[f"idem:{key}"] = {"fingerprint": fingerprint, "status": response.status_code, "body": response.content}
        return response

    def _write(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        form = simulator.body(request)
        if request.url.path == "/v1/checkout/sessions":
            return self._create_session(form, state)
        if request.url.path == "/v1/refunds":
            return self._create_refund(form, state)
        return _missing()

    def _create_session(self, form: dict[str, str], state: simulator.SimState) -> httpx.Response:
        required = ("mode", "success_url", "line_items[0][quantity]", "line_items[0][price_data][currency]",
                    "line_items[0][price_data][unit_amount]", "line_items[0][price_data][product_data][name]")
        if any(not form.get(name) for name in required):
            return _error(400, "invalid_request_error", "parameter_missing")
        if form["mode"] != "payment":
            return _error(400, "invalid_request_error", "parameter_invalid_string")
        try:
            quantity, unit = int(form["line_items[0][quantity]"]), int(form["line_items[0][price_data][unit_amount]"])
        except ValueError:
            return _error(400, "invalid_request_error", "parameter_invalid_integer")
        session_id = state.next_id("cs")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        session = {
            "id": session_id, "object": "checkout.session", "mode": "payment", "status": "open", "payment_status": "unpaid",
            "amount_total": unit * quantity, "currency": form["line_items[0][price_data][currency]"],
            "client_reference_id": form.get("client_reference_id"), "success_url": form["success_url"],
            "cancel_url": form.get("cancel_url"), "metadata": _metadata(form), "livemode": False, "payment_intent": None,
            "url": SIM_CHECKOUT_HOST + session_id, "created": state.counters["clock"], "expires_at": None,
            "line_items_preview": [{"name": form["line_items[0][price_data][product_data][name]"], "quantity": quantity,
                                    "unit_amount": unit}],
        }
        state.objects[f"cs:{session_id}"] = session
        return simulator.json_response(200, session)

    def _create_refund(self, form: dict[str, str], state: simulator.SimState) -> httpx.Response:
        intent = state.objects.get(f"pi:{form.get('payment_intent', '')}")
        if intent is None:
            return _missing()
        try:
            amount = int(form.get("amount") or intent["amount_received"])
        except ValueError:
            return _error(400, "invalid_request_error", "parameter_invalid_integer")
        refunded = sum(row["amount"] for row in self._all(state, "re") if row["payment_intent"] == intent["id"])
        if refunded >= intent["amount_received"]:
            return _error(400, "invalid_request_error", "charge_already_refunded")
        if amount > intent["amount_received"] - refunded:
            return _error(400, "invalid_request_error", "amount_too_large")
        refund_id = state.next_id("re")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        refund = {"id": refund_id, "object": "refund", "amount": amount, "currency": intent["currency"],
                  "payment_intent": intent["id"], "reason": form.get("reason"), "status": "succeeded",
                  "metadata": _metadata(form), "created": state.counters["clock"]}
        state.objects[f"re:{refund_id}"] = refund
        return simulator.json_response(200, refund)


def simulate_customer_payment(tenant_id: str, session_id: str, *, email: str = "buyer@example.test", name: str = "Simulated buyer") -> dict[str, Any]:
    """Play the customer who pays a simulated checkout page. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        session = state.objects.get(f"cs:{session_id}")
        if session is None or session["status"] != "open":
            raise ValueError("That simulated checkout session is not open.")
        intent_id = state.next_id("pi")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        total, fee = session["amount_total"], session["amount_total"] * 29 // 1_000 + 30
        intent = {"id": intent_id, "object": "payment_intent", "status": "succeeded", "amount": total,
                  "amount_received": total, "currency": session["currency"], "livemode": False,
                  "metadata": {}, "created": state.counters["clock"],
                  # Shown expanded, as Gluons asks for it.
                  "latest_charge": {"id": intent_id.replace("pi_", "ch_"), "object": "charge", "amount_captured": total, "balance_transaction": {
                      "id": intent_id.replace("pi_", "txn_"), "amount": total, "fee": fee, "net": total - fee,
                      "currency": session["currency"], "status": "pending"}}}
        state.objects[f"pi:{intent_id}"] = intent
        session.update(status="complete", payment_status="paid", payment_intent=intent_id,
                       customer_details={"email": email, "name": name})
        return json.loads(json.dumps(session))


def simulate_dispute(tenant_id: str, payment_intent: str, *, status: str = "needs_response", amount: int | None = None) -> str:
    """Play the customer's bank opening a dispute. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        intent = state.objects[f"pi:{payment_intent}"]
        dispute_id = state.next_id("du")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        state.objects[f"du:{dispute_id}"] = {
            "id": dispute_id, "object": "dispute", "amount": amount or intent["amount_received"], "currency": intent["currency"],
            "payment_intent": payment_intent, "status": status, "reason": "product_not_received", "livemode": False,
            "created": state.counters["clock"]}
        return dispute_id


def set_simulated(tenant_id: str, kind: str, object_id: str, **values: Any) -> None:
    """Play Stripe changing an object later: a refund that fails, a dispute that ends. No API path."""
    simulator.state(PROVIDER, tenant_id).objects[f"{kind}:{object_id}"].update(values)


def release_funds(tenant_id: str) -> None:
    """Play Stripe making earlier payments available in the balance. Tests and demos only; no API path."""
    for key, row in simulator.state(PROVIDER, tenant_id).objects.items():
        if key.startswith("pi:"):
            row["latest_charge"]["balance_transaction"]["status"] = "available"


simulator.register(PROVIDER, StripeSimulator)
