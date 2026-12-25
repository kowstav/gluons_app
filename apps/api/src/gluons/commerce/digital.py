"""Selling a course, a community seat or an appointment: paid first, delivered second, ended with the refund.

An offer belongs to a launch plan. It says what is sold, for how much, and what the buyer gets. A sale
is a payment page Gluons made for that offer. Everything after that follows from receipts:

- access opens only after the provider shows the money, and only for the buyer the provider names;
- one payment opens access once, however often it is asked for or announced;
- access ends only when all the money went back, or the bank took it back. A partial refund, a refund
  still under review and an open dispute change nothing by themselves;
- access that ended does not open again for the same payment.

Every step still goes through the gateway, so the owner's policy and approvals decide.
"""
from __future__ import annotations

from datetime import UTC
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import audit, gateway
from gluons.actions import ProviderError
from gluons.authz import Principal
from gluons.commerce import payments as money_service
from gluons.commerce.service import _provider_failure
from gluons.connectors import calcom, circle, paddle, payments, razorpay, stripe_connect, teachable
from gluons.core import GluonsError, new_id, not_found, sha256_hex
from gluons.db.models import ActionReceipt, Automation, Connection, LaunchEvidence, LaunchPlan
from gluons.db.session import tenant_tx

OFFER, ACCESS, ENDED = "digital_offer", "digital_access", "digital_access_ended"
KINDS = {"course": teachable.PROVIDER, "community": circle.PROVIDER, "appointment": calcom.PROVIDER}
OPEN = {"course": teachable.GRANT, "community": circle.ADD, "appointment": calcom.BOOK}
END = {"course": teachable.REVOKE, "community": circle.REMOVE, "appointment": calcom.CANCEL}


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    kind: Literal["course", "community", "appointment"]
    automation_id: str = Field(min_length=3, max_length=40)
    payment_connection_id: str = Field(min_length=3, max_length=40)
    delivery_connection_id: str = Field(min_length=3, max_length=40)
    delivery_id: int = Field(ge=1, description="The course, space or event type at the provider")
    price_minor: int = Field(ge=100, le=99_999_999)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    return_url: str = Field(pattern=r"^https://[^\s]+$", max_length=2000, description="Where the buyer lands after paying")
    paddle_price_id: str | None = Field(default=None, pattern=r"^pri_[a-z0-9]{6,40}$", description="Needed when Paddle sells it")


class Slot(BaseModel):
    """The time the buyer chose. Who they are still comes from the payment."""

    model_config = ConfigDict(extra="forbid")
    start: str = Field(max_length=40)
    time_zone: str = Field(min_length=1, max_length=64)


def _plan(session: Session, plan_id: str, *, running: bool = True) -> LaunchPlan:
    plan = session.get(LaunchPlan, plan_id)
    if plan is None:
        raise not_found("Business launch plan")
    if running and plan.branch_status in ("PAUSED", "CANCELLED"):
        raise GluonsError("PLAN_NOT_RUNNABLE", "Resume an uncancelled plan first.", status=409)
    return plan


def _require(principal: Principal) -> None:
    principal.require("launch:write")
    principal.require("automations:write")


def add_offer(principal: Principal, plan_id: str, offer: Offer) -> dict[str, Any]:
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        plan = _plan(session, plan_id)
        pays, delivers = session.get(Connection, offer.payment_connection_id), session.get(Connection, offer.delivery_connection_id)
        if session.get(Automation, offer.automation_id) is None or pays is None or delivers is None:
            raise not_found("Automation or connection")
        if pays.provider not in money_service.PAGE_ACTIONS or delivers.provider != KINDS[offer.kind]:
            raise GluonsError("PROVIDER_UNSUPPORTED", "Choose a payment account, and the account that delivers this kind of offer.", status=422)
        if (pays.provider == paddle.PROVIDER) != (offer.paddle_price_id is not None):
            raise GluonsError("VALIDATION_ERROR", "A Paddle offer needs its Paddle price, and only a Paddle offer has one.", status=422)
        if pays.environment != delivers.environment:
            raise GluonsError("ENVIRONMENT_MISMATCH", "The payment and delivery accounts must both be real, or both be for testing.", status=409)
        row = LaunchEvidence(id=new_id("lev"), tenant_id=principal.tenant_id, plan_id=plan.id, stage=plan.stage, kind=OFFER, source="gluons",
                             is_test=pays.environment != "production", detail={**offer.model_dump(), "payment_provider": pays.provider})
        session.add(row)
        audit.record(session, tenant_id=principal.tenant_id, category="business_launch", event_type="launch.offer_added", actor=principal,
                     resource_type="launch_plan", resource_id=plan.id, data={"offer_id": row.id, "kind": offer.kind})
        return {"offer_id": row.id, "plan_id": plan.id, **row.detail}


