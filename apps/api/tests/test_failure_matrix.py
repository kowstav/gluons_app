"""The failures a live business will meet, each with one effect or none. The table in docs names the test for every row."""
from __future__ import annotations

import random
import re
from pathlib import Path

import pytest
from sqlalchemy import select, text

from gluons import approvals, identity
from gluons.actions import ProviderError
from gluons.authz import Principal, Role
from gluons.connectors.erpnext import ErpOrderConnector
from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Approval, Membership
from gluons.db.session import tenant_tx
from gluons.runtime import engine, lifecycle
from helpers import add_member, drain, make_user, order_event
from test_core_runtime import expire_leases
from test_order_vertical import approve, pending_approval, receipts, run_row
from test_outages import hurry

TESTS = Path(__file__).parent
MATRIX = TESTS.parents[2] / "docs/execution/FAILURE_MATRIX.md"


@pytest.fixture
def task(world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    return world.supervised_automation()["id"]


def waiting(world, task, event="matrix", message="2 cases FISH-1"):
    run = order_event(world, task, event, message)["run_id"]
    drain()
    return run


def person(world, role):
    user_id, _ = make_user()
    add_member(world.tenant_id, user_id, role)
    return user_id, Principal(kind="user", tenant_id=world.tenant_id, user_id=user_id, role=Role(role), session_id="browser")


def say_yes(world, who, run):
    with tenant_tx(world.tenant_id, who.user_id) as session:
        approvals.decide(session, who, pending_approval(world, run).id, "approve")


def test_every_row_of_the_table_names_a_test_that_exists():
    rows = [line for line in MATRIX.read_text(encoding="utf-8").splitlines() if line.startswith("| ") and "`" in line]
    named = [match for line in rows for match in re.findall(r"`(test_\w+\.py)::(test_\w+)`", line)]
    assert len(rows) >= 25 and all("::" in line for line in rows)
    for file, name in named:
        assert re.search(rf"^def {name}\(", (TESTS / file).read_text(encoding="utf-8"), re.M), f"{file}::{name}"


def test_ten_deliveries_in_any_order_make_one_order_each(world, erp, task):
    events = [("first", "2 cases FISH-1"), ("second", "3 cases FISH-1")] * 10
    random.Random(7).shuffle(events)
    runs = {name: order_event(world, task, name, message)["run_id"] for name, message in events}
    drain()
    for run in runs.values():
        approve(world, pending_approval(world, run).id)
    for name, message in events:
        order_event(world, task, name, message)
    drain()
    assert len(erp.orders()) == 2 and len(receipts(world)) == 2


def test_a_worker_that_dies_during_a_pause_does_not_undo_the_pause(world, erp, task):
    run = waiting(world, task)
    approve(world, pending_approval(world, run).id)
    with tenant_tx(world.tenant_id) as session:  # A worker took the run and died before its first step.
        session.execute(text("update runs set leased_by = 'dead-worker', lease_until = now() + interval '1 minute' where id = :i"), {"i": run})
    version = lifecycle.get(world.owner, task)["version"]
    lifecycle.pause(world.owner, task, version)
    expire_leases(world, run)
    hurry(world)
    hurry(world)
    assert erp.orders() == [] and run_row(world, run).status == "paused"
    lifecycle.resume(world.owner, task, lifecycle.get(world.owner, task)["version"])
    hurry(world)
    assert len(erp.orders()) == 1 and run_row(world, run).status == "completed"


@pytest.mark.parametrize("change", ["demoted", "removed", "limited"])
def test_a_yes_from_someone_who_has_lost_the_right_is_not_used(world, erp, task, change):
    run = waiting(world, task)
    member, approver = person(world, "owner")
    say_yes(world, approver, run)
    if change == "demoted":
        identity.change_member_role(world.owner, _member(world, member), "viewer")
    elif change == "removed":
        identity.remove_member(world.owner, _member(world, member))
    else:
        identity.set_approval_limit(world.owner, _member(world, member), "R0")
    drain()
    assert erp.orders() == [] and run_row(world, run).status == "waiting_approval", "it is asked again"
    with pytest.raises(GluonsError):
        say_yes(world, Principal(kind="user", tenant_id=world.tenant_id, user_id=member, role=Role.VIEWER), run)
    approve(world, pending_approval(world, run).id)
    drain()
    assert len(erp.orders()) == 1


def test_a_yes_still_counts_when_nothing_changed(world, erp, task):
    run = waiting(world, task)
    _, approver = person(world, "owner")
    say_yes(world, approver, run)
    drain()
    assert len(erp.orders()) == 1


def _member(world, user_id):
    with tenant_tx(world.tenant_id) as session:
        return session.scalar(select(Membership.id).where(Membership.tenant_id == world.tenant_id, Membership.user_id == user_id))


def test_a_slow_readback_waits_and_never_writes_again(world, erp, task, monkeypatch):
    run = waiting(world, task)
    approve(world, pending_approval(world, run).id)
    with monkeypatch.context() as patch:
        patch.setattr(ErpOrderConnector, "verify", lambda *a: (_ for _ in ()).throw(ProviderError("ambiguous", "still saving", unreachable=True)))
        for _ in range(engine.MAX_STEP_ATTEMPTS + 3):
            hurry(world)
        assert run_row(world, run).status == "retrying" and len(erp.orders()) == 1
        with tenant_tx(world.tenant_id) as session:
            assert session.scalar(select(ActionReceipt.verified)) is False, "nothing is called confirmed yet"
    hurry(world)
    assert run_row(world, run).status == "completed" and len(erp.orders()) == 1


def test_a_rate_limit_delays_the_write_and_nothing_more(world, erp, task):
    run = waiting(world, task)
    erp.fault(fail_next=429)
    approve(world, pending_approval(world, run).id)
    drain()
    assert run_row(world, run).status == "retrying" and erp.orders() == []
    hurry(world)
    assert run_row(world, run).status == "completed" and len(erp.orders()) == 1


def test_two_people_answering_at_once_leave_one_answer_and_one_order(world, erp, task):
    from concurrent.futures import ThreadPoolExecutor

    run = waiting(world, task)
    _, approver = person(world, "owner")
    approval = pending_approval(world, run).id

    def answer(who):
        try:
            with tenant_tx(world.tenant_id, who.user_id) as session:
                approvals.decide(session, who, approval, "approve")
            return "saved"
        except GluonsError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(answer, (world.owner, approver)))
    drain()
    assert results.count("saved") == 1 and len(erp.orders()) == 1
    with tenant_tx(world.tenant_id) as session:
        assert session.scalar(select(Approval.status).where(Approval.id == approval)) == "approved"
