"""Payment evidence: proof that a customer paid, and separate proof of refunds, disputes and settlement.

A payment page is not a payment, and a refund request is not money returned. Four facts are kept
apart, each with its own receipt, whichever provider holds the money:

- capture: the provider shows the full approved amount as received for this page;
- refund: one refund, only once the provider says the money went back;
- dispute: one bank dispute and the state it is in now;
- settlement: the money reached the merchant's balance at the provider. That is not a bank payout.

All four only read. They start from the verified receipt for the payment page, so the amount and
currency are the ones the owner approved, and they read through the account that made the page. A
caller names a page, never an amount. Customers' names and addresses stay out of receipts: a hash
of the email is enough to see that two receipts concern the same buyer.

Settlement per payment is offered for Stripe only. Razorpay's comes from its settlement report
(`razorpay.settlement.reconcile`), and Paddle shows payouts in its own reports. Facts checked
2026-12-25 against docs.stripe.com (disputes, balance transactions), developer.paddle.com (list
adjustments) and razorpay.com/docs (disputes).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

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
from gluons.connectors import paddle, razorpay, shipping, stripe_connect
from gluons.core import sha256_hex
from gluons.db.models import ActionReceipt
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient

CAPTURE = "payments.capture.observe"
REFUND = "payments.refund.observe"
DISPUTE = "payments.dispute.observe"
SETTLEMENT = "payments.settlement.observe"
PAGES = {stripe_connect.CHECKOUT: stripe_connect.PROVIDER, paddle.CHECKOUT: paddle.PROVIDER, razorpay.LINK: razorpay.PROVIDER}
DISPUTE_PAGES = 10
_ID = r"^[A-Za-z]{2,10}_[A-Za-z0-9_]{6,250}$"

RefundState = Literal["pending", "returned", "failed"]
DisputeState = Literal["inquiry", "open", "won", "lost", "closed"]


class _Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_receipt_id: str = Field(min_length=5, max_length=40, description="The verified receipt for creating the payment page")


class Capture(_Page):
    pass


class RefundFact(_Page):
    refund_id: str = Field(pattern=_ID)


class DisputeFact(_Page):
    dispute_id: str = Field(pattern=_ID)
    state: DisputeState


class Settlement(_Page):
    pass


@dataclass
class Money:
    """What the provider shows for one payment page right now."""

    provider: str
    page_id: str
    approved_minor: int
    currency: str
    payment_id: str | None = None
    captured_minor: int = 0
    refunds: list[dict[str, Any]] = field(default_factory=list)
    disputes: list[dict[str, Any]] = field(default_factory=list)
    # None when the provider shows no settlement per payment.
    settlement: dict[str, Any] | None = None
    email: str | None = None
    name: str | None = None

    @property
    def paid(self) -> bool:
        return self.payment_id is not None and self.captured_minor >= self.approved_minor

    @property
    def returned_minor(self) -> int:
        return sum(row["amount_minor"] for row in self.refunds if row["state"] == "returned")

    @property
    def fully_returned(self) -> bool:
        return self.paid and self.returned_minor >= self.captured_minor

    def disputed(self, *states: str) -> bool:
        return any(row["state"] in states for row in self.disputes)

    def record(self) -> dict[str, Any]:
        return {"page_id": self.page_id, "payment_id": self.payment_id, "currency": self.currency, "approved_minor": self.approved_minor,
                "captured_minor": self.captured_minor, "returned_minor": self.returned_minor, "refunds": self.refunds,
                "disputes": self.disputes, "settlement": self.settlement,
                "buyer_hash": sha256_hex(self.email.strip().lower())[:16] if self.email else None}


def _page_receipt(ctx: ConnectorContext, receipt_id: str) -> ActionReceipt:
    with tenant_tx(ctx.tenant_id) as session:
        receipt = session.get(ActionReceipt, receipt_id)
        if receipt is not None:
            session.expunge(receipt)
    if (receipt is None or PAGES.get(receipt.action) != ctx.provider or not receipt.verified or receipt.status != "succeeded"
            or not receipt.provider_object_id or receipt.connection_id != ctx.connection_id or receipt.environment != ctx.environment):
        raise ProviderError("permanent", "A verified payment page receipt from this same account is required.")
    return receipt


def read_money(ctx: ConnectorContext, page_receipt_id: str) -> Money:
    page = _page_receipt(ctx, page_receipt_id)
    expected = page.expected or {}
    if ctx.provider == razorpay.PROVIDER:
        approved = int(expected["amount_minor"])
    else:
        approved = int(expected["unit_amount_minor"]) * int(expected["quantity"])
    money = Money(ctx.provider, page.provider_object_id or "", approved, expected["currency"])
    _READERS[ctx.provider](ctx, money, expected)
    return money


def _wrong(what: str) -> ProviderError:
    return ProviderError("permanent", f"The provider shows a different {what} than the approved payment page. Review it before relying on it.")


def _bounded(page: dict[str, Any], what: str) -> list[dict[str, Any]]:
    if page.get("has_more") or ((page.get("meta") or {}).get("pagination") or {}).get("has_more"):
        raise ProviderError("permanent", f"This payment has too many {what} to check automatically. Review it at the provider.")
    return [row for row in page.get("data") or [] if isinstance(row, dict)]


_STRIPE_REFUND = {"succeeded": "returned", "pending": "pending", "requires_action": "pending", "failed": "failed", "canceled": "failed"}
_STRIPE_DISPUTE = {"warning_needs_response": "inquiry", "warning_under_review": "inquiry", "warning_closed": "closed", "prevented": "closed",
                   "won": "won", "lost": "lost"}


def _stripe(ctx: ConnectorContext, money: Money, expected: dict[str, Any]) -> None:
    session = stripe_connect._get(ctx, f"/v1/checkout/sessions/{money.page_id}", allow_404=True) or {}
    if session.get("id") != money.page_id or session.get("client_reference_id") != expected["reference"]:
        raise _wrong("page")
    if session.get("livemode") is not stripe_connect._expected_livemode(ctx):
        raise _wrong("mode")
    buyer = session.get("customer_details") or {}
    money.email, money.name = buyer.get("email"), buyer.get("name")
    intent_id = session.get("payment_intent")
    if session.get("payment_status") != "paid" or not intent_id:
        return
    intent = stripe_connect._get(ctx, f"/v1/payment_intents/{intent_id}", {"expand[]": "latest_charge.balance_transaction"}) or {}
    if intent.get("status") != "succeeded" or intent.get("currency") != money.currency.lower():
        raise _wrong("payment")
    money.payment_id, money.captured_minor = intent_id, int(intent.get("amount_received") or 0)
    money.refunds = [{"id": row.get("id"), "amount_minor": int(row.get("amount") or 0), "state": _STRIPE_REFUND.get(str(row.get("status")), "pending")}
                     for row in _bounded(stripe_connect._get(ctx, "/v1/refunds", {"payment_intent": intent_id, "limit": 100}) or {}, "refunds")]
    # A state Stripe adds later counts as open, so it can only make Gluons more careful.
    money.disputes = [{"id": row.get("id"), "amount_minor": int(row.get("amount") or 0), "state": _STRIPE_DISPUTE.get(str(row.get("status")), "open")}
                      for row in _bounded(stripe_connect._get(ctx, "/v1/disputes", {"payment_intent": intent_id, "limit": 100}) or {}, "disputes")]
    charge = intent.get("latest_charge")
    funds = charge.get("balance_transaction") if isinstance(charge, dict) else None
    if isinstance(funds, dict):
        # The balance may be in another currency than the payment, so its own currency is kept beside it.
        money.settlement = {"available": funds.get("status") == "available", "fee_minor": funds.get("fee"), "net_minor": funds.get("net"),
                            "currency": str(funds.get("currency") or "").upper(), "reference": funds.get("id")}


def _paddle(ctx: ConnectorContext, money: Money, expected: dict[str, Any]) -> None:
    body = paddle._call(ctx, "GET", f"/transactions/{money.page_id}", params={"include": "customer"}, allow_404=True)
    transaction = paddle._data(body) or {}
    if transaction.get("id") != money.page_id or (transaction.get("custom_data") or {}).get("gluons_reference") != expected["reference"]:
        raise _wrong("page")
    buyer = transaction.get("customer") or {}
    money.email, money.name = buyer.get("email"), buyer.get("name")
    if transaction.get("status") != "completed":
        return
    totals = (transaction.get("details") or {}).get("totals") or {}
    if transaction.get("currency_code") != money.currency or paddle._minor(totals.get("subtotal")) != money.approved_minor:
        raise _wrong("amount")
    money.payment_id, money.captured_minor = money.page_id, paddle._minor(totals.get("grand_total")) or 0
    rows = _bounded(paddle._call(ctx, "GET", "/adjustments", params={"transaction_id": money.page_id, "per_page": 50}) or {}, "adjustments")
    states = {"approved": "returned", "pending_approval": "pending"}
    amount = {row.get("id"): paddle._minor((row.get("totals") or {}).get("total")) or 0 for row in rows}
    money.refunds = [{"id": row.get("id"), "amount_minor": amount[row.get("id")], "state": states.get(str(row.get("status")), "failed")}
                     for row in rows if row.get("action") == "refund"]
    won = any(row.get("action") == "chargeback_reverse" for row in rows)
    calm = any(row.get("action") == "chargeback_warning_reverse" for row in rows)
    kinds = {"chargeback": "won" if won else "lost", "chargeback_warning": "closed" if calm else "inquiry"}
    money.disputes = [{"id": row.get("id"), "amount_minor": amount[row.get("id")],
                       "state": "won" if row.get("status") == "reversed" and row["action"] == "chargeback" else kinds[row["action"]]}
                      for row in rows if row.get("action") in kinds]


def _razorpay(ctx: ConnectorContext, money: Money, expected: dict[str, Any]) -> None:
    link = razorpay._read(ctx, f"/v1/payment_links/{money.page_id}") or {}
    if (link.get("id") != money.page_id or link.get("amount") != money.approved_minor or link.get("currency") != money.currency
            or (link.get("notes") or {}).get("gluons_reference") != expected["reference"]):
        raise _wrong("page")
    captured = [row for row in link.get("payments") or [] if isinstance(row, dict) and row.get("status") == "captured"]
    if link.get("status") != "paid" or not captured:
        return
    if len(captured) != 1:
        raise ProviderError("permanent", "Razorpay shows more than one payment for this link. Review it at the provider.")
    payment = razorpay._read(ctx, f"/v1/payments/{captured[0].get('payment_id')}") or {}
    if payment.get("captured") is not True or payment.get("currency") != money.currency:
        raise _wrong("payment")
    money.payment_id, money.captured_minor, money.email = payment["id"], int(payment.get("amount") or 0), payment.get("email")
    listing = razorpay._call(ctx, "GET", f"/v1/payments/{payment['id']}/refunds", params={"count": 100}) or {}
    rows = listing.get("items") or []
    if len(rows) >= 100:
        raise ProviderError("permanent", "This payment has too many refunds to check automatically. Review it at the provider.")
    states = {"processed": "returned", "pending": "pending"}
    money.refunds = [{"id": row.get("id"), "amount_minor": int(row.get("amount") or 0), "state": states.get(str(row.get("status")), "failed")}
                     for row in rows]
    # Razorpay cannot filter disputes by payment.
    for page in range(DISPUTE_PAGES):
        listing = razorpay._call(ctx, "GET", "/v1/disputes", params={"count": 100, "skip": page * 100}) or {}
        for row in listing.get("items") or []:
            if row.get("payment_id") == payment["id"]:
                status = str(row.get("status"))
                money.disputes.append({"id": row.get("id"), "amount_minor": int(row.get("amount") or 0),
                                       "state": status if status in ("won", "lost", "closed") else "open"})
        if not listing.get("has_more"):
            return
    raise ProviderError("permanent", "This account has too many disputes to check automatically. Review them at Razorpay.")


_READERS = {stripe_connect.PROVIDER: _stripe, paddle.PROVIDER: _paddle, razorpay.PROVIDER: _razorpay}


class _Observation:
    """Two separate reads of the provider: one to find the fact, one to confirm it."""

    fact: str
    limits = "This only reads the provider."

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        apis = {stripe_connect.PROVIDER: stripe_connect.STRIPE, paddle.PROVIDER: paddle.PADDLE, razorpay.PROVIDER: razorpay.RAZORPAY}
        return apis[ctx.provider].client(ctx)

    def prepare(self, ctx: ConnectorContext, payload: Any) -> dict:
        return {"would_check": self.fact, **payload.model_dump(), "notice": self.limits}

    def _seen(self, money: Money, payload: Any) -> tuple[str, dict[str, Any]]:
        """The provider's id for the fact and its details, or a refusal that says why it does not count yet."""
        raise NotImplementedError

    def _look(self, ctx: ConnectorContext, payload: Any) -> tuple[Money, str, dict[str, Any]]:
        money = read_money(ctx, payload.page_receipt_id)
        if not money.paid:
            raise ProviderError("retryable", "The provider does not show this page as paid in full yet. A payment page is not a payment.")
        return money, *self._seen(money, payload)

    def execute(self, ctx: ConnectorContext, payload: Any, idempotency_key: str) -> ProviderResult:
        _, identifier, details = self._look(ctx, payload)
        return ProviderResult(identifier, {"fact": self.fact, "details": details})

    def lookup(self, ctx: ConnectorContext, payload: Any, idempotency_key: str) -> ProviderResult | None:
        return None  # A read changes nothing, so reading again is always safe.

    def verify(self, ctx: ConnectorContext, payload: Any, result: ProviderResult) -> Readback:
        money, identifier, details = self._look(ctx, payload)
        matches = identifier == result.provider_object_id and details == result.receipt.get("details")
        return Readback(found=True, matches=matches, mismatches=() if matches else (self.fact,), record={
            **money.record(), "page_receipt_id": payload.page_receipt_id, "fact": self.fact, "details": details,
            "bank_payout_verified": False})


