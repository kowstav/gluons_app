"""Shiprocket sends no webhook Gluons could verify, so it looks a bounded number of times. Simulator only."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from gluons import gateway
from gluons.commerce import shipping
from gluons.connectors import shiprocket
from gluons.core import utcnow
from gluons.db.models import ActionReceipt, Job, Notification
from gluons.db.session import tenant_tx
from gluons.providers import simulator
from provider_failures import BY_ACTION, ready
from provider_flow import approve_and_run


@pytest.fixture
def parcel(world):
    from dataclasses import replace

    kit, payload = ready(world, replace(BY_ACTION[shiprocket.AWB], also=(shiprocket.ORDER, shiprocket.TRACK)))
    result = approve_and_run(world, kit.request(payload))
    assert result.verified
    return world, result.receipt_id, result.provider_object_id


def _states(world) -> list[str]:
    with tenant_tx(world.tenant_id) as db:
        return [row.readback["state"] for row in db.scalars(select(ActionReceipt).where(
            ActionReceipt.action == shiprocket.TRACK, ActionReceipt.verified.is_(True)).order_by(ActionReceipt.created_at))]


def _jobs(world) -> list[Job]:
    with tenant_tx(world.tenant_id) as db:
        return [job for job in db.scalars(select(Job).where(Job.kind == shipping.POLL_JOB, Job.tenant_id == world.tenant_id))]


def _notes(world) -> int:
    with tenant_tx(world.tenant_id) as db:
        return len(db.scalars(select(Notification).where(Notification.kind == "parcel_needs_you")).all())


def test_a_parcel_moves_then_arrives_and_each_state_is_kept_once(parcel):
    world, receipt, awb = parcel
    assert shipping.poll(world.tenant_id, receipt, 1) == "unknown" and _states(world) == []
    [job] = _jobs(world)
    assert job.payload["number"] == 2 and job.run_at > utcnow() + timedelta(hours=5)
    shiprocket.simulate_status(world.tenant_id, awb, "Teleported")  # A word Gluons does not know proves nothing.
    assert shipping.poll(world.tenant_id, receipt, 2) == "unknown" and _states(world) == []
    shiprocket.simulate_status(world.tenant_id, awb, "In Transit")
    assert shipping.poll(world.tenant_id, receipt, 3) == shipping.poll(world.tenant_id, receipt, 4) == "moving"
    shiprocket.simulate_status(world.tenant_id, awb, "Delivered")
    waiting = len(_jobs(world))
    assert shipping.poll(world.tenant_id, receipt, 5) == "delivered"
    assert _states(world) == ["moving", "delivered"] and len(_jobs(world)) == waiting and _notes(world) == 0


@pytest.mark.parametrize("word", ["RTO Initiated", "Lost"])
def test_a_returned_or_lost_parcel_ends_the_looking_and_tells_the_owner(parcel, word):
    world, receipt, awb = parcel
    shiprocket.simulate_status(world.tenant_id, awb, word)
    assert shipping.poll(world.tenant_id, receipt, 1) == "problem" and _states(world) == ["problem"]
    assert _jobs(world) == [] and _notes(world) == 1


def test_the_looking_ends_after_thirty_days_or_when_access_is_gone(parcel):
    world, receipt, _ = parcel
    assert shipping.POLL_EVERY * shipping.MAX_POLLS == timedelta(days=30)
    assert shipping.poll(world.tenant_id, receipt, shipping.MAX_POLLS) == "stopped" and _jobs(world) == [] and _notes(world) == 1
    simulator.revoke_key("shiprocket", world.tenant_id)
    assert shipping.poll(world.tenant_id, receipt, 1) == "stopped" and _jobs(world) == []


def test_assigning_a_courier_through_the_route_starts_the_looking(world):
    kit, payload = ready(world, BY_ACTION[shiprocket.AWB])

    def assign() -> gateway.ActionResult:
        return shipping.execute(world.owner, action=shiprocket.AWB, automation_id=kit.automation_id, connection_id=kit.connection_id,
                                payload=payload, idempotency_key="courier")

    from gluons import approvals
    with tenant_tx(world.tenant_id, world.user_id) as db:
        pending = assign().approval_id
        approvals.decide(db, world.owner, pending, "approve")
    assert assign().verified and assign().duplicate
    assert [job.payload["number"] for job in _jobs(world)] == [1]


def test_a_state_shiprocket_does_not_show_cannot_be_recorded(parcel):
    world, receipt, awb = parcel
    shiprocket.simulate_status(world.tenant_id, awb, "In Transit")
    with tenant_tx(world.tenant_id) as db:
        row = db.get(ActionReceipt, receipt)
        automation, connection = row.automation_id, row.connection_id
    result = shipping._run(world.tenant_id, "test", shiprocket.TRACK, automation, connection, "supervised",
                           {"awb_receipt_id": receipt, "state": "delivered"}, "claim")
    assert not result.verified and _states(world) == []
