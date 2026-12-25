"""What happened to a customer's money, in one view, whichever provider holds it.

This module turns the provider's current state into receipts, one per fact, through the gateway. It
never decides that money moved: only `connectors.payments` does, by reading the provider twice.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select

from gluons import events, gateway
from gluons.actions import ProviderError
from gluons.authz import Principal
from gluons.commerce.service import _provider_failure
from gluons.connectors import paddle, payments, razorpay, stripe_connect
from gluons.core import GluonsError, not_found
from gluons.db.models import ActionReceipt, Automation, Connection
from gluons.db.session import tenant_tx

ACTING_MODES = ("supervised", "live")
REFUNDS = {stripe_connect.PROVIDER: stripe_connect.REFUND, paddle.PROVIDER: paddle.REFUND, razorpay.PROVIDER: razorpay.REFUND}
PAGE_ACTIONS = {provider: action for action, provider in payments.PAGES.items()}
# Events that say a page was paid. If the page does not show it yet, the job looks again later.
PAID_EVENTS = {"checkout.session.completed", "transaction.completed", "payment_link.paid"}
MAX_PAGES = 20


class PaymentNotReady(RuntimeError):
    """The worker's normal backoff applies."""


def run(tenant_id: str, actor: str, action: str, automation_id: str | None, connection_id: str | None, payload: dict[str, Any],
        key: str, title: str | None = None) -> gateway.ActionResult:
    with tenant_tx(tenant_id) as session:
        automation = session.get(Automation, automation_id) if automation_id else None
        if automation is None:
            raise not_found("Automation")
        mode = automation.mode
    return gateway.execute(gateway.ActionRequest(tenant_id=tenant_id, automation_id=automation_id, connection_id=connection_id, action=action,
                                                 input=payload, idempotency_key=key, mode=mode, actor=actor, skill_actions=(action,), title=title))


def page_receipt(session: Any, receipt_id: str) -> ActionReceipt:
    receipt = session.get(ActionReceipt, receipt_id)
    if receipt is None or receipt.action not in payments.PAGES:
        raise not_found("Payment page")
    return receipt


def create_page(principal: Principal, *, automation_id: str, connection_id: str, payload: dict[str, Any], idempotency_key: str) -> gateway.ActionResult:
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        connection = session.get(Connection, connection_id)
        if connection is None or connection.provider not in PAGE_ACTIONS:
            raise not_found("Payment connection")
        action = PAGE_ACTIONS[connection.provider]
    return run(principal.tenant_id, principal.actor_id, action, automation_id, connection_id, payload, idempotency_key, "Approve this payment page")


def _money(tenant_id: str, page: ActionReceipt) -> payments.Money:
    if not page.verified:
        raise GluonsError("INSUFFICIENT_EVIDENCE", "This payment page is not verified yet.", status=409)
    try:
        return payments.read_money(payments.account_context(tenant_id, page), page.id)
    except ProviderError as exc:
        raise _provider_failure(exc) from exc


def refund(principal: Principal, *, page_receipt_id: str, amount_minor: int, reason: str, idempotency_key: str) -> gateway.ActionResult:
    """Ask for a refund of a paid page. A bank dispute may already be taking the same money back, so an open or
    lost one stops this: the owner settles it at the provider."""
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        page = page_receipt(session, page_receipt_id)
        session.expunge(page)
    money = _money(principal.tenant_id, page)
    if not money.paid:
        raise GluonsError("PAYMENT_NOT_CAPTURED", "The provider does not show this page as paid, so there is nothing to refund.", status=409)
    if money.disputed("open", "lost"):
        raise GluonsError("PAYMENT_DISPUTED", "The customer's bank is already claiming this money back. Settle the dispute at the provider first.", status=409)
    shared = {"amount_minor": amount_minor, "currency": money.currency}
    payload = {
        stripe_connect.PROVIDER: {**shared, "payment_intent": money.payment_id},
        paddle.PROVIDER: {**shared, "transaction_id": money.payment_id, "reason": reason},
        razorpay.PROVIDER: {**shared, "payment_id": money.payment_id, "reference": page.id},
    }[money.provider]
    return run(principal.tenant_id, principal.actor_id, REFUNDS[money.provider], page.automation_id, page.connection_id, payload,
               idempotency_key, "Approve this refund")