class CaptureConnector(_Observation):
    fact = "capture"

    def _seen(self, money: Money, payload: Capture) -> tuple[str, dict[str, Any]]:
        return str(money.payment_id), {"captured_minor": money.captured_minor, "currency": money.currency}


class RefundFactConnector(_Observation):
    fact = "refund"

    def _seen(self, money: Money, payload: RefundFact) -> tuple[str, dict[str, Any]]:
        row = next((row for row in money.refunds if row["id"] == payload.refund_id), None)
        if row is None:
            raise ProviderError("permanent", "The provider shows no such refund for this payment.")
        if row["state"] == "failed":
            raise ProviderError("permanent", "The provider says this refund failed or was refused, so no money went back.")
        if row["state"] != "returned":
            raise ProviderError("retryable", "The provider has not finished this refund yet. A request is not money returned.")
        return row["id"], dict(row)


class DisputeFactConnector(_Observation):
    fact = "dispute"

    def _seen(self, money: Money, payload: DisputeFact) -> tuple[str, dict[str, Any]]:
        row = next((row for row in money.disputes if row["id"] == payload.dispute_id), None)
        if row is None or row["state"] != payload.state:
            raise ProviderError("permanent", "The provider does not show this dispute in that state.")
        return row["id"], dict(row)


class SettlementConnector(_Observation):
    fact = "settlement"
    limits = "This shows money in the merchant's balance at the provider. It is not proof of a bank payout."

    def _seen(self, money: Money, payload: Settlement) -> tuple[str, dict[str, Any]]:
        if money.settlement is None:
            raise ProviderError("permanent", "The provider shows no settlement for this payment.")
        if not money.settlement["available"]:
            raise ProviderError("retryable", "The provider is still holding this money. It is not in the balance yet.")
        return str(money.settlement["reference"]), dict(money.settlement)