def sell(principal: Principal, plan_id: str, offer_id: str, *, idempotency_key: str) -> gateway.ActionResult:
    """Make one payment page for one buyer. The page's reference ties it to this offer."""
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _plan(session, plan_id)
        offer = _offer(session, plan_id, offer_id)
    reference = f"{offer_id}-{sha256_hex(idempotency_key)[:12]}"
    payload = {
        stripe_connect.PROVIDER: {"product_name": offer["name"], "unit_amount_minor": offer["price_minor"], "quantity": 1, "success_url": offer["return_url"]},
        paddle.PROVIDER: {"price_id": offer["paddle_price_id"], "unit_amount_minor": offer["price_minor"], "quantity": 1},
        razorpay.PROVIDER: {"amount_minor": offer["price_minor"], "description": offer["name"], "callback_url": offer["return_url"]},
    }[offer["payment_provider"]]
    return money_service.create_page(principal, automation_id=offer["automation_id"], connection_id=offer["payment_connection_id"],
                                     payload={**payload, "currency": offer["currency"], "reference": reference}, idempotency_key=idempotency_key)


def _offer(session: Session, plan_id: str, offer_id: str) -> dict[str, Any]:
    row = session.get(LaunchEvidence, offer_id)
    if row is None or row.kind != OFFER or row.plan_id != plan_id:
        raise not_found("Offer")
    return dict(row.detail)


def _sale(session: Session, page_receipt_id: str) -> tuple[str, str, dict[str, Any], ActionReceipt] | None:
    """The plan and offer a payment page was made for, or None when it was not made for one."""
    page = money_service.page_receipt(session, page_receipt_id)
    offer = session.get(LaunchEvidence, str((page.expected or {}).get("reference", "")).rpartition("-")[0])
    if offer is None or offer.kind != OFFER or page.connection_id != offer.detail["payment_connection_id"]:
        return None
    session.expunge(page)
    return offer.plan_id, offer.id, dict(offer.detail), page


def _evidence(session: Session, plan_id: str, kind: str, page_receipt_id: str) -> LaunchEvidence | None:
    return session.scalar(select(LaunchEvidence).where(LaunchEvidence.plan_id == plan_id, LaunchEvidence.kind == kind,
                                                       LaunchEvidence.detail["page_receipt_id"].as_string() == page_receipt_id).limit(1))


def _of_plan(session: Session, plan_id: str, page_receipt_id: str) -> tuple[str, dict[str, Any], ActionReceipt]:
    sale = _sale(session, page_receipt_id)
    if sale is None or sale[0] != plan_id:
        raise not_found("Sale")
    return sale[1:]


def open_access(principal: Principal, plan_id: str, page_receipt_id: str, *, slot: Slot | None = None) -> gateway.ActionResult:
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _plan(session, plan_id)
        _of_plan(session, plan_id, page_receipt_id)
    return _open(principal.tenant_id, principal.actor_id, plan_id, page_receipt_id, slot)


def _open(tenant_id: str, actor: str, plan_id: str, page_receipt_id: str, slot: Slot | None) -> gateway.ActionResult:
    with tenant_tx(tenant_id) as session:
        offer_id, offer, page = _of_plan(session, plan_id, page_receipt_id)
        if _evidence(session, plan_id, ENDED, page_receipt_id) is not None:
            raise GluonsError("ACCESS_ENDED", "This payment was returned and its access ended. A new purchase needs a new payment.", status=409)
    view = money_service.refresh(tenant_id, actor, page_receipt_id)
    captured = next((fact for fact in view["facts"] if fact["fact"] == "capture" and fact["verified"]), None)
    if captured is None:
        raise GluonsError("PAYMENT_NOT_CAPTURED", "The provider does not show this page as paid yet.", status=409)
    if view["fully_returned"] or any(row["state"] in ("open", "lost") for row in view["disputes"]):
        raise GluonsError("PAYMENT_RETURNED", "This money was returned or is being disputed, so access stays closed.", status=409)
    try:
        money = payments.read_money(payments.account_context(tenant_id, page), page.id)
    except ProviderError as exc:
        raise _provider_failure(exc) from exc
    if not money.email:
        raise GluonsError("BUYER_UNKNOWN", "The payment does not name the buyer's email, so Gluons cannot tell who to give access to.", status=409)
    result = money_service.run(tenant_id, actor, OPEN[offer["kind"]], offer["automation_id"], offer["delivery_connection_id"],
                               _open_payload(offer, page, money, slot), f"access:{page.id}", f"Give the buyer access to {offer['name']}")
    if result.verified:
        _record(tenant_id, actor, plan_id, ACCESS, page, result, {"offer_id": offer_id, "capture_receipt_id": captured["receipt_id"],
                                                                "buyer_hash": view["buyer_hash"]})
    return result


