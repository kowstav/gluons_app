"""A finished order can start a shipping draft. Nothing that was stopped, refused or unconfirmed gets through the link."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Run
from gluons.db.session import tenant_tx
from gluons.runtime import handoffs, lifecycle
from helpers import drain, order_event
from test_order_vertical import approve, pending_approval, run_row


@pytest.fixture
def linked(world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    world.orders = world.supervised_automation()["id"]
    draft = lifecycle.create(world.owner, skill_id="outbound_shipping_management", config={})
    lifecycle.start_trial(world.owner, draft["id"], "shadow", draft["version"])
    world.shipping = draft["id"]
    handoffs.configure(world.owner, world.orders, world.shipping, version(world, world.orders))
    return world


def version(world, automation_id):
    return lifecycle.get(world.owner, automation_id)["version"]


def shipping_runs(world):
    with tenant_tx(world.tenant_id) as session:
        return list(session.scalars(select(Run).where(Run.automation_id == world.shipping)))


def order(world, event, text="2 cases FISH-1", decision="approve"):
    run = order_event(world, world.orders, event, text)["run_id"]
    drain()
    if decision:
        from gluons import approvals
        with tenant_tx(world.tenant_id, world.user_id) as session:
            approvals.decide(session, world.owner, pending_approval(world, run).id, decision)
        drain()
    return run


def test_a_confirmed_order_starts_one_shipping_draft_that_writes_nothing(linked, erp):
    run = order(linked, "ship-1")
    drain()
    [draft] = shipping_runs(linked)
    facts = draft.input["facts"]
    assert facts["order_basis"] == "confirmed_order_record" and facts["order_record"] == erp.orders()[0]["name"]
    assert facts["order_lines"] == [{"sku": "FISH-1", "quantity": 2}] and draft.input["source_evidence"] == [run]
    assert draft.mode == "shadow" and draft.policy_id is None, "the permission for orders doesn't travel with the order"
    with tenant_tx(linked.tenant_id) as session:
        assert session.scalars(select(ActionReceipt.run_id)).all() == [run]
    assert run_row(linked, run).outcome["trial_handoff"]["status"] == "queued"
    order_event(linked, linked.orders, "ship-1")
    drain()
    assert len(shipping_runs(linked)) == 1


def test_refused_altered_repeated_and_stopped_orders_pass_nothing_on(linked, erp):
    order(linked, "refused", decision="deny")
    altered = order(linked, "altered", "4 cases FISH-1", decision=None)
    erp.fault(alter_next=True)
    approve(linked, pending_approval(linked, altered).id)
    drain()
    waiting = order(linked, "waiting", "5 cases FISH-1", decision=None)
    lifecycle.cancel(linked.owner, linked.orders, version(linked, linked.orders))
    drain()
    assert run_row(linked, waiting).status == "cancelled" and shipping_runs(linked) == []


@pytest.mark.parametrize("stop", ["pause", "cancel"])
def test_a_stopped_shipping_draft_is_not_restarted_by_an_order(linked, stop):
    getattr(lifecycle, stop)(linked.owner, linked.shipping, version(linked, linked.shipping))
    drain()
    run = order(linked, f"after-{stop}")
    assert run_row(linked, run).status == "completed" and shipping_runs(linked) == []
    assert run_row(linked, run).outcome["trial_handoff"] == {"target_automation_id": linked.shipping, "status": "skipped",
                                                            "reason": "target_trial_inactive_or_mode_mismatch"}


def test_a_working_automation_is_never_a_destination(linked):
    with pytest.raises(GluonsError):
        handoffs.configure(linked.owner, linked.orders, linked.orders, version(linked, linked.orders))
