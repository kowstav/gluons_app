"""A paid course, community seat or appointment, from offer to refund, on the real connectors.

Simulator evidence only. It rehearses that access follows the money. It never shows that a provider took
a payment, that a student signed in or that a host turned up.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from gluons import approvals, gateway, launch, provider_webhook_jobs, provider_webhooks
from gluons.commerce import digital
from gluons.commerce import payments as money
from gluons.connectors import calcom, circle, payments, razorpay, stripe_connect, teachable
from gluons.core import GluonsError, utcnow
from gluons.db.models import Approval, Job, LaunchPlan, ProviderWebhookEvent
from gluons.db.session import tenant_tx
from gluons.providers import simulator
from helpers import World
from provider_flow import automation, connect

FACTS = [payments.CAPTURE, payments.REFUND, payments.DISPUTE]
SEEDS = {"course": lambda tenant: teachable.seed_course(tenant, 501), "community": lambda tenant: (circle.seed_space(tenant, 501), circle.seed_person(tenant, "buyer@example.test"))}


class Studio:
    """One business that sells one thing online."""

    def __init__(self, world, kind: str = "course", *, pays: str = "stripe"):
        self.world, self.owner, self.kind, self.tenant = world, world.owner, kind, world.tenant_id
        delivery = 501
        if kind == "appointment":
            delivery = calcom.seed_event_type(self.tenant)
        else:
            SEEDS[kind](self.tenant)
        self.pays, self.delivers = connect(world, pays), connect(world, digital.KINDS[kind])
        currency = "INR" if pays == "razorpay" else "USD"
        self.automation_id = automation(world, [money.PAGE_ACTIONS[pays], money.REFUNDS[pays], digital.OPEN[kind], digital.END[kind], *FACTS],
                                        [self.pays, self.delivers], currency=currency)
        self.plan_id = launch.create_plan(world.owner, goal="Teach dyeing", country="US")["id"]
        self.offer = {"name": "Natural dyeing", "kind": kind, "automation_id": self.automation_id, "payment_connection_id": self.pays,
                      "delivery_connection_id": self.delivers, "delivery_id": delivery, "price_minor": 6_000, "currency": currency,
                      "return_url": "https://studio.example.test/thanks"}
        self.offer_id = digital.add_offer(self.owner, self.plan_id, digital.Offer(**self.offer))["offer_id"]
        self.pay = stripe_connect.simulate_customer_payment if pays == "stripe" else razorpay.simulate_customer_payment

    def approved(self, call) -> gateway.ActionResult:
        result = call()
        if result.status == "waiting_approval":
            with tenant_tx(self.tenant, self.world.user_id) as db:
                approvals.decide(db, self.owner, result.approval_id, "approve")
            result = call()
        return result

    def page(self, key: str = "sale") -> tuple[str, str]:
        made = self.approved(lambda: digital.sell(self.owner, self.plan_id, self.offer_id, idempotency_key=key))
        assert made.verified, (made.status, made.reasons, made.warnings)
        return made.receipt_id, made.provider_object_id

    def bought(self, key: str = "sale", **buyer: Any) -> str:
        receipt, page = self.page(key)
        self.pay(self.tenant, page, **buyer)
        return receipt

    def open(self, sale: str) -> gateway.ActionResult:
        slot = digital.Slot(start=(utcnow() + timedelta(days=30)).replace(minute=0, second=0, microsecond=0).isoformat(), time_zone="Asia/Kolkata")
        self._slot = getattr(self, "_slot", slot)
        return self.approved(lambda: digital.open_access(self.owner, self.plan_id, sale, slot=self._slot if self.kind == "appointment" else None))

    def end(self, sale: str) -> gateway.ActionResult:
        return self.approved(lambda: digital.end_access(self.owner, self.plan_id, sale))

    def refund(self, sale: str, amount: int = 6_000, key: str = "refund") -> gateway.ActionResult:
        result = self.approved(lambda: money.refund(self.owner, page_receipt_id=sale, amount_minor=amount, reason="Buyer asked", idempotency_key=key))
        assert result.verified, (result.status, result.reasons, result.warnings)
        return result

    def has_access(self, email: str = "buyer@example.test") -> bool:
        objects = simulator.state(digital.KINDS[self.kind], self.tenant).objects
        if self.kind == "course":
            return any(row.get("email") == email and any(c["course_id"] == 501 and c["is_active_enrollment"] for c in row.get("courses", []))
                       for key, row in objects.items() if key.startswith("user:"))
        if self.kind == "community":
            return any(row["community_member"]["email"] == email and row["status"] == "active" for key, row in objects.items()
                       if key.startswith("space_member:"))
        return any(row.get("status") == "accepted" for key, row in objects.items() if key.startswith("bk:"))

    def sale(self, sale: str) -> dict[str, Any]:
        rows = digital.sales(self.owner, self.plan_id)["offers"][0]["sales"]
        return next(row for row in rows if row["page_receipt_id"] == sale)


def _code(call) -> str:
    with pytest.raises(GluonsError) as error:
        call()
    return error.value.code


@pytest.mark.parametrize("pays", ["stripe", "razorpay"])
@pytest.mark.parametrize("kind", ["course", "community", "appointment"])
def test_access_opens_after_the_money_and_ends_after_all_of_it_went_back(world, kind, pays):
    studio = Studio(world, kind, pays=pays)
    sale, page = studio.page()
    assert _code(lambda: studio.open(sale)) == "PAYMENT_NOT_CAPTURED" and not studio.has_access()
    studio.pay(studio.tenant, page)
    opened = studio.open(sale)
    assert opened.verified, (opened.status, opened.reasons, opened.warnings)
    assert studio.has_access() and studio.sale(sale)["access"] == "open"
    assert studio.open(sale).receipt_id == opened.receipt_id  # Asking twice changes nothing.
    assert _code(lambda: studio.end(sale)) == "ACCESS_STILL_PAID"
    studio.refund(sale, 2_000, "part")
    assert _code(lambda: studio.end(sale)) == "ACCESS_STILL_PAID" and studio.has_access()
    studio.refund(sale, 4_000, "rest")
    ended = studio.end(sale)
    assert ended.verified, (ended.status, ended.reasons, ended.warnings)
    assert not studio.has_access() and studio.sale(sale)["access"] == "ended"
    assert _code(lambda: studio.open(sale)) == "ACCESS_ENDED"


def test_access_goes_to_the_buyer_the_payment_names(world):
    studio = Studio(world)
    sale = studio.bought(email="Asha@Example.test", name="Asha\r\nRao")
    assert studio.open(sale).verified and studio.has_access("asha@example.test")
    nameless = studio.bought("nameless", email=None)
    assert _code(lambda: studio.open(nameless)) == "BUYER_UNKNOWN"


def test_a_buyer_circle_does_not_know_is_reported_not_guessed(world):
    """Circle adds only people who already have a Circle login. The owner has to invite the others."""
    studio = Studio(world, "community")
    result = studio.open(studio.bought(email="new@example.test"))
    assert result.status == "failed" and not result.verified and not studio.has_access("new@example.test")


def test_a_refund_before_access_or_an_open_dispute_keeps_it_closed(world):
    studio = Studio(world)
    returned = studio.bought("a")
    studio.refund(returned)
    assert _code(lambda: studio.open(returned)) == "PAYMENT_RETURNED"
    disputed = studio.bought("b", email="b@example.test")
    payment = money.check(studio.owner, disputed)["payment_id"]
    stripe_connect.simulate_dispute(studio.tenant, payment)
    assert _code(lambda: studio.open(disputed)) == "PAYMENT_RETURNED" and not studio.has_access("b@example.test")


def test_an_open_dispute_keeps_access_and_a_lost_one_ends_it(world):
    studio = Studio(world)
    sale = studio.bought()
    studio.open(sale)
    dispute = stripe_connect.simulate_dispute(studio.tenant, money.check(studio.owner, sale)["payment_id"])
    assert _code(lambda: studio.end(sale)) == "ACCESS_STILL_PAID"
    stripe_connect.set_simulated(studio.tenant, "du", dispute, status="lost")
    assert studio.end(sale).verified and not studio.has_access()


def test_a_buyer_who_paid_twice_keeps_what_the_other_payment_pays_for(world):
    studio = Studio(world)
    first, second = studio.bought("one"), studio.bought("two")
    assert studio.open(first).verified
    again = studio.open(second)
    assert again.status == "failed" and "already_enrolled" in again.warnings[0]
    studio.refund(first, key="r1")
    assert _code(lambda: studio.end(first)) == "ACCESS_PAID_ELSEWHERE" and studio.has_access()
    studio.refund(second, key="r2")
    assert studio.end(first).verified and not studio.has_access()


def test_a_page_from_another_plan_or_business_opens_nothing(world):
    studio = Studio(world)
    sale = studio.bought()
    other_plan = launch.create_plan(world.owner, goal="Something else")["id"]
    assert _code(lambda: digital.open_access(studio.owner, other_plan, sale)) == "NOT_FOUND"
    assert _code(lambda: digital.open_access(World.create().owner, studio.plan_id, sale)) == "NOT_FOUND"
    with tenant_tx(studio.tenant) as db:
        db.get(LaunchPlan, studio.plan_id).branch_status = "PAUSED"
    assert _code(lambda: studio.open(sale)) == "PLAN_NOT_RUNNABLE"


def test_an_offer_must_fit_its_accounts(world):
    studio = Studio(world)
    wrong = digital.Offer(**{**studio.offer, "kind": "community"})
    assert _code(lambda: digital.add_offer(studio.owner, studio.plan_id, wrong)) == "PROVIDER_UNSUPPORTED"
    priced = digital.Offer(**{**studio.offer, "paddle_price_id": "pri_sim000001"})
    assert _code(lambda: digital.add_offer(studio.owner, studio.plan_id, priced)) == "VALIDATION_ERROR"
    booking = Studio(World.create(), "appointment")
    assert _code(lambda: digital.open_access(booking.owner, booking.plan_id, booking.bought())) == "SLOT_REQUIRED"


# --- Payment events --------------------------------------------------------------------------------

def _deliver(studio: Studio, event_type: str, obj: dict[str, Any]) -> None:
    """A signed simulator delivery through real ingress, then the worker's handler."""
    browser = replace(studio.owner, session_id="owner-browser")
    endpoint = getattr(studio, "_endpoint", None) or provider_webhooks.create_endpoint(browser, "stripe", connection_id=studio.pays)["id"]
    studio._endpoint = endpoint
    accepted = provider_webhooks.simulate(browser, endpoint, event_type=event_type, obj=obj)
    with tenant_tx(studio.tenant) as db:
        event = db.scalar(select(ProviderWebhookEvent.id).order_by(ProviderWebhookEvent.received_at.desc()).limit(1))
    assert accepted["status"] in ("accepted", "duplicate")
    provider_webhook_jobs._process(Job(tenant_id=studio.tenant, payload={"event_id": event}), "test-worker")


