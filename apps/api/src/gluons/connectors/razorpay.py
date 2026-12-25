"""Razorpay payment links, approved refunds and settlement reconciliation for one merchant account.

Test and live mode share `https://api.razorpay.com`; the key pair decides the mode. Key ids start
with `rzp_test_` or `rzp_live_`, and a key from the wrong mode is refused before any request.
Requests use HTTP Basic auth with the key id and secret.

Each write carries a hash of the gateway key. A payment link uses it as its `reference_id`, which
Razorpay requires to be unique, so a lookup after a lost response finds the earlier link by that
reference. A refund sends it as `X-Refund-Idempotency` and as the refund `receipt`, so Razorpay
itself refuses a duplicate and a lookup finds the earlier refund on the payment.

A payment link is a payment page, not a payment: its readback never proves that a customer paid.
Gluons asks Razorpay not to text or email the customer; the owner shares the link.

Settlement reconciliation only reads. It lists the transactions Razorpay settled on one day or in
one month, totals their credits and debits per settlement, and compares that with the amount each
settlement paid out. Gluons does the arithmetic and labels it so; a difference is shown to the
owner, never corrected. A second read confirms the settled figures did not move in between.

Real Razorpay accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against razorpay.com/docs/api (authentication, payment
links, normal refunds, refund fetches, fetch payment, settlements and settlement reconciliation)
and the API keys dashboard guide.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import date
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.core import sha256_hex, utcnow
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "razorpay"
LINK = "razorpay.payment_link.create"
REFUND = "razorpay.refund.create"
RECONCILE = "razorpay.settlement.reconcile"
LOOKUP_PAGES = 3
RECON_PAGE = 1000  # Razorpay's maximum `count` for settlement reconciliation
RECON_PAGES = 10
SETTLEMENT_READS = 40
_KEY_PREFIX = {"production": "rzp_live_", "sandbox": "rzp_test_", "simulator": simulator.SIM_PREFIX}
_LINK_ID = re.compile(r"^plink_[A-Za-z0-9]{6,40}$")
_REFUND_ID = re.compile(r"^rfnd_[A-Za-z0-9]{6,40}$")
_SETTLEMENT_ID = re.compile(r"^setl_[A-Za-z0-9]{6,40}$")


def _basic(credentials: dict[str, Any]) -> dict[str, str]:
    key_id = credentials.get("key_id") or credentials.get("api_key")
    secret = credentials.get("key_secret")
    if credentials.get("simulator") is True:
        secret = secret or "simulator"
    if not isinstance(key_id, str) or not key_id or not isinstance(secret, str) or not secret:
        raise ProviderError("auth", "The stored Razorpay key pair is incomplete. Reconnect the account.")
    return {"Authorization": "Basic " + base64.b64encode(f"{key_id}:{secret}".encode()).decode()}


RAZORPAY = ProviderAPI(PROVIDER, production="https://api.razorpay.com", sandbox="https://api.razorpay.com", headers=_basic)


def _marker(idempotency_key: str) -> str:
    """40 characters: Razorpay's limit for a payment link reference, and a valid refund idempotency key."""
    return "gluons-" + sha256_hex(idempotency_key)[:33]


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    key_id = credentials.get("key_id") or credentials.get("api_key")
    if not isinstance(key_id, str) or not key_id.startswith(_KEY_PREFIX.get(ctx.environment, "\0")):
        raise ProviderError("auth", "The stored Razorpay key does not match this connection's mode. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return RAZORPAY.call(ctx, method, path, **kwargs)


def _read(ctx: ConnectorContext, path: str) -> dict[str, Any] | None:
    """Razorpay answers 400, not 404, for an id that this account does not hold."""
    try:
        return _call(ctx, "GET", path, allow_404=True)
    except ProviderError as error:
        if error.kind == "permanent" and error.status == 400:
            return None
        raise


class _RazorpayConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return RAZORPAY.client(ctx)


class PaymentLink(BaseModel):
    """One fixed-amount payment page. Partial payments are never enabled."""

    model_config = ConfigDict(extra="forbid")
    amount_minor: int = Field(ge=100, le=99_999_999, description="Smallest currency unit, such as paise")
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    description: str = Field(min_length=1, max_length=2048, pattern=r"^[^\r\n]+$")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")
    callback_url: str | None = Field(default=None, max_length=2000)

    @field_validator("callback_url")
    @classmethod
    def https_only(cls, value: str | None) -> str | None:
        if value is not None and (urlsplit(value).scheme != "https" or not urlsplit(value).hostname):
            raise ValueError("Use an https URL on your own site.")
        return value


class PaymentLinkConnector(_RazorpayConnector):
    def prepare(self, ctx: ConnectorContext, payload: PaymentLink) -> dict:
        _check_key(ctx)
        return {"would_create": "Razorpay payment link (fixed amount, no partial payments)", "amount_minor": payload.amount_minor,
                "currency": payload.currency, "reference": payload.reference, "customer_notified_by_razorpay": False,
                "notice": "A payment link asks a customer to pay. Creating it moves no money, and its readback is not proof of payment."}

    def execute(self, ctx: ConnectorContext, payload: PaymentLink, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        body: dict[str, Any] = {
            "amount": payload.amount_minor, "currency": payload.currency, "accept_partial": False,
            "description": payload.description, "reference_id": marker, "notes": {"gluons_reference": payload.reference},
            "notify": {"sms": False, "email": False}, "reminder_enable": False,
        }
        if payload.callback_url:
            body.update(callback_url=payload.callback_url, callback_method="get")
        return self._result(_call(ctx, "POST", "/v1/payment_links", json=body) or {}, marker)

    def _result(self, link: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _LINK_ID.fullmatch(str(link.get("id", ""))):
            raise ProviderError("ambiguous", "Razorpay did not confirm a payment link id.")
        receipt = {"gluons_key": marker, "status": link.get("status"), "amount": link.get("amount"),
                   "currency": link.get("currency"), "short_url": link.get("short_url")}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(link["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: PaymentLink, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = (_call(ctx, "GET", "/v1/payment_links", params={"reference_id": marker}) or {}).get("payment_links") or []
        matches = [row for row in found if row.get("reference_id") == marker]
        if len(matches) > 1:
            raise ProviderError("ambiguous", "Razorpay holds more than one payment link for this attempt. Reconcile it by hand.")
        return self._result(matches[0], marker, recovered=True) if matches else None

    def verify(self, ctx: ConnectorContext, payload: PaymentLink, result: ProviderResult) -> Readback:
        if not _LINK_ID.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Razorpay payment link identity is invalid.")
        link = _read(ctx, f"/v1/payment_links/{result.provider_object_id}")
        if not link:
            return Readback(found=False, matches=False, mismatches=("payment link not found",))
        expected = {"id": result.provider_object_id, "amount": payload.amount_minor, "currency": payload.currency,
                    "reference_id": result.receipt.get("gluons_key"), "accept_partial": False}
        mismatches = [name for name, value in expected.items() if link.get(name) != value]
        if (link.get("notes") or {}).get("gluons_reference") != payload.reference:
            mismatches.append("notes")
        if link.get("status") not in ("created", "paid"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": link.get("id"), "status": link.get("status"), "amount": link.get("amount"), "currency": link.get("currency"),
            "verified_scope": "payment_link_created", "payment_received_verified": False})


class Refund(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]{6,40}$")
    amount_minor: int = Field(ge=100, le=99_999_999)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


class RefundConnector(_RazorpayConnector):
    def _refundable(self, ctx: ConnectorContext, payload: Refund) -> dict[str, Any]:
        payment = _read(ctx, f"/v1/payments/{payload.payment_id}")
        if not payment:
            raise ProviderError("permanent", "Razorpay has no such payment on this account.")
        amount, refunded = int(payment.get("amount") or 0), int(payment.get("amount_refunded") or 0)
        problems = []
        if payment.get("status") != "captured":
            problems.append("payment_not_captured")
        if payment.get("currency") != payload.currency:
            problems.append("currency_mismatch")
        if payload.amount_minor > amount - refunded:
            problems.append("amount_exceeds_refundable")
        return {"amount": amount, "already_refunded": refunded, "refundable_minor": max(amount - refunded, 0),
                "currency": payment.get("currency"), "method": payment.get("method"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: Refund) -> dict:
        return {"would_refund": payload.model_dump(), "payment": self._refundable(ctx, payload),
                "notice": "A refund returns money from your Razorpay balance to the customer and cannot be undone."}

    def execute(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult:
        check = self._refundable(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Razorpay refund refused before sending: " + ", ".join(check["problems"]) + ".")
        marker = _marker(idempotency_key)
        refund = _call(ctx, "POST", f"/v1/payments/{payload.payment_id}/refund", headers={"X-Refund-Idempotency": marker},
                       json={"amount": payload.amount_minor, "speed": "normal", "receipt": marker,
                             "notes": {"gluons_reference": payload.reference}}) or {}
        return self._result(refund, marker)

    def _result(self, refund: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _REFUND_ID.fullmatch(str(refund.get("id", ""))):
            raise ProviderError("ambiguous", "Razorpay did not confirm a refund id.")
        receipt = {"gluons_key": marker, "status": refund.get("status"), "amount": refund.get("amount"),
                   "currency": refund.get("currency")}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(refund["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: Refund, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        for page in range(LOOKUP_PAGES):
            listing = _call(ctx, "GET", f"/v1/payments/{payload.payment_id}/refunds", params={"count": 100, "skip": page * 100}) or {}
            rows = listing.get("items") or []
            matches = [row for row in rows if row.get("receipt") == marker]
            if len(matches) > 1:
                raise ProviderError("ambiguous", "Razorpay holds more than one refund for this attempt. Reconcile it by hand.")
            if matches:
                return self._result(matches[0], marker, recovered=True)
            if len(rows) < 100:
                return None
        raise ProviderError("ambiguous", "Razorpay lookup is inconclusive. Reconcile the earlier attempt before retrying.")

    def verify(self, ctx: ConnectorContext, payload: Refund, result: ProviderResult) -> Readback:
        if not _REFUND_ID.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Razorpay refund identity is invalid.")
        refund = _read(ctx, f"/v1/payments/{payload.payment_id}/refunds/{result.provider_object_id}")
        if not refund:
            return Readback(found=False, matches=False, mismatches=("refund not found",))
        expected = {"id": result.provider_object_id, "payment_id": payload.payment_id, "amount": payload.amount_minor,
                    "currency": payload.currency, "receipt": result.receipt.get("gluons_key")}
        mismatches = [name for name, value in expected.items() if refund.get(name) != value]
        if refund.get("status") not in ("pending", "processed"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": refund.get("id"), "status": refund.get("status"), "amount": refund.get("amount"),
            "currency": refund.get("currency"), "settled": refund.get("status") == "processed"})


class SettlementReconciliation(BaseModel):
    """One day or one month of settlements, by the date Razorpay settled them."""

    model_config = ConfigDict(extra="forbid")
    year: int = Field(ge=2015, le=2100)
    month: int = Field(ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31, description="Omit to read the whole month")

    @model_validator(mode="after")
    def started(self) -> SettlementReconciliation:
        first = date(self.year, self.month, self.day or 1)  # raises for a day the month does not have
        if first > utcnow().date():
            raise ValueError("Choose a day or month that has already started.")
        return self

    @property
    def period(self) -> str:
        return f"{self.year:04d}-{self.month:02d}" + (f"-{self.day:02d}" if self.day else "")


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _recon_rows(ctx: ConnectorContext, payload: SettlementReconciliation) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"year": payload.year, "month": payload.month, "count": RECON_PAGE}
    if payload.day:
        params["day"] = payload.day
    rows: list[dict[str, Any]] = []
    for page in range(RECON_PAGES):
        body = _call(ctx, "GET", "/v1/settlements/recon/combined", params={**params, "skip": page * RECON_PAGE}) or {}
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise ProviderError("permanent", "Razorpay returned an unexpected settlement report.")
        rows += [row for row in items if isinstance(row, dict)]
        if len(items) < RECON_PAGE:
            return rows
    raise ProviderError("permanent", "This period has more settled transactions than Gluons reads at once. Read one day at a time.")


def _totals() -> dict[str, int]:
    return {"rows": 0, "credit_minor": 0, "debit_minor": 0, "fee_minor": 0, "tax_minor": 0}


def _add(totals: dict[str, int], credit: int, debit: int, fee: int, tax: int) -> None:
    totals["rows"] += 1
    totals["credit_minor"] += credit
    totals["debit_minor"] += debit
    totals["fee_minor"] += fee
    totals["tax_minor"] += tax


def _reconcile(ctx: ConnectorContext, payload: SettlementReconciliation) -> dict[str, Any]:
    rows = _recon_rows(ctx, payload)
    per_settlement: dict[str, dict[str, int]] = {}
    by_type: dict[str, dict[str, int]] = {}
    unsettled, unreadable, on_hold, currencies = _totals(), 0, 0, set()
    for row in rows:
        credit, debit = _whole(row.get("credit")), _whole(row.get("debit"))
        fee, tax = _whole(row.get("fee")), _whole(row.get("tax"))
        if credit is None or debit is None:
            unreadable += 1
            continue
        currencies.add(row.get("currency"))
        on_hold += row.get("on_hold") is True
        figures = (credit, debit, fee or 0, tax or 0)
        _add(by_type.setdefault(str(row.get("type") or "unknown"), _totals()), *figures)
        settlement_id = row.get("settlement_id")
        if row.get("settled") is False or not isinstance(settlement_id, str) or not _SETTLEMENT_ID.fullmatch(settlement_id):
            _add(unsettled, *figures)
            continue
        _add(per_settlement.setdefault(settlement_id, _totals()), *figures)
    if len(per_settlement) > SETTLEMENT_READS:
        raise ProviderError("permanent", "This period has more settlements than Gluons reads at once. Read one day at a time.")
    settlements = []
    for settlement_id in sorted(per_settlement):
        totals, found = per_settlement[settlement_id], _read(ctx, f"/v1/settlements/{settlement_id}")
        net = totals["credit_minor"] - totals["debit_minor"]
        amount = _whole((found or {}).get("amount"))
        settlements.append({
            "id": settlement_id, "found": bool(found), "status": (found or {}).get("status"), "utr": (found or {}).get("utr"),
            "amount_minor": amount, "reported_fees_minor": _whole((found or {}).get("fees")),
            "reported_tax_minor": _whole((found or {}).get("tax")), **totals, "net_of_rows_minor": net,
            "difference_minor": None if amount is None else amount - net})
    problems = []
    if unreadable:
        problems.append("unreadable_rows")
    if any(not row["found"] for row in settlements):
        problems.append("settlement_missing")
    if any(row["difference_minor"] for row in settlements):
        problems.append("unexplained_difference")
    if len(currencies) > 1:
        problems.append("mixed_currencies")
    return {"period": payload.period, "environment": ctx.environment, "read_at": utcnow().isoformat(), "rows": len(rows),
            "currency": next(iter(currencies)) if len(currencies) == 1 else None, "settlements": settlements,
            "by_type": dict(sorted(by_type.items())), "unsettled": unsettled, "on_hold_rows": on_hold,
            "unreadable_rows": unreadable, "problems": problems,
            "basis": "Measured from Razorpay's settled transactions. Gluons computed each difference as the settlement "
                     "amount minus the rows' credits plus their debits; Razorpay's own figures are shown beside it."}


class SettlementReconciliationConnector(_RazorpayConnector):
    def prepare(self, ctx: ConnectorContext, payload: SettlementReconciliation) -> dict[str, Any]:
        return {**_reconcile(ctx, payload), "verified": False}

    def execute(self, ctx: ConnectorContext, payload: SettlementReconciliation, idempotency_key: str) -> ProviderResult:
        return ProviderResult(f"recon:{payload.period}:{sha256_hex(idempotency_key)[:24]}", _reconcile(ctx, payload))

    def lookup(self, ctx: ConnectorContext, payload: SettlementReconciliation, idempotency_key: str) -> ProviderResult | None:
        return None  # A read changes nothing, so reading again is always safe.

    def verify(self, ctx: ConnectorContext, payload: SettlementReconciliation, result: ProviderResult) -> Readback:
        second = _reconcile(ctx, payload)
        now = {row["id"]: row for row in second["settlements"]}
        fields = ("amount_minor", "utr", "rows", "credit_minor", "debit_minor")
        moved = []
        for before in result.receipt.get("settlements") or []:
            if before.get("status") != "processed":
                continue  # Razorpay may still be settling it; only paid-out figures must hold still.
            after = now.get(before.get("id"))
            if after is None or any(after.get(name) != before.get(name) for name in fields):
                moved.append(f"{before.get('id')} changed between reads")
        return Readback(found=True, matches=not moved, mismatches=tuple(sorted(moved)), record={
            "period": second["period"], "settlements": len(second["settlements"]), "problems": second["problems"],
            "read_at": second["read_at"]})


register_action(ActionSpec(
    name=LINK, permission="create_payment_link", risk_tier="R2", capability="payments", input_model=PaymentLink,
    description="Create a fixed-amount Razorpay payment link for one approved charge", required_scopes={PROVIDER: ("read_write",)},
    irreversible=False, resources=lambda payload: {"reference": payload.reference}, amount_minor=lambda payload: payload.amount_minor))
register_connector(PROVIDER, LINK, PaymentLinkConnector())
register_action(ActionSpec(
    name=REFUND, permission="refund", risk_tier="R3", capability="payments", input_model=Refund,
    description="Refund an approved amount of one captured Razorpay payment", required_scopes={PROVIDER: ("read_write",)},
    irreversible=True, resources=lambda payload: {"payment": payload.payment_id}, amount_minor=lambda payload: payload.amount_minor))
register_connector(PROVIDER, REFUND, RefundConnector())
register_action(ActionSpec(
    name=RECONCILE, permission="read", risk_tier="R0", capability="payments", input_model=SettlementReconciliation,
    is_write=False, description="Read one day or month of Razorpay settlements and reconcile them against their transactions"))
register_connector(PROVIDER, RECONCILE, SettlementReconciliationConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Razorpay's object shapes and its error body
# (`error.code` BAD_REQUEST_ERROR), refuses a reused payment link reference or refund receipt,
# replays a refund idempotency key used with the same body and refuses one reused with another.
# `simulate_settlement` plays Razorpay settling captured payments and refunds on a given day, with
# a fee that includes 18% GST, and the reconciliation report lists those rows by settlement date.
# Every id carries `sim` and links point at a reserved `.invalid` host, so nothing here can pass for
# a Razorpay object.
# ---------------------------------------------------------------------------------------------

SIM_LINK_HOST = "https://simulator.gluons.invalid/razorpay/"


def _bad_request(field: str | None = None) -> httpx.Response:
    error: dict[str, Any] = {"code": "BAD_REQUEST_ERROR", "description": "Simulated validation failure.", "source": "NA",
                             "step": "NA", "reason": "input_validation_failed", "metadata": {}}
    if field:
        error["field"] = field
    return simulator.json_response(400, {"error": error})


def _tick(state: simulator.SimState) -> int:
    state.counters["clock"] = state.counters.get("clock", 0) + 1
    return state.counters["clock"]


class RazorpaySimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        path, method = request.url.path.rstrip("/"), request.method
        if method == "POST" and path == "/v1/payment_links":
            return self._create_link(simulator.body(request), state)
        match = re.fullmatch(r"/v1/payments/(pay_[A-Za-z0-9]+)/refund", path)
        if method == "POST" and match:
            return self._idempotent_refund(request, match.group(1), state)
        if method != "GET":
            return _bad_request()
        if path == "/v1/settlements/recon/combined":
            return self._recon(request.url.params, state)
        if path == "/v1/disputes":
            count, skip = int(request.url.params.get("count", 10)), int(request.url.params.get("skip", 0))
            rows = sorted(self._all(state, "disp"), key=lambda row: row["created_at"], reverse=True)
            return simulator.json_response(200, {"entity": "collection", "has_more": len(rows) > skip + count, "items": rows[skip:skip + count]})
        if path == "/v1/payment_links":
            reference = request.url.params.get("reference_id")
            rows = [row for row in self._all(state, "plink") if not reference or row["reference_id"] == reference]
            return simulator.json_response(200, {"payment_links": rows})
        match = re.fullmatch(r"/v1/payments/(pay_[A-Za-z0-9]+)/refunds(?:/(rfnd_[A-Za-z0-9]+))?", path)
        if match:
            return self._refunds(match.group(1), match.group(2), request.url.params, state)
        for prefix, kind in (("/v1/payment_links/", "plink"), ("/v1/payments/", "pay"), ("/v1/settlements/", "setl")):
            if path.startswith(prefix):
                row = state.objects.get(f"{kind}:{path[len(prefix):]}")
                # Razorpay reports an id this account does not hold as a bad request.
                return simulator.json_response(200, row) if row else _bad_request("id")
        return _bad_request()

    @staticmethod
    def _all(state: simulator.SimState, kind: str) -> list[dict[str, Any]]:
        return [row for key, row in state.objects.items() if key.startswith(f"{kind}:")]

    def _create_link(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        amount, reference = body.get("amount"), body.get("reference_id")
        if not isinstance(amount, int) or amount < 100:
            return _bad_request("amount")
        if reference is not None and (not isinstance(reference, str) or len(reference) > 40):
            return _bad_request("reference_id")
        if reference and any(row["reference_id"] == reference for row in self._all(state, "plink")):
            return _bad_request("reference_id")
        if body.get("callback_url") and body.get("callback_method") != "get":
            return _bad_request("callback_method")
        notes = body.get("notes") or {}
        if len(notes) > 15 or any(len(str(value)) > 256 for value in notes.values()):
            return _bad_request("notes")
        link_id = state.next_id("plink").replace("_sim", "_Sim")
        link = {"id": link_id, "amount": amount, "amount_paid": 0, "currency": body.get("currency", "INR"),
                "accept_partial": body.get("accept_partial", False), "description": body.get("description"),
                "reference_id": reference, "notes": notes, "notify": body.get("notify"), "status": "created",
                "callback_url": body.get("callback_url"), "callback_method": body.get("callback_method"), "payments": None,
                "short_url": SIM_LINK_HOST + link_id, "created_at": _tick(state)}
        state.objects[f"plink:{link_id}"] = link
        return simulator.json_response(200, link)

    def _idempotent_refund(self, request: httpx.Request, payment_id: str, state: simulator.SimState) -> httpx.Response:
        key = request.headers.get("x-refund-idempotency")
        if key is not None and not re.fullmatch(r"[A-Za-z0-9_\-]{10,}", key):
            return _bad_request("X-Refund-Idempotency")
        fingerprint = hashlib.sha256(request.url.path.encode() + request.content).hexdigest()
        if key:
            earlier = state.objects.get(f"idem:{key}")
            if earlier is not None:
                if earlier["fingerprint"] != fingerprint:
                    return simulator.json_response(409, {"error": {"code": "BAD_REQUEST_ERROR", "reason": "idempotency_conflict"}})
                return httpx.Response(earlier["status"], content=earlier["body"], headers={"content-type": "application/json"})
        response = self._create_refund(simulator.body(request), payment_id, state)
        if key and response.status_code < 500:
            state.objects[f"idem:{key}"] = {"fingerprint": fingerprint, "status": response.status_code, "body": response.content}
        return response

    def _create_refund(self, body: dict[str, Any], payment_id: str, state: simulator.SimState) -> httpx.Response:
        payment = state.objects.get(f"pay:{payment_id}")
        if payment is None:
            return _bad_request("id")
        if payment["status"] != "captured":
            return _bad_request("payment_id")
        remaining = payment["amount"] - payment["amount_refunded"]
        amount = body.get("amount", remaining)
        if not isinstance(amount, int) or amount < 1 or amount > remaining:
            return _bad_request("amount")
        receipt = body.get("receipt")
        if receipt and any(row["receipt"] == receipt and row["payment_id"] == payment_id for row in self._all(state, "rfnd")):
            return _bad_request("receipt")
        refund_id = state.next_id("rfnd").replace("_sim", "_Sim")
        refund = {"id": refund_id, "entity": "refund", "amount": amount, "currency": payment["currency"], "payment_id": payment_id,
                  "notes": body.get("notes") or {}, "receipt": receipt, "status": "processed", "speed_requested": body.get("speed", "normal"),
                  "speed_processed": "normal", "created_at": _tick(state)}
        state.objects[f"rfnd:{refund_id}"] = refund
        payment["amount_refunded"] += amount
        payment["refund_status"] = "full" if payment["amount_refunded"] == payment["amount"] else "partial"
        if payment["refund_status"] == "full":
            payment["status"] = "refunded"
        return simulator.json_response(200, refund)

    def _recon(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        try:
            year, month = int(params["year"]), int(params["month"])
            day = int(params["day"]) if params.get("day") else None
            count, skip = int(params.get("count", 10)), int(params.get("skip", 0))
        except (KeyError, ValueError):
            return _bad_request("year")
        if not 1 <= count <= 1000 or skip < 0:
            return _bad_request("count")
        prefix = f"{year:04d}-{month:02d}" + (f"-{day:02d}" if day else "")
        rows = sorted((row for key, row in state.objects.items() if key.startswith("recon:") and row["_day"].startswith(prefix)),
                      key=lambda row: (row["settled_at"], row["entity_id"]))[skip:skip + count]
        items = [{name: value for name, value in row.items() if name != "_day"} for row in rows]
        return simulator.json_response(200, {"entity": "collection", "count": len(items), "items": items})

    def _refunds(self, payment_id: str, refund_id: str | None, params: httpx.QueryParams,
                 state: simulator.SimState) -> httpx.Response:
        if f"pay:{payment_id}" not in state.objects:
            return _bad_request("id")
        rows = [row for row in self._all(state, "rfnd") if row["payment_id"] == payment_id]
        if refund_id:
            row = next((row for row in rows if row["id"] == refund_id), None)
            return simulator.json_response(200, row) if row else _bad_request("id")
        count, skip = int(params.get("count", 10)), int(params.get("skip", 0))
        if not 1 <= count <= 100 or skip < 0:
            return _bad_request("count")
        rows = sorted(rows, key=lambda row: row["created_at"], reverse=True)[skip:skip + count]
        return simulator.json_response(200, {"entity": "collection", "count": len(rows), "items": rows})


def simulate_dispute(tenant_id: str, payment_id: str, *, status: str = "open", phase: str = "chargeback") -> str:
    """Play the customer's bank raising a dispute. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        payment, dispute_id = state.objects[f"pay:{payment_id}"], state.next_id("disp").replace("_sim", "_Sim")
        state.objects[f"disp:{dispute_id}"] = {
            "id": dispute_id, "entity": "dispute", "payment_id": payment_id, "amount": payment["amount"], "currency": payment["currency"],
            "status": status, "phase": phase, "created_at": _tick(state)}
        return dispute_id


def simulate_customer_payment(tenant_id: str, link_id: str, *, method: str = "upi", email: str = "buyer@example.test") -> dict[str, Any]:
    """Play the customer who pays a simulated payment link. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        link = state.objects.get(f"plink:{link_id}")
        if link is None or link["status"] != "created":
            raise ValueError("That simulated payment link is not open.")
        payment_id = state.next_id("pay").replace("_sim", "_Sim")
        payment = {"id": payment_id, "entity": "payment", "amount": link["amount"], "currency": link["currency"],
                   "status": "captured", "captured": True, "method": method, "amount_refunded": 0, "refund_status": None,
                   "email": email, "notes": {}, "created_at": _tick(state)}
        state.objects[f"pay:{payment_id}"] = payment
        link.update(status="paid", amount_paid=link["amount"],
                    payments=[{"payment_id": payment_id, "amount": link["amount"], "status": "captured", "method": method}])
        return json.loads(json.dumps(payment))


def simulate_settlement(tenant_id: str, on: date, *, fee_bps: int = 200) -> str:
    """Play Razorpay settling every unsettled captured payment and processed refund on `on`.

    Tests and demos only; no API path. The fee is `fee_bps` of the payment plus 18% GST on it, and is
    taken from the payment's credit, as Razorpay's reconciliation rows show it.
    """
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        settlement_id = state.next_id("setl").replace("_sim", "_Sim")
        utr = f"SIMUTR{state.counters['setl']:010d}"
        settled_at, rows = _tick(state), []
        for key, row in list(state.objects.items()):
            if f"settled:{row.get('id')}" in state.objects:
                continue
            if key.startswith("pay:") and row.get("captured"):
                base = row["amount"] * fee_bps // 10_000
                tax = base * 18 // 100
                rows.append({"entity_id": row["id"], "type": "payment", "credit": row["amount"] - base - tax, "debit": 0,
                             "amount": row["amount"], "fee": base + tax, "tax": tax, "payment_id": row["id"],
                             "method": row.get("method"), "currency": row["currency"]})
            elif key.startswith("rfnd:") and row.get("status") == "processed":
                rows.append({"entity_id": row["id"], "type": "refund", "credit": 0, "debit": row["amount"], "amount": row["amount"],
                             "fee": 0, "tax": 0, "payment_id": row["payment_id"], "method": None, "currency": row["currency"]})
        if not rows:
            raise ValueError("Nothing in the simulated account is waiting to settle.")
        for row in rows:
            state.objects[f"settled:{row['entity_id']}"] = {"id": row["entity_id"]}
            state.objects[f"recon:{row['entity_id']}"] = {
                **row, "description": None, "on_hold": False, "settled": True, "created_at": settled_at - 1,
                "settled_at": settled_at, "posted_at": None, "credit_type": "default", "settlement_id": settlement_id,
                "settlement_utr": utr, "order_id": None, "order_receipt": None, "dispute_id": None, "_day": on.isoformat()}
        state.objects[f"setl:{settlement_id}"] = {
            "id": settlement_id, "entity": "settlement", "status": "processed", "utr": utr, "created_at": settled_at,
            "amount": sum(row["credit"] - row["debit"] for row in rows), "fees": sum(row["fee"] for row in rows),
            "tax": sum(row["tax"] for row in rows)}
        return settlement_id


simulator.register(PROVIDER, RazorpaySimulator)
