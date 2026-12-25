"""Unclear orders through the real workflow: nothing is written until a person settled what was unclear."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from gluons import approvals
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors.erpnext import CreateErpOrder, ErpOrderConnector
from gluons.core import utcnow
from gluons.db.models import Order, Organization
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle
from helpers import drain
from test_order_vertical import pending_approval, run_row


def send(world, automation_id, event_id, text, **payload):
    return lifecycle.submit_event(
        world.tenant_id, automation_id, source="email", source_event_id=event_id,
        payload={"text": text, "sender": "orders@harbor-bistro.com", "channel": "email", **payload})["run_id"]


def decide(world, run_id, decision="approve", resolution=None):
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approvals.decide(session, world.owner, pending_approval(world, run_id).id, decision, resolution=resolution)
    drain()


@pytest.fixture
def orders_task(world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.execute(update(Organization).values(timezone="America/Los_Angeles"))
    return world.supervised_automation()["id"]


def test_the_day_written_to_the_erp_is_the_day_the_owner_approved(world, erp, orders_task):
    run = send(world, orders_task, "no-day", "2 cases FISH-1")
    drain()
    approval = pending_approval(world, run)
    day = approval.records_after_preview["delivery_date"]
    assert day == (utcnow().astimezone(ZoneInfo("America/Los_Angeles")).date() + timedelta(days=1)).isoformat()
    assert "assumed, because the customer gave no day" in approval.summary and day in approval.summary
    decide(world, run)
    assert erp.orders()[0]["delivery_date"] == day
    assert run_row(world, run).status == "completed"


def test_tomorrow_is_counted_from_when_the_customer_wrote(world, erp, orders_task):
    # 21:30 on the evening of the day before, in California, is already the next day in UTC.
    zone = ZoneInfo("America/Los_Angeles")
    wrote = (datetime.now(zone) + timedelta(days=2)).replace(hour=21, minute=30, second=0, microsecond=0)
    run = send(world, orders_task, "evening", "2 cases FISH-1\nDeliver tomorrow", sent_at=wrote.isoformat())
    drain()
    approval = pending_approval(world, run)
    assert approval.records_after_preview["delivery_date"] == (wrote.date() + timedelta(days=1)).isoformat()
    assert "assumed" not in approval.summary


def test_a_day_that_passed_during_an_outage_is_not_written(world, erp, orders_task):
    wrote = utcnow() - timedelta(days=4)
    run = send(world, orders_task, "late", "2 cases FISH-1\nDeliver tomorrow", sent_at=wrote.isoformat())
    drain()
    approval = pending_approval(world, run)
    assert approval.kind == "review" and "already passed" in approval.summary
    assert erp.orders() == []


@pytest.mark.parametrize("extra", ["ship to our new warehouse", "cancel the rice", "bill us in euros", "We are tax exempt", "also send some olive oil"])
def test_a_request_outside_the_lines_stops_the_order_and_a_person_can_take_it_as_read(world, erp, orders_task, extra):
    run = send(world, orders_task, f"extra-{extra}", f"2 cases FISH-1\n{extra}")
    drain()
    review = pending_approval(world, run)
    assert review.kind == "review" and extra in review.summary and erp.orders() == []
    decide(world, run)
    # Settling the question is not permission to write. The exact order still needs its own approval.
    write = pending_approval(world, run)
    assert write.kind == "action" and write.action == "erp.order.create" and erp.orders() == []
    decide(world, run)
    assert len(erp.orders()) == 1 and run_row(world, run).status == "completed"


def test_a_reviewer_can_set_the_delivery_day(world, erp, orders_task):
    run = send(world, orders_task, "pick-day", "2 cases FISH-1\nDeliver next week")
    drain()
    day = (utcnow().date() + timedelta(days=9)).isoformat()
    decide(world, run, resolution={"delivery_date": day})
    decide(world, run)
    assert erp.orders()[0]["delivery_date"] == day


def test_a_correction_that_still_cannot_be_matched_asks_again(world, erp, orders_task):
    run = send(world, orders_task, "twice", "3 oil")
    drain()
    first = pending_approval(world, run).id
    decide(world, run, resolution={"lines": [{"item_text": "nothing like it", "quantity": 3}]})
    second = pending_approval(world, run)
    assert second.id != first and "nothing like it" in second.summary
    # The same correction again must ask again, not circle on the old answer.
    decide(world, run, resolution={"lines": [{"item_text": "nothing like it", "quantity": 3}]})
    assert pending_approval(world, run).id not in {first, second.id}
    decide(world, run, resolution={"lines": [{"item_text": "OIL-A", "quantity": 3}]})
    decide(world, run)
    assert [item["item_code"] for item in erp.orders()[0]["items"]] == ["OIL-A"]


def test_approving_a_line_nobody_corrected_writes_nothing(world, erp, orders_task):
    run = send(world, orders_task, "uncorrected", "3 oil")
    drain()
    decide(world, run)
    assert erp.orders() == [] and run_row(world, run).outcome["outcome"] == "escalated_to_human"


def test_the_same_item_twice_and_unread_files_ask_first(world, erp, orders_task):
    twice = send(world, orders_task, "same-sku", "2 cases FISH-1\n3 cases fish-1")
    photo = send(world, orders_task, "photo", "1 case FISH-1", attachments=[{"type": "image", "status": "requires_authorized_download"}])
    subject = send(world, orders_task, "subject", "4 cases FISH-1", subject="Please cancel yesterday's order")
    drain()
    assert "more than one line" in pending_approval(world, twice).summary
    assert "has not read" in pending_approval(world, photo).summary
    assert "cancel" in pending_approval(world, subject).summary
    with tenant_tx(world.tenant_id) as session:
        assert {order.status for order in session.execute(select(Order)).scalars()} == {"needs_review"}


def test_the_connector_never_picks_a_delivery_day():
    payload = CreateErpOrder.model_validate({"customer": "Harbor Bistro", "reference": "r-1", "items": [{"sku": "FISH-1", "quantity": 1, "unit_price_minor": 100}]})
    context = ConnectorContext.__new__(ConnectorContext)
    object.__setattr__(context, "environment", "simulator")
    with pytest.raises(ProviderError, match="no delivery day"):
        ErpOrderConnector().prepare(context, payload)


def test_the_reviewer_sees_the_message_beside_what_was_read(world, erp, orders_task):
    from gluons import orders as order_records
    from gluons.core import GluonsError

    run = send(world, orders_task, "see-both", "2 cases FISH-1\n3 oil")
    drain()
    review = pending_approval(world, run)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        shown = order_records.under_review(session, review.id)
    assert shown["message"] == "2 cases FISH-1\n3 oil" and shown["trust"] == "untrusted_customer_input"
    assert [line["problems"] for line in shown["lines"]] == [[], ["ambiguous_sku"]] and len(shown["lines"][1]["candidates"]) == 2
    assert {"sku", "name", "unit"} == set(shown["items"][0]) and not shown["duplicate"]
    decide(world, run, resolution={"lines": [{"item_text": "FISH-1", "quantity": 2}, {"item_text": "OIL-A", "quantity": 3}]})
    write = pending_approval(world, run)
    with tenant_tx(world.tenant_id, world.user_id) as session, pytest.raises(GluonsError):
        order_records.under_review(session, write.id)  # A write approval is not a review.


@pytest.mark.parametrize("answer", [
    {"lines": []}, {"lines": [{"item_text": "OIL-A"}]}, {"lines": [{"item_text": "OIL-A", "quantity": 0}]},
    {"lines": [{"item_text": "OIL-A", "quantity": 1.5}]}, {"lines": [{"item_text": "", "quantity": 1}]}, {"delivery_date": "Friday"},
])
def test_a_correction_that_makes_no_sense_never_reaches_the_order(answer):
    from pydantic import ValidationError

    from gluons.api.routes.oversight import Decide

    with pytest.raises(ValidationError):
        Decide(decision="approve", resolution=answer)


def days_ago(session_world, run_id, days):
    """Moves an order into the past, with the day that was assumed for it."""
    from gluons.db.models import Run
    from gluons.orders import order_business_key

    with tenant_tx(session_world.tenant_id) as session:
        row = session.scalar(select(Order).where(Order.run_id == run_id))
        run = session.get(Run, run_id)
        written_for = (datetime.fromisoformat(run.state["erp_payload"]["delivery_date"]) - timedelta(days=days)).date().isoformat()
        from gluons.orders import ResolvedLine
        row.business_key = order_business_key(row.customer_id, [ResolvedLine(**line) for line in row.lines], written_for)
        row.id = f"ord_{row.business_key[:24]}"
        row.created_at = row.created_at - timedelta(days=days)


def test_the_same_undated_order_a_week_later_is_a_new_order(world, erp, orders_task):
    first = send(world, orders_task, "week-1", "2 cases FISH-1")
    drain()
    decide(world, first)
    days_ago(world, first, 7)
    second = send(world, orders_task, "week-2", "2 cases FISH-1")
    drain()
    approval = pending_approval(world, second)
    assert approval.action == "erp.order.create" and "also ordered" not in approval.summary
    decide(world, second)
    assert len(erp.orders()) == 2


def test_the_same_undated_order_twice_in_a_day_still_asks(world, erp, orders_task):
    first = send(world, orders_task, "twice-1", "2 cases FISH-1")
    drain()
    decide(world, first)
    second = send(world, orders_task, "twice-2", "2 cases FISH-1")
    drain()
    assert "duplicate" in pending_approval(world, second).summary
    decide(world, second)
    assert len(erp.orders()) == 1


def test_a_repeat_a_day_later_is_shown_to_the_approver(world, erp, orders_task):
    first = send(world, orders_task, "near-1", "2 cases FISH-1")
    drain()
    decide(world, first)
    days_ago(world, first, 1)
    second = send(world, orders_task, "near-2", "2 cases FISH-1")
    drain()
    approval = pending_approval(world, second)
    assert approval.action == "erp.order.create" and "also ordered on" in approval.summary


def test_an_order_that_was_turned_down_can_be_sent_again(world, erp, orders_task):
    first = send(world, orders_task, "no-1", "2 cases FISH-1")
    drain()
    decide(world, first, "deny")
    second = send(world, orders_task, "no-2", "2 cases FISH-1")
    drain()
    assert pending_approval(world, second).action == "erp.order.create"
    decide(world, second)
    assert len(erp.orders()) == 1


@pytest.mark.parametrize(("text", "asks"), [("Deliver tomorrow", True), ("Deliver Wednesday", None), ("", False), ("Deliver 2099-01-01", None)])
def test_a_message_held_up_on_the_way_does_not_move_its_delivery_day(world, erp, orders_task, text, asks):
    zone = ZoneInfo("America/Los_Angeles")
    arrived = datetime.now(zone).replace(hour=8, minute=0)
    run = send(world, orders_task, f"late-{text}", f"2 cases FISH-1\n{text}", sent_at=arrived.isoformat(),
               written_at=(arrived - timedelta(hours=10)).isoformat())
    drain()
    approval = pending_approval(world, run)
    if asks is not None:
        assert ("arrived on" in approval.summary) is asks and (approval.kind == "review") is asks
    if asks:
        # The reviewer names the day, and that day is what gets written.
        day = (arrived + timedelta(days=2)).date().isoformat()
        decide(world, run, resolution={"delivery_date": day})
        assert pending_approval(world, run).records_after_preview["delivery_date"] == day


def test_an_attachment_that_never_came_is_asked_about(world, erp, orders_task):
    run = send(world, orders_task, "no-file", "Our order is attached\n2 cases FISH-1")
    drain()
    assert "none came with it" in pending_approval(world, run).summary
    fine = send(world, orders_task, "with-file", "Our order is attached\n3 cases FISH-1", attachment_ids=["art_1"])
    drain()
    assert pending_approval(world, fine).action == "erp.order.create"


def test_a_delivery_on_a_day_the_customer_is_closed_is_asked_once(world, erp, orders_task):
    zone = ZoneInfo("America/Los_Angeles")
    tomorrow = datetime.now(zone) + timedelta(days=1)
    run = send(world, orders_task, "closed", f"2 cases FISH-1\nWe're closed on {tomorrow:%A}s")
    drain()
    review = pending_approval(world, run)
    assert review.kind == "review" and "closed that day" in review.summary
    decide(world, run)
    assert pending_approval(world, run).action == "erp.order.create", "the reviewer said it is fine, so it isn't asked twice"


def test_a_product_named_like_a_container_still_matches(world, erp, orders_task):
    from gluons.core import new_id
    from gluons.db.models import CatalogItem

    with tenant_tx(world.tenant_id) as session:
        session.add(CatalogItem(id=new_id("cat"), tenant_id=world.tenant_id, sku="CAKE-1", name="Roll cakes", unit="each", unit_price_minor=500))
        session.add(CatalogItem(id=new_id("cat"), tenant_id=world.tenant_id, sku="HONEY-1", name="Honey", unit="jar", unit_price_minor=900))
    run = send(world, orders_task, "cakes", "2 roll cakes\n1 jar honey")
    drain()
    lines = pending_approval(world, run).records_after_preview["items"]
    assert [(line["sku"], line["quantity"]) for line in lines] == [("CAKE-1", 2), ("HONEY-1", 1)]
    wrong = send(world, orders_task, "tub", "1 tub honey")
    drain()
    assert "is in tub, but HONEY-1 sells by jar" in pending_approval(world, wrong).summary