def _open_payload(offer: dict[str, Any], page: ActionReceipt, money: payments.Money, slot: Slot | None) -> dict[str, Any]:
    name = " ".join((money.name or "").split())[:200] or "Customer"
    if offer["kind"] == "course":
        return {"email": money.email, "name": name, "course_id": offer["delivery_id"], "reference": page.id}
    if offer["kind"] == "community":
        return {"email": money.email, "space_id": offer["delivery_id"], "reference": page.id}
    if slot is None:
        raise GluonsError("SLOT_REQUIRED", "Say which time the buyer chose.", status=422)
    return {"event_type_id": offer["delivery_id"], "start": slot.start, "attendee_name": name, "attendee_email": money.email,
            "attendee_time_zone": slot.time_zone, "reference": page.id}


def end_access(principal: Principal, plan_id: str, page_receipt_id: str) -> gateway.ActionResult:
    """Works on a paused or cancelled plan too: a customer's refund does not wait for the plan."""
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _plan(session, plan_id, running=False)
        _of_plan(session, plan_id, page_receipt_id)
    return _end(principal.tenant_id, principal.actor_id, plan_id, page_receipt_id)


def _end(tenant_id: str, actor: str, plan_id: str, page_receipt_id: str) -> gateway.ActionResult:
    with tenant_tx(tenant_id) as session:
        _, offer, page = _of_plan(session, plan_id, page_receipt_id)
        opened = _evidence(session, plan_id, ACCESS, page_receipt_id)
        receipt = session.get(ActionReceipt, opened.receipt_id) if opened and opened.receipt_id else None
        if receipt is None:
            raise GluonsError("ACCESS_NOT_OPEN", "Gluons never opened access for this payment.", status=409)
        given, object_id = dict(receipt.expected or {}), receipt.provider_object_id
    view = money_service.refresh(tenant_id, actor, page_receipt_id)
    proven = {(fact["fact"], fact.get("state")) for fact in view["facts"] if fact["verified"]}
    if not (view["fully_returned"] and ("refund", None) in proven) and ("dispute", "lost") not in proven:
        raise GluonsError("ACCESS_STILL_PAID", "The buyer has not had all their money back, so their access stays open.", status=409)
    if offer["kind"] != "appointment" and _paid_elsewhere(tenant_id, actor, offer, page_receipt_id, view["buyer_hash"]):
        raise GluonsError("ACCESS_PAID_ELSEWHERE", "The buyer has another payment for the same thing, so their access stays open.", status=409)
    # The page id keeps two refunds of the same buyer apart, so each gets its own approval.
    reason = f"Payment returned ({page.id})"
    payload = {
        "course": lambda: {"email": given["email"], "course_id": offer["delivery_id"], "reason": reason},
        "community": lambda: {"email": given["email"], "space_id": offer["delivery_id"], "reference": page.id},
        "appointment": lambda: {"booking_uid": object_id, "reason": reason},
    }[offer["kind"]]()
    result = money_service.run(tenant_id, actor, END[offer["kind"]], offer["automation_id"], offer["delivery_connection_id"], payload,
                               f"access-end:{page.id}", f"End the refunded buyer's access to {offer['name']}")
    if result.verified:
        _record(tenant_id, actor, plan_id, ENDED, page, result, {"returned_minor": view["returned_minor"]})
    return result


def _paid_elsewhere(tenant_id: str, actor: str, offer: dict[str, Any], page_receipt_id: str, buyer_hash: str | None) -> bool:
    with tenant_tx(tenant_id) as session:
        captures = session.scalars(select(ActionReceipt).where(
            ActionReceipt.action == payments.CAPTURE, ActionReceipt.verified.is_(True),
            ActionReceipt.readback["buyer_hash"].as_string() == buyer_hash)).all()
        others = []
        for capture in captures:
            other = str((capture.expected or {}).get("page_receipt_id"))
            sale = _sale(session, other) if other != page_receipt_id else None
            if sale and all(sale[2][name] == offer[name] for name in ("delivery_connection_id", "delivery_id")):
                others.append(other)
    views = [money_service.refresh(tenant_id, actor, other) for other in others]
    return any(view["paid"] and not view["fully_returned"] and not any(row["state"] == "lost" for row in view["disputes"]) for view in views)