def check(principal: Principal, page_receipt_id: str) -> dict[str, Any]:
    principal.require("automations:write")
    return refresh(principal.tenant_id, principal.actor_id, page_receipt_id)


def refresh(tenant_id: str, actor: str, page_receipt_id: str) -> dict[str, Any]:
    """Read the provider now and keep one receipt for each fact that holds. Repeats find the same receipts."""
    with tenant_tx(tenant_id) as session:
        page = page_receipt(session, page_receipt_id)
        session.expunge(page)
    money = _money(tenant_id, page)
    wanted: list[tuple[str, str, dict[str, Any], str]] = []
    if money.paid:
        wanted.append(("capture", payments.CAPTURE, {}, "capture"))
        wanted += [("refund", payments.REFUND, {"refund_id": row["id"]}, f"refund:{row['id']}") for row in money.refunds if row["state"] == "returned"]
        wanted += [("dispute", payments.DISPUTE, {"dispute_id": row["id"], "state": row["state"]}, f"dispute:{row['id']}:{row['state']}")
                   for row in money.disputes]
        if money.settlement and money.settlement["available"]:
            wanted.append(("settlement", payments.SETTLEMENT, {}, "settlement"))
    facts = []
    for fact, action, extra, key in wanted:
        result = run(tenant_id, actor, action, page.automation_id, page.connection_id, {"page_receipt_id": page.id, **extra}, f"{key}:{page.id}")
        facts.append({"fact": fact, "receipt_id": result.receipt_id, "verified": result.verified, "status": result.status,
                      "reasons": list(result.reasons), **extra})
        if fact == "dispute" and result.verified and not result.duplicate and extra["state"] in ("open", "lost"):
            _tell_owner(tenant_id, page.id, extra["state"])
    return {"page_receipt_id": page.id, "environment": page.environment, "provider": money.provider, "paid": money.paid, **money.record(),
            "fully_returned": money.fully_returned, "facts": facts,
            "notice": "Each fact is the provider's own record. Money in the provider's balance is not proof of a bank payout."}


def _tell_owner(tenant_id: str, page_receipt_id: str, state: str) -> None:
    title, body = {
        "open": ("A customer's bank opened a dispute", "Answer it at the payment provider before its deadline. Gluons never answers a dispute for you."),
        "lost": ("A payment dispute was lost", "The bank returned the money to the customer."),
    }[state]
    with tenant_tx(tenant_id) as session:
        events.notify(session, tenant_id, kind="payment_dispute", severity="action", link="/connections", title=title, body=body,
                      resource_type="action_receipt", resource_id=page_receipt_id)


def proof(session: Any, page_receipt_id: str, action: str) -> ActionReceipt | None:
    return session.scalar(select(ActionReceipt).where(
        ActionReceipt.action == action, ActionReceipt.verified.is_(True), ActionReceipt.status == "succeeded",
        ActionReceipt.expected["page_receipt_id"].as_string() == page_receipt_id).order_by(ActionReceipt.verified_at.desc()).limit(1))


def on_event(tenant_id: str, connection_id: str, event_type: str, summary: dict[str, Any]) -> list[dict[str, Any]]:
    """A signed payment event is a prompt to look, never evidence. Gluons reads the provider for the pages it made."""
    named = {str(value) for value in (summary.get("id"), summary.get("payment")) if value}
    if not named:
        return []
    with tenant_tx(tenant_id) as session:
        captured = session.scalars(select(ActionReceipt.expected["page_receipt_id"].as_string()).where(
            ActionReceipt.action == payments.CAPTURE, ActionReceipt.connection_id == connection_id, ActionReceipt.verified.is_(True),
            ActionReceipt.provider_object_id.in_(named)).limit(MAX_PAGES)).all()
        pages = session.scalars(select(ActionReceipt.id).where(
            ActionReceipt.action.in_(payments.PAGES), ActionReceipt.connection_id == connection_id, ActionReceipt.verified.is_(True),
            or_(ActionReceipt.provider_object_id.in_(named), ActionReceipt.id.in_([page for page in captured if page]))).limit(MAX_PAGES)).all()
    views = [refresh(tenant_id, "payment_update", page) for page in pages]
    if event_type in PAID_EVENTS and any(not view["paid"] for view in views):
        raise PaymentNotReady("The provider does not show this payment yet.")
    return views
