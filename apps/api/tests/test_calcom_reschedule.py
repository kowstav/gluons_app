"""Cal.com reschedules through the real gateway against the offline simulator.

Simulator evidence only: no Cal.com account, key or network call is involved. The simulator answers
Cal.com's documented reschedule path and version, so these tests prove connector, gateway and
readback behaviour, not that Cal.com moved anything.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from gluons import gateway
from gluons.connectors import calcom
from gluons.core import utcnow
from gluons.providers import simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [calcom.BOOK, calcom.RESCHEDULE, calcom.CANCEL]


def _slot(days: int) -> str:
    return (utcnow() + timedelta(days=days)).replace(hour=4, minute=30, second=0, microsecond=0).isoformat()


def _setup(world, **event) -> tuple[str, str, str, str]:
    connection_id = connect(world, "calcom")
    automation_id = automation(world, ACTIONS, [connection_id])
    event_type_id = calcom.seed_event_type(world.tenant_id, **event)
    start = _slot(10)
    booked = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK, {
        "event_type_id": event_type_id, "start": start, "attendee_name": "Asha Rao", "attendee_email": "asha@example.test",
        "attendee_time_zone": "Asia/Kolkata", "reference": "consult-77"}, "book"))
    assert booked.verified, booked.reasons
    return connection_id, automation_id, booked.provider_object_id, start


def _move(uid: str, current: str, new: str, **changes) -> dict:
    return {"booking_uid": uid, "current_start": current, "new_start": new, "reason": "Host is travelling", **changes}


def _reschedules(world) -> list:
    return posted("calcom", world.tenant_id, "/v2/bookings/")


def test_a_reschedule_needs_approval_makes_a_new_booking_and_cancels_the_old(world):
    connection_id, automation_id, uid, start = _setup(world)
    new_start = _slot(12)
    moved = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                           _move(uid, start, new_start), "move"))
    assert moved.verified and moved.status == "success", moved.reasons
    assert receipt_environment(world, moved.receipt_id) == "simulator"
    assert moved.provider_object_id != uid and moved.receipt["from_uid"] == uid
    assert "asha@example.test" not in str(moved.receipt)
    old, new = calcom.booking(world.tenant_id, uid), calcom.booking(world.tenant_id, moved.provider_object_id)
    assert old["status"] == "cancelled" and old["rescheduledToUid"] == new["uid"]
    assert new["status"] == "accepted" and new["rescheduledFromUid"] == uid
    assert new["reschedulingReason"] == "Host is travelling"


def test_a_pending_booking_stays_pending_when_moved(world):
    connection_id, automation_id, uid, start = _setup(world, requires_confirmation=True)
    moved = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                           _move(uid, start, _slot(12)), "move"))
    assert moved.verified and moved.receipt["status"] == "pending"


def test_a_booking_moved_since_approval_is_refused_before_sending(world):
    connection_id, automation_id, uid, start = _setup(world)
    first = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                           _move(uid, start, _slot(12)), "first"))
    assert first.verified
    stale = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                           _move(uid, start, _slot(14)), "stale"))
    assert stale.status == "failed" and "booking_not_active" in stale.warnings[0]
    changed = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                             _move(first.provider_object_id, start, _slot(14)), "changed"))
    assert changed.status == "failed" and "booking_moved_since_approval" in changed.warnings[0]
    assert len([path for path in _reschedules(world) if path.endswith("/reschedule")]) == 1


def test_a_taken_slot_fails_without_moving_anything(world):
    connection_id, automation_id, uid, start = _setup(world)
    taken = _slot(15)
    other = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK, {
        "event_type_id": calcom.booking(world.tenant_id, uid)["eventTypeId"], "start": taken, "attendee_name": "Ravi",
        "attendee_email": "ravi@example.test", "attendee_time_zone": "Asia/Kolkata", "reference": "consult-78"}, "other"))
    assert other.verified
    clash = approve_and_run(world, request(world, automation_id, connection_id, calcom.RESCHEDULE, _move(uid, start, taken), "clash"))
    assert clash.status == "failed" and calcom.booking(world.tenant_id, uid)["status"] == "accepted"


def test_shadow_previews_the_move_and_changes_nothing(world):
    connection_id, automation_id, uid, start = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, calcom.RESCHEDULE,
                                              _move(uid, start, _slot(12)), "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["booking"]["problems"] == []
    assert calcom.booking(world.tenant_id, uid)["status"] == "accepted"


def test_a_lost_reschedule_response_follows_the_old_booking_and_never_moves_twice(world):
    connection_id, automation_id, uid, start = _setup(world)
    action = request(world, automation_id, connection_id, calcom.RESCHEDULE, _move(uid, start, _slot(12)), "lost")
    simulator.inject_fault("calcom", world.tenant_id, "POST", r"/v2/bookings/.+/reschedule", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert recovered.provider_object_id == calcom.booking(world.tenant_id, uid)["rescheduledToUid"]
    assert len([path for path in _reschedules(world) if path.endswith("/reschedule")]) == 1
