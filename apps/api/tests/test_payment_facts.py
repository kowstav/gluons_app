"""Paid, refunded, disputed and settled are four facts, on every payment provider, through the real gateway.

Simulator evidence only: it shows how Gluons reads and keeps apart what a provider reports, never that
a provider or a bank moved money.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from gluons import approvals, gateway
from gluons.api.app import create_app
from gluons.commerce import payments as money
from gluons.connectors import paddle, payments, razorpay, stripe_connect
from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Notification
from gluons.db.session import tenant_tx
from gluons.providers import simulator
from helpers import World
from provider_flow import automation, connect

FACTS = [payments.CAPTURE, payments.REFUND, payments.DISPUTE]


@dataclass(frozen=True)
class Provider:
    name: str
    currency: str
    page: Callable[[str], dict[str, Any]]
    pay: Callable[[str, str], Any]
    dispute: Callable[[str, dict[str, Any], str], str]
    end_dispute: Callable[[str, str, str], None]
    finish_refund: Callable[[str, str], None] = lambda tenant, refund: None

    def __str__(self) -> str:
        return self.name


def _set(provider: str, kind: str) -> Callable[..., None]:
    return lambda tenant, object_id, status: simulator.state(provider, tenant).objects[f"{kind}:{object_id}"].update(status=status)


STRIPE = Provider(
    "stripe", "USD", lambda tenant: {"product_name": "Dyeing course", "unit_amount_minor": 6_000, "quantity": 1, "currency": "USD", "reference": "sale-1",
                                     "success_url": "https://studio.example.test/thanks"},
    stripe_connect.simulate_customer_payment, lambda tenant, view, page: stripe_connect.simulate_dispute(tenant, view["payment_id"]), _set("stripe", "du"))
RAZORPAY = Provider(
    "razorpay", "INR", lambda tenant: {"amount_minor": 6_000, "currency": "INR", "description": "Dyeing course", "reference": "sale-1"},
    razorpay.simulate_customer_payment, lambda tenant, view, page: razorpay.simulate_dispute(tenant, view["payment_id"]), _set("razorpay", "disp"))
PADDLE = Provider(
    "paddle", "USD", lambda tenant: {"price_id": paddle.seed_price(tenant, 6_000, "USD"), "unit_amount_minor": 6_000, "quantity": 1, "currency": "USD",
                                     "reference": "sale-1"},
    paddle.simulate_customer_payment, lambda tenant, view, page: paddle.simulate_chargeback(tenant, page), lambda *_: None,
    paddle.simulate_refund_review)
every_provider = pytest.mark.parametrize("provider", [STRIPE, RAZORPAY, PADDLE], ids=str)


class Till:
    def __init__(self, world, provider: Provider, *, settlement: bool = False):
        self.world, self.owner, self.provider = world, world.owner, provider
        self.connection_id = connect(world, provider.name)
        extra = [payments.SETTLEMENT] if settlement else []
        self.automation_id = automation(world, [money.PAGE_ACTIONS[provider.name], money.REFUNDS[provider.name], *FACTS, *extra], [self.connection_id],
                                        currency=provider.currency)
        page = provider.page(world.tenant_id)
        made = self.approved(lambda: money.create_page(self.owner, automation_id=self.automation_id, connection_id=self.connection_id, payload=page,
                                                       idempotency_key="page"))
        assert made.verified, (made.status, made.reasons, made.warnings)
        self.page_id, self.page = made.receipt_id, made.provider_object_id

    def approved(self, call) -> gateway.ActionResult:
        result = call()
        if result.status == "waiting_approval":
            with tenant_tx(self.world.tenant_id, self.world.user_id) as db:
                approvals.decide(db, self.owner, result.approval_id, "approve")
            result = call()
        return result

    def pay(self) -> None:
        self.provider.pay(self.world.tenant_id, self.page)

    def check(self) -> dict[str, Any]:
        return money.check(self.owner, self.page_id)

    def refund(self, amount: int, key: str) -> gateway.ActionResult:
        return self.approved(lambda: money.refund(self.owner, page_receipt_id=self.page_id, amount_minor=amount, reason="Buyer asked", idempotency_key=key))

    def receipts(self, action: str) -> list[ActionReceipt]:
        with tenant_tx(self.world.tenant_id) as db:
            rows = db.scalars(select(ActionReceipt).where(ActionReceipt.action == action, ActionReceipt.verified.is_(True))).all()
            for row in rows:
                db.expunge(row)
        return list(rows)


def _code(call) -> str:
    with pytest.raises(GluonsError) as error:
        call()
    return error.value.code


def _facts(view: dict[str, Any]) -> list[str]:
    return [fact["fact"] for fact in view["facts"] if fact["verified"]]


@every_provider
def test_a_page_is_not_a_payment_and_a_payment_is_recorded_once(world, provider):
    till = Till(world, provider)
    waiting = till.check()
    assert not waiting["paid"] and waiting["facts"] == [] and _code(lambda: till.refund(100, "early")) == "PAYMENT_NOT_CAPTURED"
    till.pay()
    paid = till.check()
    assert paid["paid"] and paid["captured_minor"] == 6_000 and _facts(paid) == ["capture"]
    assert till.check()["facts"][0]["receipt_id"] == paid["facts"][0]["receipt_id"] and len(till.receipts(payments.CAPTURE)) == 1
    receipt = till.receipts(payments.CAPTURE)[0]
    # The receipt can show that two payments came from one buyer. It cannot show who that is.
    assert receipt.readback["buyer_hash"] and "buyer@" not in str(receipt.readback) and receipt.environment == "simulator"


@every_provider
def test_each_refund_has_its_own_receipt_and_only_a_full_return_ends_the_sale(world, provider):
    till = Till(world, provider)
    till.pay()
    till.check()
    first = till.refund(2_000, "part")
    assert first.verified, (first.status, first.reasons, first.warnings)
    if provider is PADDLE:
        # Paddle has only accepted the request. Nothing went back yet.
        under_review = till.check()
        assert under_review["returned_minor"] == 0 and _facts(under_review) == ["capture"]
    provider.finish_refund(world.tenant_id, first.provider_object_id)
    part = till.check()
    assert part["returned_minor"] == 2_000 and not part["fully_returned"] and _facts(part) == ["capture", "refund"]
    rest = till.refund(4_000, "rest")
    assert rest.verified, (rest.status, rest.reasons, rest.warnings)
    provider.finish_refund(world.tenant_id, rest.provider_object_id)
    done = till.check()
    assert done["fully_returned"] and len(till.receipts(payments.REFUND)) == 2
    # The payment itself still happened.
    assert done["paid"] and done["captured_minor"] == 6_000
    more = till.refund(100, "more")
    assert not more.verified and more.status == "failed"


@every_provider
def test_an_open_dispute_stops_refunds_and_tells_the_owner_once(world, provider):
    till = Till(world, provider)
    till.pay()
    dispute = provider.dispute(world.tenant_id, till.check(), till.page)
    seen = till.check()
    state = "lost" if provider is PADDLE else "open"  # Paddle records a chargeback once the bank has decided.
    assert [(row["id"], row["state"]) for row in seen["disputes"]] == [(dispute, state)] and "dispute" in _facts(seen)
    till.check()
    assert _code(lambda: till.refund(6_000, "double")) == "PAYMENT_DISPUTED"
    with tenant_tx(world.tenant_id) as db:
        assert db.scalar(select(func.count()).select_from(Notification).where(Notification.kind == "payment_dispute")) == 1
    if provider is PADDLE:
        paddle.simulate_chargeback(world.tenant_id, till.page, "chargeback_reverse")
    else:
        provider.end_dispute(world.tenant_id, dispute, "won")
    assert [row["state"] for row in till.check()["disputes"]] == ["won"]
    assert till.refund(6_000, "after").verified


def test_a_refund_that_fails_later_is_not_money_returned(world):
    till = Till(world, STRIPE)
    till.pay()
    refund = till.refund(6_000, "all")
    stripe_connect.set_simulated(world.tenant_id, "re", refund.provider_object_id, status="pending")
    assert not till.check()["fully_returned"]
    stripe_connect.set_simulated(world.tenant_id, "re", refund.provider_object_id, status="failed")
    view = till.check()
    assert view["returned_minor"] == 0 and _facts(view) == ["capture"]


@pytest.mark.parametrize(("status", "state"), [("warning_needs_response", "inquiry"), ("warning_closed", "closed"), ("appeal_under_review", "open"),
                                                ("something_new", "open"), ("lost", "lost")])
def test_an_unknown_dispute_state_counts_as_open(world, status, state):
    till = Till(world, STRIPE)
    till.pay()
    stripe_connect.simulate_dispute(world.tenant_id, till.check()["payment_id"], status=status)
    assert till.check()["disputes"][0]["state"] == state


def test_settlement_is_the_balance_not_the_bank(world):
    till = Till(world, STRIPE, settlement=True)
    till.pay()
    held = till.check()
    assert held["settlement"]["available"] is False and "settlement" not in _facts(held)
    stripe_connect.release_funds(world.tenant_id)
    assert "settlement" in _facts(till.check())
    record = till.receipts(payments.SETTLEMENT)[0].readback
    assert record["details"]["net_minor"] + record["details"]["fee_minor"] == 6_000 and record["bank_payout_verified"] is False


def test_facts_need_the_owners_policy_and_the_same_account(world):
    till = Till(world, STRIPE)
    till.pay()
    without = automation(world, [stripe_connect.CHECKOUT], [till.connection_id])
    refused = money.run(world.tenant_id, "test", payments.CAPTURE, without, till.connection_id, {"page_receipt_id": till.page_id}, "x")
    assert refused.status == "denied" and not refused.verified
    other = connect(world, "razorpay")
    both = automation(world, FACTS, [other])
    foreign = money.run(world.tenant_id, "test", payments.CAPTURE, both, other, {"page_receipt_id": till.page_id}, "y")
    assert foreign.status == "failed" and "same account" in foreign.warnings[0]
    assert _code(lambda: money.check(World.create().owner, till.page_id)) == "NOT_FOUND"


def test_a_page_the_provider_changed_is_not_trusted(world):
    till = Till(world, STRIPE)
    till.pay()
    stripe_connect.set_simulated(world.tenant_id, "cs", till.page, client_reference_id="someone-else")
    assert _code(till.check) == "EXTERNAL_UNAVAILABLE"


def test_payment_routes_need_a_signed_in_owner():
    client = TestClient(create_app())
    for path in ("/v1/payments/pages/rcp_x/check", "/v1/commerce/plans/lpl_x/sales/rcp_x/access"):
        assert client.post(path).status_code in (401, 403)
