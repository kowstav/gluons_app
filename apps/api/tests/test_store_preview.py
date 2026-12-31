"""The store preview, the choices a feed post can offer, and the sales those posts add up to."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from gluons import events, launch, reports, tasks
from gluons.api.app import create_app
from gluons.archetypes import storefront
from gluons.authz import Role
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import AuditEvent, LaunchPlan, Notification
from gluons.db.session import tenant_tx


def _plan(world, archetype="print_on_demand_merch", floor=30, **fields) -> str:
    plan_id = new_id("lpl")
    with tenant_tx(world.tenant_id, world.owner.user_id) as session:
        session.add(LaunchPlan(id=plan_id, tenant_id=world.tenant_id, goal="Launch shirts", archetype_id=archetype, created_by=world.owner.user_id,
                               created_at=utcnow(), version=1, state={"guardrails": {"min_gross_margin_pct": floor}}, **fields))
    return plan_id


def _offer(world, plan_id: str, product="night_owl", amount="32.00", severity="action") -> str:
    with tenant_tx(world.tenant_id, world.owner.user_id) as session:
        events.notify(session, world.tenant_id, kind="cost_drift", title="Costs more now", severity=severity, facts=events.Facts(choices=[
            events.Choice(id="raise_price", label="Raise to $32", done="Raised.", sets_price=events.SetPrice(launch_plan_id=plan_id, product=product, amount=amount)),
            events.Choice(id="keep_price", label="Keep $29", done="Kept.")]))
        session.flush()
        return session.scalar(select(Notification.id).where(Notification.tenant_id == world.tenant_id, Notification.kind == "cost_drift")
                              .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(1))


@pytest.mark.parametrize("floor", [0, 10, 30, 45, 60, 80])
@pytest.mark.parametrize("cost", ["4.00", "12.80", "13.95", "40.00"])
def test_a_suggested_price_always_keeps_the_margin_floor_and_is_not_needlessly_high(floor, cost):
    price = storefront.price_for(Decimal(floor), Decimal(cost))
    assert storefront.margin(price, Decimal(cost)) >= floor
    endings = storefront.PRICE_ENDINGS
    lower = next(p for p in range(int(price) - 1, -1, -1) if p % 10 in endings)
    assert lower <= 0 or storefront.margin(Decimal(lower), Decimal(cost)) < floor + Decimal("0.1")


def test_a_floor_no_price_can_reach_is_refused():
    with pytest.raises(ValueError):
        storefront.price_for(Decimal("97.1"))


def test_preview_is_labelled_and_never_claims_to_be_published(world):
    shown = launch.storefront_preview(world.owner, _plan(world))
    assert shown["published"] is False and shown["status"] == "preview" and shown["basis"] == "planning_estimate"
    assert [p["price"] for p in shown["products"]] == ["29.00"] * 3 and {p["price_source"] for p in shown["products"]} == {"margin_floor"}


def test_a_business_without_printed_shirts_has_no_preview(world):
    with pytest.raises(GluonsError) as missing:
        launch.storefront_preview(world.owner, _plan(world, archetype="micro_saas_subscription"))
    assert missing.value.status == 404


def test_choosing_changes_the_preview_once_and_is_audited(world):
    plan_id = _plan(world)
    notice = _offer(world, plan_id)
    listed = next(n for n in tasks.notification_page(world.owner)["notifications"] if n["id"] == notice)
    assert listed["choices"] == [{"id": "raise_price", "label": "Raise to $32"}, {"id": "keep_price", "label": "Keep $29"}] and listed["outcome"] is None
    first = tasks.choose_notification_option(world.owner, notice, "raise_price")
    assert first == tasks.choose_notification_option(world.owner, notice, "raise_price")
    products = {p["id"]: p for p in launch.storefront_preview(world.owner, plan_id)["products"]}
    assert products["night_owl"]["price"] == "32.00" and products["night_owl"]["price_source"] == "owner" and products["slow_tide"]["price"] == "29.00"
    with pytest.raises(GluonsError) as changed:
        tasks.choose_notification_option(world.owner, notice, "keep_price")
    assert changed.value.status == 409
    after = next(n for n in tasks.notification_page(world.owner)["notifications"] if n["id"] == notice)
    assert after["acknowledged"] and after["read"] and after["outcome"] == "Raised."
    with tenant_tx(world.tenant_id, world.owner.user_id) as session:
        assert session.get(LaunchPlan, plan_id).version == 2
        assert len(session.scalars(select(AuditEvent).where(AuditEvent.event_type == "notification.chosen", AuditEvent.resource_id == notice)).all()) == 1


def test_keeping_the_price_decides_without_touching_the_plan(world):
    plan_id = _plan(world)
    tasks.choose_notification_option(world.owner, _offer(world, plan_id), "keep_price")
    with tenant_tx(world.tenant_id, world.owner.user_id) as session:
        assert session.get(LaunchPlan, plan_id).version == 1


def test_a_choice_is_refused_to_viewers_strangers_and_for_options_that_were_not_offered(world):
    notice = _offer(world, _plan(world))
    for principal, choice, status in ((replace(world.owner, role=Role.VIEWER), "raise_price", 403), (world.owner, "free_shirts", 404),
                                      (replace(world.owner, tenant_id=new_id("org")), "raise_price", 404)):
        with pytest.raises(GluonsError) as refused:
            tasks.choose_notification_option(principal, notice, choice)
        assert refused.value.status == status
    assert next(n for n in tasks.notification_page(world.owner)["notifications"] if n["id"] == notice)["outcome"] is None


def test_a_choice_about_a_cancelled_plan_changes_nothing(world):
    notice = _offer(world, _plan(world, branch_status="CANCELLED"))
    with pytest.raises(GluonsError) as closed:
        tasks.choose_notification_option(world.owner, notice, "raise_price")
    assert closed.value.status == 409
    assert not next(n for n in tasks.notification_page(world.owner)["notifications"] if n["id"] == notice)["acknowledged"]


def test_facts_refuse_anything_that_is_not_a_known_field():
    for bad in ({"amount": "12.345"}, {"amount": "-1"}, {"currency": "usd"}, {"orders": 0}, {"note": "x"},
                {"choices": [{"id": f"c{i}", "label": "x", "done": "x"} for i in range(4)]}):
        with pytest.raises(ValidationError):
            events.Facts(**bad)


def test_sales_add_up_one_currency_and_keep_the_sample_label(world):
    assert reports.operational(world.owner, period_days=7)["sales"] is None
    with tenant_tx(world.tenant_id, world.owner.user_id) as session:
        for amount, currency, orders, sample in (("58.00", "USD", 1, False), ("87.50", "USD", 3, True), ("40.00", "EUR", 1, False)):
            events.notify(session, world.tenant_id, kind="order_received", title="Order", facts=events.Facts(amount=amount, currency=currency, orders=orders, sample=sample))
        events.notify(session, world.tenant_id, kind="order_received", title="Order without an amount")
    sales = reports.operational(world.owner, period_days=7)["sales"]
    assert (sales["currency"], sales["total"], sales["orders"], sales["sample"]) == ("USD", "145.50", 4, True)
    assert sum(Decimal(v) for v in sales["daily_utc"].values()) == Decimal("145.50")


def test_the_demo_week_prices_itself_and_its_decision_reaches_the_store(monkeypatch, database):
    from gluons.config import get_settings
    monkeypatch.setenv("GLUONS_DEMO_MODE", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        headers = {"X-CSRF-Token": client.post("/v1/demo/sign-in").json()["csrf_token"]}
        posts = client.get("/v1/notifications", headers=headers).json()["notifications"]
        assert all(post["sample"] for post in posts)
        ask = next(post for post in posts if post["kind"] == "cost_drift")
        plan = client.get("/v1/business-launch/plans", headers=headers).json()["plans"][0]["id"]
        if not ask["acknowledged"]:
            assert client.post(f"/v1/notifications/{ask['id']}/choose", json={"choice": "raise_price"}, headers=headers).status_code == 200
        shown = client.get(f"/v1/business-launch/plans/{plan}/storefront", headers=headers).json()
        assert shown["name"] == "Northline Tees" and shown["products"][0]["price"] == "32.00"
        sales = client.get("/v1/reports/operational?period_days=7", headers=headers).json()["sales"]
        assert sales["total"] == "551.00" and sales["orders"] == 16 and sales["sample"] is True
    finally:
        get_settings.cache_clear()
