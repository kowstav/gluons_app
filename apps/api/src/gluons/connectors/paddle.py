"""Paddle Billing checkout transactions, refund requests and subscription changes for one seller account.

Paddle is the merchant of record: it sells to the customer, adds and remits sales tax, and pays the
seller out. Production and sandbox are separate hosts. Keys made since May 2025 name their
environment (`pdl_live_apikey_`, `pdl_sdbx_apikey_`), and a key that names the other environment is
refused before any request. Older keys carry no prefix and only work on the host they belong to.

Paddle has no idempotency header. A transaction carries a hash of the gateway key in `custom_data`
and a refund carries it at the end of its required `reason`, so a lookup after a lost response finds
the earlier attempt by listing, without writing again.

A checkout transaction is a payment page, not a payment, and a refund is a request: Paddle reviews
most live refunds, so readback reports `pending_approval` as it is and never as money returned.

Subscriptions can be paused or canceled now or at the next billing date, and a scheduled pause,
cancel or resume can be removed. Paddle refuses a pause or cancel within 30 minutes of the next
billing date and while another change is scheduled, so Gluons checks both before sending. A
canceled subscription cannot be reinstated, so canceling is R3. Resuming and changing items are not
offered, because both can charge the customer at once; the owner does those in Paddle. These calls
take no idempotency key either, but each is safe to repeat only while the subscription is still in
its earlier state, so a lookup reads the subscription and resends only if nothing changed.

Real Paddle accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against developer.paddle.com (create and list
transactions, create and list adjustments, get price, get, pause, resume and cancel subscription
and their guides, errors, rate limits, pagination, versioning).
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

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

PROVIDER = "paddle"
CHECKOUT = "paddle.checkout.create_transaction"
REFUND = "paddle.refund.request"
PAUSE = "paddle.subscription.pause"
CANCEL = "paddle.subscription.cancel"
UNDO_CHANGE = "paddle.subscription.remove_scheduled_change"
# Paddle refuses to pause or cancel this close to the next billing date.
BILLING_LOCK = timedelta(minutes=30)
PADDLE = ProviderAPI(PROVIDER, production="https://api.paddle.com", sandbox="https://sandbox-api.paddle.com",
                     static_headers=(("Paddle-Version", "1"),))
TRANSACTION_PAGE = 30  # Paddle's maximum for listing transactions
LOOKUP_PAGES = 4
_KEY_PREFIX = {"production": "pdl_live_apikey_", "sandbox": "pdl_sdbx_apikey_"}
_TRANSACTION = re.compile(r"^txn_[a-z0-9]{6,40}$")
_ADJUSTMENT = re.compile(r"^adj_[a-z0-9]{6,40}$")
_LINE_ITEM = re.compile(r"^txnitm_[a-z0-9]{6,40}$")
_SUBSCRIPTION = r"^sub_[a-z0-9]{6,40}$"
# Paddle writes a payment page for these; `canceled` means the page can no longer take payment.
_LIVE_TRANSACTION = ("draft", "ready", "billed", "paid", "completed")


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:40]


def _check_key(ctx: ConnectorContext) -> None:
    """Refuse a key that belongs to another environment before any request leaves."""
    credentials = ctx.credentials()
    key = credentials.get("access_token") or credentials.get("api_key")
    if not isinstance(key, str) or not key:
        raise ProviderError("auth", "The stored Paddle key is incomplete. Reconnect the account.")
    if ctx.environment == "simulator":
        fits = key.startswith(simulator.SIM_PREFIX)
    else:
        expected = _KEY_PREFIX.get(ctx.environment)
        fits = expected is not None and not key.startswith(simulator.SIM_PREFIX) and (
            not key.startswith("pdl_") or key.startswith(expected))
    if not fits:
        raise ProviderError("auth", "The stored Paddle key does not match this connection's environment. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return PADDLE.call(ctx, method, path, **kwargs)


def _data(body: Any) -> Any:
    return (body or {}).get("data") if isinstance(body, dict) else None


def _minor(value: Any) -> int | None:
    """Paddle sends amounts as integer strings in the lowest denomination."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


class _PaddleConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return PADDLE.client(ctx)


class CheckoutTransaction(BaseModel):
    """A payment page for one catalog price. Paddle adds tax on top of or inside that price."""

    model_config = ConfigDict(extra="forbid")
    price_id: str = Field(pattern=r"^pri_[a-z0-9]{6,40}$")
    quantity: int = Field(default=1, ge=1, le=999)
    unit_amount_minor: int = Field(ge=1, le=99_999_999, description="The price's unit amount the owner approved")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    @property
    def total_minor(self) -> int:
        return self.unit_amount_minor * self.quantity


def _price_check(ctx: ConnectorContext, payload: CheckoutTransaction) -> dict[str, Any]:
    price = _data(_call(ctx, "GET", f"/prices/{payload.price_id}", allow_404=True))
    if not price:
        raise ProviderError("permanent", "Paddle has no such price on this account.")
    unit = price.get("unit_price") or {}
    problems = []
    if price.get("status") != "active":
        problems.append("price_not_active")
    if _minor(unit.get("amount")) != payload.unit_amount_minor:
        problems.append("price_amount_changed")
    if unit.get("currency_code") != payload.currency:
        problems.append("currency_mismatch")
    return {"price_id": price.get("id"), "status": price.get("status"), "unit_amount_minor": _minor(unit.get("amount")),
            "currency": unit.get("currency_code"), "problems": problems}