def _record(tenant_id: str, actor: str, plan_id: str, kind: str, page: ActionReceipt, result: gateway.ActionResult, detail: dict[str, Any]) -> None:
    with tenant_tx(tenant_id) as session:
        plan = session.get(LaunchPlan, plan_id, with_for_update=True)
        if plan is None or _evidence(session, plan_id, kind, page.id) is not None:
            return
        session.add(LaunchEvidence(id=new_id("lev"), tenant_id=tenant_id, plan_id=plan_id, stage=plan.stage, kind=kind, source="gluons",
                                   is_test=page.environment != "production", receipt_id=result.receipt_id,
                                   detail={"page_receipt_id": page.id, **detail}))
        audit.record(session, tenant_id=tenant_id, category="business_launch", event_type=f"launch.{kind}", actor=actor,
                     resource_type="launch_plan", resource_id=plan_id, data={"receipt_id": result.receipt_id})


def follow_payment(tenant_id: str, view: dict[str, Any]) -> gateway.ActionResult | None:
    """After a payment event: open or end access as the money says. The gateway still asks the owner where the
    policy says so. An appointment waits for the buyer's time, so only ending one follows by itself."""
    page_id = view["page_receipt_id"]
    with tenant_tx(tenant_id) as session:
        sale = _sale(session, page_id)
        if sale is None:
            return None
        plan_id, _, offer, _ = sale
        plan = session.get(LaunchPlan, plan_id)
        opened, ended = (_evidence(session, plan_id, kind, page_id) is not None for kind in (ACCESS, ENDED))
        running = plan is not None and plan.branch_status not in ("PAUSED", "CANCELLED")
    gone = view["fully_returned"] or any(row["state"] == "lost" for row in view["disputes"])
    if opened and not ended and gone:
        try:
            return _end(tenant_id, "payment_update", plan_id, page_id)
        except GluonsError as exc:
            if exc.code == "ACCESS_PAID_ELSEWHERE":
                return None
            raise
    held = gone or any(row["state"] == "open" for row in view["disputes"])
    if view["paid"] and running and not opened and not ended and not held and offer["kind"] != "appointment":
        return _open(tenant_id, "payment_update", plan_id, page_id, None)
    return None


def sales(principal: Principal, plan_id: str) -> dict[str, Any]:
    """Offers and their sales from stored receipts. Shows no buyer's name or address."""
    principal.require("launch:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _plan(session, plan_id, running=False)
        offers = session.scalars(select(LaunchEvidence).where(LaunchEvidence.plan_id == plan_id, LaunchEvidence.kind == OFFER)
                                 .order_by(LaunchEvidence.recorded_at)).all()
        rows = []
        for offer in offers:
            pages = session.scalars(select(ActionReceipt).where(
                ActionReceipt.action.in_(payments.PAGES), ActionReceipt.verified.is_(True),
                ActionReceipt.expected["reference"].as_string().startswith(offer.id)).order_by(ActionReceipt.created_at.desc()).limit(200)).all()
            rows.append({"offer_id": offer.id, "name": offer.detail["name"], "kind": offer.detail["kind"], "price_minor": offer.detail["price_minor"],
                         "currency": offer.detail["currency"], "is_test": offer.is_test, "sales": [_sale_view(session, plan_id, page) for page in pages]})
    return {"plan_id": plan_id, "offers": rows, "notice": "A payment page is not a sale. Paid and access appear only after the provider was read."}


def _sale_view(session: Session, plan_id: str, page: ActionReceipt) -> dict[str, Any]:
    captured = money_service.proof(session, page.id, payments.CAPTURE)
    opened, ended = _evidence(session, plan_id, ACCESS, page.id), _evidence(session, plan_id, ENDED, page.id)
    return {"page_receipt_id": page.id, "created_at": page.created_at.astimezone(UTC).isoformat(),
            "capture_receipt_id": captured.id if captured else None, "access_receipt_id": opened.receipt_id if opened else None,
            "access_ended_receipt_id": ended.receipt_id if ended else None,
            "access": "ended" if ended else "open" if opened else "not_open"}