def account_context(tenant_id: str, page: ActionReceipt) -> ConnectorContext:
    return shipping.connection_context(tenant_id, page.connection_id, provider=PAGES[page.action], account="payment account that made this page")


_SCOPES = {stripe_connect.PROVIDER: ("read_write",), paddle.PROVIDER: ("adjustment.read", "customer.read", "transaction.read"),
           razorpay.PROVIDER: ("read_write",)}


def _register(name: str, model: type[BaseModel], connector: _Observation, description: str, providers: tuple[str, ...] = tuple(_SCOPES)) -> None:
    register_action(ActionSpec(name=name, permission="read", risk_tier="R0", capability="payments", input_model=model, is_write=False,
                               description=description, required_scopes={provider: _SCOPES[provider] for provider in providers},
                               resources=lambda payload: {"payment_page": payload.page_receipt_id}))
    for provider in providers:
        register_connector(provider, name, connector)


_register(CAPTURE, Capture, CaptureConnector(), "Confirm from the provider that a payment page was paid in full")
_register(REFUND, RefundFact, RefundFactConnector(), "Confirm from the provider that one refund's money went back")
_register(DISPUTE, DisputeFact, DisputeFactConnector(), "Confirm from the provider the state of one bank dispute")
_register(SETTLEMENT, Settlement, SettlementConnector(), "Confirm that a payment reached the merchant's balance at the provider",
          (stripe_connect.PROVIDER,))