class CheckoutConnector(_PaddleConnector):
    def prepare(self, ctx: ConnectorContext, payload: CheckoutTransaction) -> dict:
        return {"would_create": "Paddle checkout transaction for one catalog price", "subtotal_minor": payload.total_minor,
                "currency": payload.currency, "reference": payload.reference, "price": _price_check(ctx, payload),
                "notice": "Paddle adds sales tax and is the seller. A payment page moves no money, and its readback is not proof of payment."}

    def execute(self, ctx: ConnectorContext, payload: CheckoutTransaction, idempotency_key: str) -> ProviderResult:
        check = _price_check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Paddle checkout refused before sending: " + ", ".join(check["problems"]) + ".")
        marker = _marker(idempotency_key)
        body = {"items": [{"price_id": payload.price_id, "quantity": payload.quantity}], "collection_mode": "automatic",
                "custom_data": {"gluons_key": marker, "gluons_reference": payload.reference}}
        return self._result(_data(_call(ctx, "POST", "/transactions", json=body)) or {}, marker)

    def _result(self, transaction: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _TRANSACTION.fullmatch(str(transaction.get("id", ""))):
            raise ProviderError("ambiguous", "Paddle did not confirm a transaction id.")
        totals = (transaction.get("details") or {}).get("totals") or {}
        receipt = {"gluons_key": marker, "status": transaction.get("status"), "currency": transaction.get("currency_code"),
                   "checkout_url": (transaction.get("checkout") or {}).get("url"), "subtotal": totals.get("subtotal"),
                   "tax": totals.get("tax"), "grand_total": totals.get("grand_total"), "tax_set_by": "paddle"}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(transaction["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: CheckoutTransaction, idempotency_key: str) -> ProviderResult | None:
        """Scan the newest transactions for our marker. Paddle cannot filter on custom data."""
        marker = _marker(idempotency_key)
        after: str | None = None
        for _ in range(LOOKUP_PAGES):
            params = {"order_by": "created_at[DESC]", "per_page": TRANSACTION_PAGE, **({"after": after} if after else {})}
            page = _call(ctx, "GET", "/transactions", params=params) or {}
            rows = page.get("data") or []
            matches = [row for row in rows if (row.get("custom_data") or {}).get("gluons_key") == marker]
            if len(matches) > 1:
                raise ProviderError("ambiguous", "Paddle holds more than one transaction for this attempt. Reconcile it by hand.")
            if matches:
                return self._result(matches[0], marker, recovered=True)
            if not ((page.get("meta") or {}).get("pagination") or {}).get("has_more") or not rows:
                return None
            after = rows[-1].get("id")
        raise ProviderError("ambiguous", "Paddle lookup is inconclusive. Reconcile the earlier attempt before retrying.")

    def verify(self, ctx: ConnectorContext, payload: CheckoutTransaction, result: ProviderResult) -> Readback:
        if not _TRANSACTION.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Paddle transaction identity is invalid.")
        transaction = _data(_call(ctx, "GET", f"/transactions/{result.provider_object_id}", allow_404=True))
        if not transaction:
            return Readback(found=False, matches=False, mismatches=("transaction not found",))
        mismatches = []
        items = transaction.get("items") or []
        price = (items[0].get("price") or {}) if len(items) == 1 else {}
        if len(items) != 1 or price.get("id") != payload.price_id or items[0].get("quantity") != payload.quantity:
            mismatches.append("items")
        if _minor((price.get("unit_price") or {}).get("amount")) != payload.unit_amount_minor:
            mismatches.append("unit_amount")
        if transaction.get("currency_code") != payload.currency:
            mismatches.append("currency")
        custom = transaction.get("custom_data") or {}
        if custom.get("gluons_key") != result.receipt.get("gluons_key") or custom.get("gluons_reference") != payload.reference:
            mismatches.append("custom_data")
        if transaction.get("collection_mode") != "automatic":
            mismatches.append("collection_mode")
        if transaction.get("status") not in _LIVE_TRANSACTION:
            mismatches.append("status")
        url = str((transaction.get("checkout") or {}).get("url") or "")
        if not url.startswith("https://"):
            # Paddle builds the page from the seller's default payment link; without one there is no page.
            mismatches.append("checkout_url")
        totals = (transaction.get("details") or {}).get("totals") or {}
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": transaction.get("id"), "status": transaction.get("status"), "currency": transaction.get("currency_code"),
            "subtotal": totals.get("subtotal"), "tax": totals.get("tax"), "grand_total": totals.get("grand_total"),
            "verified_scope": "checkout_transaction_created", "payment_received_verified": False})


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_id: str = Field(pattern=r"^txn_[a-z0-9]{6,40}$")
    amount_minor: int = Field(ge=1, le=99_999_999, description="Gross amount, including the tax Paddle charged")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    reason: str = Field(min_length=3, max_length=200, pattern=r"^[^\r\n\[\]]*\S[^\r\n\[\]]*$")


def _reason(payload: RefundRequest, marker: str) -> str:
    return f"{payload.reason.strip()} [{marker}]"


def _refunds(ctx: ConnectorContext, transaction_id: str) -> list[dict[str, Any]]:
    page = _call(ctx, "GET", "/adjustments", params={"transaction_id": transaction_id, "action": "refund", "per_page": 50}) or {}
    if ((page.get("meta") or {}).get("pagination") or {}).get("has_more"):
        raise ProviderError("permanent", "This transaction has too many refunds to check automatically. Review it in Paddle.")
    return list(page.get("data") or [])


class RefundConnector(_PaddleConnector):
    def _refundable(self, ctx: ConnectorContext, payload: RefundRequest) -> dict[str, Any]:
        transaction = _data(_call(ctx, "GET", f"/transactions/{payload.transaction_id}", allow_404=True))
        if not transaction:
            raise ProviderError("permanent", "Paddle has no such transaction on this account.")
        refunds = _refunds(ctx, payload.transaction_id)
        open_refunds = [row for row in refunds if row.get("status") in ("pending_approval", "approved")]
        refunded = sum(_minor((row.get("totals") or {}).get("total")) or 0 for row in open_refunds)
        paid = _minor(((transaction.get("details") or {}).get("totals") or {}).get("grand_total")) or 0
        lines = [row for row in ((transaction.get("details") or {}).get("line_items") or [])
                 if _LINE_ITEM.fullmatch(str(row.get("id", "")))]
        problems = []
        if transaction.get("status") != "completed":
            problems.append("payment_not_completed")
        if transaction.get("currency_code") != payload.currency:
            problems.append("currency_mismatch")
        if any(row.get("status") == "pending_approval" for row in refunds):
            # Paddle refuses a new adjustment while a refund on the transaction awaits review.
            problems.append("refund_pending_review")
        if payload.amount_minor > paid - refunded:
            problems.append("amount_exceeds_refundable")
        full = refunded == 0 and payload.amount_minor == paid
        if not full and len(lines) != 1:
            problems.append("partial_refund_needs_one_line")
        return {"paid_minor": paid, "already_refunded": refunded, "refundable_minor": max(paid - refunded, 0),
                "currency": transaction.get("currency_code"), "full": full, "line_item": lines[0]["id"] if len(lines) == 1 else None,
                "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: RefundRequest) -> dict:
        return {"would_request_refund": payload.model_dump(), "payment": self._refundable(ctx, payload),
                "notice": "Paddle reviews most refunds before money returns. Once approved, a refund cannot be undone."}

    def execute(self, ctx: ConnectorContext, payload: RefundRequest, idempotency_key: str) -> ProviderResult:
        check = self._refundable(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Paddle refund refused before sending: " + ", ".join(check["problems"]) + ".")
        marker = _marker(idempotency_key)
        body: dict[str, Any] = {"action": "refund", "transaction_id": payload.transaction_id, "reason": _reason(payload, marker)}
        if check["full"]:
            body["type"] = "full"
        else:
            body.update(type="partial", items=[{"item_id": check["line_item"], "type": "partial", "amount": str(payload.amount_minor)}])
        return self._result(_data(_call(ctx, "POST", "/adjustments", json=body)) or {}, marker)

    def _result(self, adjustment: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _ADJUSTMENT.fullmatch(str(adjustment.get("id", ""))):
            raise ProviderError("ambiguous", "Paddle did not confirm an adjustment id.")
        totals = adjustment.get("totals") or {}
        receipt = {"gluons_key": marker, "status": adjustment.get("status"), "total": totals.get("total"),
                   "currency": adjustment.get("currency_code"), "awaiting_paddle_review": adjustment.get("status") == "pending_approval"}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(adjustment["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: RefundRequest, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        matches = [row for row in _refunds(ctx, payload.transaction_id) if str(row.get("reason", "")).endswith(f"[{marker}]")]
        if len(matches) > 1:
            raise ProviderError("ambiguous", "Paddle holds more than one refund for this attempt. Reconcile it by hand.")
        return self._result(matches[0], marker, recovered=True) if matches else None

    def verify(self, ctx: ConnectorContext, payload: RefundRequest, result: ProviderResult) -> Readback:
        if not _ADJUSTMENT.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Paddle adjustment identity is invalid.")
        rows = (_call(ctx, "GET", "/adjustments", params={"id": result.provider_object_id}) or {}).get("data") or []
        adjustment = next((row for row in rows if row.get("id") == result.provider_object_id), None)
        if adjustment is None:
            return Readback(found=False, matches=False, mismatches=("refund not found",))
        mismatches = []
        if adjustment.get("action") != "refund" or adjustment.get("transaction_id") != payload.transaction_id:
            mismatches.append("refund_target")
        if _minor((adjustment.get("totals") or {}).get("total")) != payload.amount_minor:
            mismatches.append("amount")
        if adjustment.get("currency_code") != payload.currency:
            mismatches.append("currency")
        if adjustment.get("reason") != _reason(payload, str(result.receipt.get("gluons_key"))):
            mismatches.append("reason")
        if adjustment.get("status") not in ("pending_approval", "approved"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": adjustment.get("id"), "status": adjustment.get("status"), "total": (adjustment.get("totals") or {}).get("total"),
            "currency": adjustment.get("currency_code"), "awaiting_paddle_review": adjustment.get("status") == "pending_approval",
            "settled": adjustment.get("status") == "approved"})


register_action(ActionSpec(
    name=CHECKOUT, permission="create_payment_link", risk_tier="R2", capability="payments", input_model=CheckoutTransaction,
    description="Create a Paddle checkout transaction for one approved catalog price",
    required_scopes={PROVIDER: ("price.read", "transaction.read", "transaction.write")}, irreversible=False,
    resources=lambda payload: {"reference": payload.reference}, amount_minor=lambda payload: payload.total_minor))
register_connector(PROVIDER, CHECKOUT, CheckoutConnector())
register_action(ActionSpec(
    name=REFUND, permission="refund", risk_tier="R3", capability="payments", input_model=RefundRequest,
    description="Request a Paddle refund of an approved amount of one completed transaction",
    required_scopes={PROVIDER: ("adjustment.read", "adjustment.write", "transaction.read")}, irreversible=True,
    resources=lambda payload: {"transaction": payload.transaction_id}, amount_minor=lambda payload: payload.amount_minor))
register_connector(PROVIDER, REFUND, RefundConnector())


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _subscription(ctx: ConnectorContext, subscription_id: str) -> dict[str, Any] | None:
    found = _data(_call(ctx, "GET", f"/subscriptions/{subscription_id}", allow_404=True))
    return found if isinstance(found, dict) and found.get("id") == subscription_id else None


def _change(subscription: dict[str, Any]) -> dict[str, Any] | None:
    change = subscription.get("scheduled_change")
    return change if isinstance(change, dict) and change.get("action") else None


def _subscription_summary(subscription: dict[str, Any]) -> dict[str, Any]:
    change = _change(subscription)
    return {"id": subscription.get("id"), "status": subscription.get("status"), "next_billed_at": subscription.get("next_billed_at"),
            "currency": subscription.get("currency_code"), "paused_at": subscription.get("paused_at"),
            "canceled_at": subscription.get("canceled_at"),
            "scheduled_change": {key: change.get(key) for key in ("action", "effective_at", "resume_at")} if change else None}


def _lock_problems(subscription: dict[str, Any]) -> list[str]:
    problems = []
    if _change(subscription):
        problems.append("scheduled_change_pending")
    next_billed = _when(subscription.get("next_billed_at"))
    if next_billed is not None and next_billed - datetime.now(UTC) < BILLING_LOCK:
        problems.append("too_close_to_billing")
    return problems


def _same_moment(left: Any, right: Any) -> bool:
    return _when(left) is not None and _when(left) == _when(right)


class _SubscriptionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subscription_id: str = Field(pattern=_SUBSCRIPTION)
    effective_from: Literal["next_billing_period", "immediately"] = "next_billing_period"
    reason: str = Field(min_length=3, max_length=200, pattern=r"^[^\r\n]+$", description="Kept in the Gluons receipt")


class PauseSubscription(_SubscriptionChange):
    """Stop billing a subscription now or from its next billing date, optionally until `resume_at`."""

    resume_at: datetime | None = Field(default=None, description="UTC; omit for an open-ended pause")

    @field_validator("resume_at")
    @classmethod
    def utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("Give resume_at with a time zone, such as 2027-01-31T00:00:00Z.")
        return value


class CancelSubscription(_SubscriptionChange):
    """End a subscription now or at its next billing date. A canceled subscription cannot be reinstated."""


class _SubscriptionConnector(_PaddleConnector):
    def _read(self, ctx: ConnectorContext, subscription_id: str) -> dict[str, Any]:
        found = _subscription(ctx, subscription_id)
        if found is None:
            raise ProviderError("permanent", "Paddle has no such subscription on this account.")
        return found

    def _refuse(self, check: dict[str, Any]) -> None:
        if check["problems"]:
            raise ProviderError("permanent", "Paddle subscription change refused before sending: " + ", ".join(check["problems"]) + ".")


class PauseConnector(_SubscriptionConnector):
    def _check(self, ctx: ConnectorContext, payload: PauseSubscription) -> dict[str, Any]:
        found = self._read(ctx, payload.subscription_id)
        problems = [] if found.get("status") in ("active", "past_due") else ["subscription_not_active"]
        problems += _lock_problems(found)
        starts = datetime.now(UTC)
        if payload.effective_from == "next_billing_period":
            starts = _when(found.get("next_billed_at")) or starts
            if _when(found.get("next_billed_at")) is None:
                problems.append("no_next_billing_date")
        if payload.resume_at is not None and payload.resume_at <= starts:
            problems.append("resume_before_pause")
        return {**_subscription_summary(found), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: PauseSubscription) -> dict:
        return {"would_pause": payload.subscription_id, "effective_from": payload.effective_from,
                "resume_at": _stamp(payload.resume_at) if payload.resume_at else None, "subscription": self._check(ctx, payload),
                "notice": "Paddle stops billing while the subscription is paused. Resuming later may charge the customer at once."}

    def execute(self, ctx: ConnectorContext, payload: PauseSubscription, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        self._refuse(check)
        body: dict[str, Any] = {"effective_from": payload.effective_from}
        if payload.resume_at is not None:
            body["resume_at"] = _stamp(payload.resume_at)
        updated = _data(_call(ctx, "POST", f"/subscriptions/{payload.subscription_id}/pause", json=body)) or {}
        return ProviderResult(payload.subscription_id, {
            "reason": payload.reason, "effective_from": payload.effective_from, "status": updated.get("status"),
            "expected_effective_at": check["next_billed_at"] if payload.effective_from == "next_billing_period" else None})

    def _mismatches(self, found: dict[str, Any], payload: PauseSubscription, expected_at: Any) -> list[str]:
        change, wanted_resume = _change(found), _stamp(payload.resume_at) if payload.resume_at else None
        if payload.effective_from == "immediately":
            mismatches = [] if found.get("status") == "paused" else ["status"]
            if wanted_resume and not (change and change.get("action") == "resume" and _same_moment(change.get("effective_at"),
                                                                                                    wanted_resume)):
                mismatches.append("resume_at")
            return mismatches
        if not change or change.get("action") != "pause":
            return ["scheduled_change"]
        mismatches = [] if not expected_at or _same_moment(change.get("effective_at"), expected_at) else ["effective_at"]
        if wanted_resume and not _same_moment(change.get("resume_at"), wanted_resume):
            mismatches.append("resume_at")
        return mismatches

    def lookup(self, ctx: ConnectorContext, payload: PauseSubscription, idempotency_key: str) -> ProviderResult | None:
        found = self._read(ctx, payload.subscription_id)
        if not self._mismatches(found, payload, None):
            return ProviderResult(payload.subscription_id, {**_subscription_summary(found), "reason": payload.reason,
                                                            "recovered_by_lookup": True})
        if found.get("status") in ("active", "past_due") and not _change(found):
            return None
        raise ProviderError("ambiguous", "The subscription changed in another way. Check it in Paddle before trying again.")

    def verify(self, ctx: ConnectorContext, payload: PauseSubscription, result: ProviderResult) -> Readback:
        found = _subscription(ctx, payload.subscription_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("subscription not found",))
        mismatches = self._mismatches(found, payload, result.receipt.get("expected_effective_at"))
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record=_subscription_summary(found))


class CancelConnector(_SubscriptionConnector):
    def _check(self, ctx: ConnectorContext, payload: CancelSubscription) -> dict[str, Any]:
        found = self._read(ctx, payload.subscription_id)
        status = found.get("status")
        problems = [] if status in ("active", "past_due", "trialing", "paused") else ["subscription_not_cancelable"]
        if status == "paused" and payload.effective_from != "immediately":
            problems.append("paused_cancels_immediately_only")
        problems += _lock_problems(found)
        return {**_subscription_summary(found), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: CancelSubscription) -> dict:
        return {"would_cancel": payload.subscription_id, "effective_from": payload.effective_from,
                "subscription": self._check(ctx, payload),
                "notice": "Once a cancellation takes effect it cannot be undone; the customer would need a new subscription."}

    def execute(self, ctx: ConnectorContext, payload: CancelSubscription, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        self._refuse(check)
        updated = _data(_call(ctx, "POST", f"/subscriptions/{payload.subscription_id}/cancel",
                              json={"effective_from": payload.effective_from})) or {}
        return ProviderResult(payload.subscription_id, {
            "reason": payload.reason, "effective_from": payload.effective_from, "status": updated.get("status"),
            "expected_effective_at": check["next_billed_at"] if payload.effective_from == "next_billing_period" else None})

    @staticmethod
    def _mismatches(found: dict[str, Any], payload: CancelSubscription, expected_at: Any) -> list[str]:
        if payload.effective_from == "immediately":
            return [] if found.get("status") == "canceled" else ["status"]
        change = _change(found)
        if not change or change.get("action") != "cancel":
            return ["scheduled_change"]
        return [] if not expected_at or _same_moment(change.get("effective_at"), expected_at) else ["effective_at"]

    def lookup(self, ctx: ConnectorContext, payload: CancelSubscription, idempotency_key: str) -> ProviderResult | None:
        found = self._read(ctx, payload.subscription_id)
        if not self._mismatches(found, payload, None):
            return ProviderResult(payload.subscription_id, {**_subscription_summary(found), "reason": payload.reason,
                                                            "recovered_by_lookup": True})
        if found.get("status") != "canceled" and not _change(found):
            return None
        raise ProviderError("ambiguous", "The subscription changed in another way. Check it in Paddle before trying again.")

    def verify(self, ctx: ConnectorContext, payload: CancelSubscription, result: ProviderResult) -> Readback:
        found = _subscription(ctx, payload.subscription_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("subscription not found",))
        mismatches = self._mismatches(found, payload, result.receipt.get("expected_effective_at"))
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record=_subscription_summary(found))


class RemoveScheduledChange(BaseModel):
    """Withdraw a pause, cancel or resume that Paddle has scheduled but not yet applied."""

    model_config = ConfigDict(extra="forbid")
    subscription_id: str = Field(pattern=_SUBSCRIPTION)
    action: Literal["pause", "cancel", "resume"] = Field(description="The scheduled change the owner expects to remove")


class RemoveScheduledChangeConnector(_SubscriptionConnector):
    def _check(self, ctx: ConnectorContext, payload: RemoveScheduledChange) -> dict[str, Any]:
        found = self._read(ctx, payload.subscription_id)
        change = _change(found)
        problems = [] if change and change.get("action") == payload.action else ["no_such_scheduled_change"]
        return {**_subscription_summary(found), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: RemoveScheduledChange) -> dict:
        return {"would_remove_scheduled": payload.action, "subscription": self._check(ctx, payload),
                "notice": "The subscription keeps its current state; the scheduled change will not happen."}

    def execute(self, ctx: ConnectorContext, payload: RemoveScheduledChange, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        self._refuse(check)
        _call(ctx, "PATCH", f"/subscriptions/{payload.subscription_id}", json={"scheduled_change": None})
        return ProviderResult(payload.subscription_id, {"removed": check["scheduled_change"], "status": check["status"]})

    def lookup(self, ctx: ConnectorContext, payload: RemoveScheduledChange, idempotency_key: str) -> ProviderResult | None:
        found = self._read(ctx, payload.subscription_id)
        change = _change(found)
        if change is None:
            return ProviderResult(payload.subscription_id, {**_subscription_summary(found), "recovered_by_lookup": True})
        if change.get("action") == payload.action:
            return None
        raise ProviderError("ambiguous", "A different change is now scheduled. Check it in Paddle before trying again.")

    def verify(self, ctx: ConnectorContext, payload: RemoveScheduledChange, result: ProviderResult) -> Readback:
        found = _subscription(ctx, payload.subscription_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("subscription not found",))
        mismatches = [name for name, ok in (("scheduled_change", _change(found) is None),
                                            ("status", found.get("status") == result.receipt.get("status"))) if not ok]
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record=_subscription_summary(found))


_SUBSCRIPTION_SCOPES = {PROVIDER: ("subscription.read", "subscription.write")}
register_action(ActionSpec(
    name=PAUSE, permission="manage_subscription", risk_tier="R2", capability="payments", input_model=PauseSubscription,
    description="Pause one Paddle subscription now or from its next billing date", required_scopes=_SUBSCRIPTION_SCOPES,
    irreversible=False, resources=lambda payload: {"subscription": payload.subscription_id}))
register_connector(PROVIDER, PAUSE, PauseConnector())
register_action(ActionSpec(
    name=CANCEL, permission="cancel_subscription", risk_tier="R3", capability="payments", input_model=CancelSubscription,
    description="Cancel one Paddle subscription now or at its next billing date", required_scopes=_SUBSCRIPTION_SCOPES,
    irreversible=True, resources=lambda payload: {"subscription": payload.subscription_id}))
register_connector(PROVIDER, CANCEL, CancelConnector())
register_action(ActionSpec(
    name=UNDO_CHANGE, permission="manage_subscription", risk_tier="R2", capability="payments", input_model=RemoveScheduledChange,
    description="Remove a pause, cancel or resume that Paddle has scheduled for one subscription",
    required_scopes=_SUBSCRIPTION_SCOPES, irreversible=False, resources=lambda payload: {"subscription": payload.subscription_id}))
register_connector(PROVIDER, UNDO_CHANGE, RemoveScheduledChangeConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Paddle's envelopes (`data`, `meta`) and error
# shape (`error.type`, `error.code`). Like Paddle it creates a transaction without a customer as
# `draft`, refuses a second adjustment while a refund awaits review, and creates refunds as
# `pending_approval` until `simulate_refund_review` decides them. Subscriptions follow Paddle's
# scheduled-change rules: a pause or cancel at the next billing date is scheduled, a second change
# is refused while one is pending, nothing is accepted within 30 minutes of billing, and a paused
# subscription cancels only immediately. `finish_billing_period` applies a scheduled change. Error
# codes it invents where Paddle documents none start with `simulator_`. Every id carries `sim` and every
# checkout page points at a reserved `.invalid` host, so nothing here can pass for a Paddle object.
# ---------------------------------------------------------------------------------------------

SIM_CHECKOUT_HOST = "https://simulator.gluons.invalid/paddle/checkout?_ptxn="


def _error(status: int, code: str, kind: str = "request_error") -> httpx.Response:
    return simulator.json_response(status, {"error": {"type": kind, "code": code}, "meta": {"request_id": "sim"}})


def _envelope(data: Any, **meta: Any) -> httpx.Response:
    return simulator.json_response(200, {"data": data, "meta": {"request_id": "sim", **meta}})


def _tick(state: simulator.SimState) -> int:
    state.counters["clock"] = state.counters.get("clock", 0) + 1
    return state.counters["clock"]


class PaddleSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        path, method = request.url.path, request.method
        if request.headers.get("paddle-version") != "1":
            return _error(400, "simulator_version_required")
        if method == "POST" and path == "/transactions":
            return self._create_transaction(simulator.body(request), state)
        if method == "POST" and path == "/adjustments":
            return self._create_adjustment(simulator.body(request), state)
        match = re.fullmatch(r"/subscriptions/(sub_[a-z0-9]+)(?:/(pause|cancel))?", path)
        if match and (method == "PATCH" and not match.group(2) or method == "POST" and match.group(2)):
            return self._change_subscription(match.group(1), match.group(2) or "patch", simulator.body(request), state)
        if method != "GET":
            return _error(404, "not_found")
        if path == "/transactions":
            return self._list_transactions(request.url.params, state)
        if path == "/adjustments":
            return self._list_adjustments(request.url.params, state)
        for prefix, kind in (("/transactions/", "txn"), ("/prices/", "pri"), ("/subscriptions/", "sub")):
            if path.startswith(prefix):
                row = state.objects.get(f"{kind}:{path[len(prefix):]}")
                if row and kind == "txn" and request.url.params.get("include") == "customer":
                    row = {**row, "customer": state.objects.get(f"ctm:{row['customer_id']}")}
                return _envelope(row) if row else _error(404, "not_found")
        return _error(404, "not_found")

    @staticmethod
    def _all(state: simulator.SimState, kind: str) -> list[dict[str, Any]]:
        return [row for key, row in state.objects.items() if key.startswith(f"{kind}:")]

    def _create_transaction(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        items = body.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            return _error(400, "invalid_field")
        lines, prices = [], []
        for item in items:
            price = state.objects.get(f"pri:{item.get('price_id')}") if isinstance(item, dict) else None
            quantity = item.get("quantity") if isinstance(item, dict) else None
            if price is None or price["status"] != "active" or not isinstance(quantity, int) or quantity < 1:
                return _error(400, "invalid_field")
            prices.append((price, quantity))
        currencies = {price["unit_price"]["currency_code"] for price, _ in prices}
        if len(currencies) != 1 or body.get("collection_mode", "automatic") != "automatic":
            return _error(400, "invalid_field")
        currency = currencies.pop()
        transaction_id = state.next_id("txn")
        subtotal = 0
        for price, quantity in prices:
            line_total = int(price["unit_price"]["amount"]) * quantity
            subtotal += line_total
            lines.append({"id": state.next_id("txnitm"), "price_id": price["id"], "quantity": quantity,
                          "totals": {"subtotal": str(line_total), "tax": "0", "total": str(line_total)}})
        transaction = {
            "id": transaction_id, "status": "draft", "customer_id": None, "address_id": None, "currency_code": currency,
            "collection_mode": "automatic", "custom_data": body.get("custom_data"), "origin": "api",
            "items": [{"price": price, "quantity": quantity} for price, quantity in prices],
            "details": {"totals": {"subtotal": str(subtotal), "discount": "0", "tax": "0", "total": str(subtotal),
                                   "grand_total": str(subtotal), "currency_code": currency}, "line_items": lines},
            "checkout": {"url": SIM_CHECKOUT_HOST + transaction_id}, "created_at": _tick(state),
        }
        state.objects[f"txn:{transaction_id}"] = transaction
        return simulator.json_response(201, {"data": transaction, "meta": {"request_id": "sim"}})

    def _list_transactions(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        rows = sorted(self._all(state, "txn"), key=lambda row: row["created_at"], reverse=True)
        if params.get("after"):
            ids = [row["id"] for row in rows]
            if params["after"] not in ids:
                return _error(400, "invalid_field")
            rows = rows[ids.index(params["after"]) + 1:]
        per_page = int(params.get("per_page", TRANSACTION_PAGE))
        if not 1 <= per_page <= TRANSACTION_PAGE:
            return _error(400, "invalid_field")
        return _envelope(rows[:per_page], pagination={"per_page": per_page, "has_more": len(rows) > per_page,
                                                      "estimated_total": len(rows), "next": None})

    def _list_adjustments(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        rows = sorted(self._all(state, "adj"), key=lambda row: row["id"], reverse=True)
        for name in ("id", "transaction_id", "action", "status"):
            if params.get(name):
                wanted = set(params[name].split(","))
                rows = [row for row in rows if row[name] in wanted]
        per_page = int(params.get("per_page", 10))
        if not 1 <= per_page <= 50:
            return _error(400, "invalid_field")
        return _envelope(rows[:per_page], pagination={"per_page": per_page, "has_more": len(rows) > per_page,
                                                      "estimated_total": len(rows), "next": None})

    def _create_adjustment(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        transaction = state.objects.get(f"txn:{body.get('transaction_id')}")
        reason = body.get("reason")
        if body.get("action") != "refund" or transaction is None or not isinstance(reason, str) or not reason.strip():
            return _error(400, "invalid_field")
        if transaction["status"] != "completed":
            return _error(400, "simulator_transaction_not_completed")
        refunds = [row for row in self._all(state, "adj") if row["transaction_id"] == transaction["id"] and row["action"] == "refund"]
        if any(row["status"] == "pending_approval" for row in refunds):
            return _error(400, "simulator_refund_pending_approval")
        paid = int(transaction["details"]["totals"]["grand_total"])
        refunded = sum(int(row["totals"]["total"]) for row in refunds if row["status"] == "approved")
        lines = {line["id"]: line for line in transaction["details"]["line_items"]}
        if body.get("type") == "full":
            amount, items = paid - refunded, [{"item_id": line_id, "type": "full", "amount": line["totals"]["total"]}
                                              for line_id, line in lines.items()]
        elif body.get("type", "partial") == "partial":
            items = body.get("items")
            if not isinstance(items, list) or not items:
                return _error(400, "invalid_field")
            amount = 0
            for item in items:
                if not isinstance(item, dict) or item.get("item_id") not in lines or item.get("type") != "partial":
                    return _error(400, "invalid_field")
                if not str(item.get("amount", "")).isdigit() or int(item["amount"]) < 1:
                    return _error(400, "invalid_field")
                amount += int(item["amount"])
        else:
            return _error(400, "invalid_field")
        if amount < 1 or amount > paid - refunded:
            return _error(400, "simulator_amount_above_remaining")
        adjustment = {
            "id": state.next_id("adj"), "action": "refund", "type": body.get("type", "partial"),
            "transaction_id": transaction["id"], "reason": reason, "status": "pending_approval",
            "currency_code": transaction["currency_code"], "items": items, "created_at": _tick(state),
            "totals": {"subtotal": str(amount), "tax": "0", "total": str(amount), "currency_code": transaction["currency_code"]},
        }
        state.objects[f"adj:{adjustment['id']}"] = adjustment
        return simulator.json_response(201, {"data": adjustment, "meta": {"request_id": "sim"}})

    @staticmethod
    def _change_subscription(subscription_id: str, action: str, body: dict[str, Any],
                             state: simulator.SimState) -> httpx.Response:
        sub = state.objects.get(f"sub:{subscription_id}")
        if sub is None:
            return _error(404, "not_found")
        if sub["status"] == "canceled":
            return _error(400, "simulator_subscription_canceled")
        if action == "patch":
            if list(body) != ["scheduled_change"] or body["scheduled_change"] is not None:
                return _error(400, "invalid_field")
            sub["scheduled_change"] = None
            return _envelope(sub)
        if sub["scheduled_change"]:
            return _error(400, "simulator_scheduled_change_pending")
        next_billed = _when(sub["next_billed_at"])
        if next_billed is not None and next_billed - datetime.now(UTC) < BILLING_LOCK:
            return _error(400, "simulator_too_close_to_billing")
        effective = body.get("effective_from", "next_billing_period")
        if effective not in ("next_billing_period", "immediately"):
            return _error(400, "invalid_field")
        now = _stamp(datetime.now(UTC))
        if action == "pause":
            if sub["status"] not in ("active", "past_due"):
                return _error(400, "simulator_subscription_not_active")
            resume_at = body.get("resume_at")
            if resume_at is not None and _when(resume_at) is None:
                return _error(400, "invalid_field")
            if effective == "immediately":
                sub.update(status="paused", paused_at=now, next_billed_at=None, current_billing_period=None,
                           scheduled_change={"action": "resume", "effective_at": resume_at, "resume_at": None} if resume_at else None)
            else:
                sub["scheduled_change"] = {"action": "pause", "effective_at": sub["next_billed_at"], "resume_at": resume_at}
            return _envelope(sub)
        if sub["status"] == "paused" and effective != "immediately":
            return _error(400, "simulator_paused_cancel_immediately_only")
        if effective == "immediately":
            sub.update(status="canceled", canceled_at=now, next_billed_at=None, current_billing_period=None, scheduled_change=None)
        else:
            sub.update(scheduled_change={"action": "cancel", "effective_at": sub["next_billed_at"], "resume_at": None},
                       next_billed_at=None)
        return _envelope(sub)


def seed_price(tenant_id: str, unit_amount_minor: int, currency: str, *, status: str = "active") -> str:
    """Add a catalog price to the simulated account. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        price_id = state.next_id("pri")
        state.objects[f"pri:{price_id}"] = {"id": price_id, "status": status, "description": "Simulated price",
                                            "unit_price": {"amount": str(unit_amount_minor), "currency_code": currency}}
        return price_id


def simulate_customer_payment(tenant_id: str, transaction_id: str, *, email: str = "buyer@example.test",
                              name: str = "Simulated buyer") -> dict[str, Any]:
    """Play the customer who pays a simulated checkout. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        transaction = state.objects.get(f"txn:{transaction_id}")
        if transaction is None or transaction["status"] not in ("draft", "ready"):
            raise ValueError("That simulated transaction cannot be paid.")
        transaction.update(status="completed", customer_id=state.next_id("ctm"), address_id=state.next_id("add"))
        state.objects[f"ctm:{transaction['customer_id']}"] = {"id": transaction["customer_id"], "email": email, "name": name}
        return json.loads(json.dumps(transaction))


def simulate_chargeback(tenant_id: str, transaction_id: str, action: str = "chargeback") -> str:
    """Play Paddle recording a chargeback, its warning or its reversal. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        transaction = state.objects[f"txn:{transaction_id}"]
        total, adjustment_id = transaction["details"]["totals"]["grand_total"], state.next_id("adj")
        state.objects[f"adj:{adjustment_id}"] = {
            "id": adjustment_id, "action": action, "type": "full", "transaction_id": transaction_id, "reason": "Chargeback",
            "status": "approved", "currency_code": transaction["currency_code"], "items": [], "created_at": _tick(state),
            "totals": {"subtotal": total, "tax": "0", "total": total, "currency_code": transaction["currency_code"]}}
        return adjustment_id


def simulate_refund_review(tenant_id: str, adjustment_id: str, *, approve: bool = True) -> None:
    """Play Paddle's refund review. Tests and demos only; no API path."""
    with simulator._LOCK:
        adjustment = simulator.state(PROVIDER, tenant_id).objects.get(f"adj:{adjustment_id}")
        if adjustment is None or adjustment["status"] != "pending_approval":
            raise ValueError("That simulated refund is not awaiting review.")
        adjustment["status"] = "approved" if approve else "rejected"


def seed_subscription(tenant_id: str, *, status: str = "active", currency: str = "USD",
                      next_billed_in: timedelta = timedelta(days=10)) -> str:
    """Add one subscription to the simulated account. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        subscription_id = state.next_id("sub")
        now = datetime.now(UTC)
        billing = status in ("active", "past_due", "trialing")
        state.objects[f"sub:{subscription_id}"] = {
            "id": subscription_id, "status": status, "customer_id": state.next_id("ctm"), "currency_code": currency,
            "next_billed_at": _stamp(now + next_billed_in) if billing else None, "paused_at": None, "canceled_at": None,
            "current_billing_period": {"starts_at": _stamp(now - timedelta(days=20)), "ends_at": _stamp(now + next_billed_in)}
            if billing else None, "scheduled_change": None, "collection_mode": "automatic", "simulator": True}
        return subscription_id


def finish_billing_period(tenant_id: str, subscription_id: str) -> None:
    """Play the arrival of the next billing date, applying any scheduled change. Tests and demos only."""
    with simulator._LOCK:
        sub = simulator.state(PROVIDER, tenant_id).objects[f"sub:{subscription_id}"]
        change, now = sub.get("scheduled_change") or {}, _stamp(datetime.now(UTC))
        if change.get("action") == "pause":
            resume = change.get("resume_at")
            sub.update(status="paused", paused_at=now, next_billed_at=None, current_billing_period=None,
                       scheduled_change={"action": "resume", "effective_at": resume, "resume_at": None} if resume else None)
        elif change.get("action") == "cancel":
            sub.update(status="canceled", canceled_at=now, next_billed_at=None, current_billing_period=None, scheduled_change=None)
        elif change.get("action") == "resume":
            sub.update(status="active", paused_at=None, scheduled_change=None,
                       next_billed_at=_stamp(datetime.now(UTC) + timedelta(days=30)))


simulator.register(PROVIDER, PaddleSimulator)