def _waiting(studio: Studio, action: str) -> list[str]:
    with tenant_tx(studio.tenant) as db:
        return list(db.scalars(select(Approval.id).where(Approval.action == action, Approval.status == "pending")))


def _approve(studio: Studio, action: str) -> None:
    [approval] = _waiting(studio, action)
    with tenant_tx(studio.tenant, studio.world.user_id) as db:
        approvals.decide(db, studio.owner, approval, "approve")


def test_a_payment_event_asks_the_owner_once_and_a_refund_event_ends_access(world):
    studio = Studio(world)
    sale, page = studio.page()
    paid = {"object": "checkout.session", "id": page, "status": "complete"}
    with pytest.raises(money.PaymentNotReady):
        _deliver(studio, "checkout.session.completed", paid)  # The event claims it. The provider does not show it.
    assert _waiting(studio, teachable.GRANT) == [] and not studio.has_access()
    studio.pay(studio.tenant, page)
    _deliver(studio, "checkout.session.completed", {**paid, "livemode": False})
    _approve(studio, teachable.GRANT)
    _deliver(studio, "checkout.session.completed", {**paid, "amount_total": 6_000})
    assert studio.has_access() and studio.sale(sale)["access"] == "open" and _waiting(studio, teachable.GRANT) == []
    payment = money.check(studio.owner, sale)["payment_id"]
    _deliver(studio, "charge.refunded", {"object": "charge", "id": "ch_x", "payment_intent": payment})
    assert _waiting(studio, teachable.REVOKE) == [] and studio.has_access()  # No refund at the provider, so nothing happens.
    studio.refund(sale)
    _deliver(studio, "charge.refunded", {"object": "charge", "id": "ch_x", "payment_intent": payment, "amount": 6_000})
    _approve(studio, teachable.REVOKE)
    _deliver(studio, "charge.refunded", {"object": "charge", "id": "ch_x", "payment_intent": payment, "amount": 6_000, "currency": "usd"})
    assert not studio.has_access() and studio.sale(sale)["access"] == "ended"


def test_an_event_for_an_unknown_page_does_nothing(world):
    studio = Studio(world)
    _deliver(studio, "checkout.session.completed", {"object": "checkout.session", "id": "cs_someone_else"})
    assert digital.sales(studio.owner, studio.plan_id)["offers"][0]["sales"] == []
