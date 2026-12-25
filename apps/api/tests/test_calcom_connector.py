"""Cal.com bookings and cancellations through the real gateway against the offline simulator.

Simulator evidence only: no Cal.com account, key or network call is involved. The simulator answers
Cal.com's documented v2 paths and versions, so these tests prove connector, gateway and readback
behaviour, not that Cal.com accepted anything.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import calcom
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [calcom.BOOK, calcom.CANCEL]


def _slot(days: int = 30) -> str:
    moment = (utcnow() + timedelta(days=days)).replace(hour=4, minute=30, second=0, microsecond=0)
    return moment.isoformat()


def _booking(event_type_id: int, **changes) -> dict:
    return {"event_type_id": event_type_id, "start": _slot(), "attendee_name": "Asha Rao", "attendee_email": "asha@example.test",
            "attendee_time_zone": "Asia/Kolkata", "reference": "consult-77", **changes}


def _setup(world, **event) -> tuple[str, str, int]:
    connection_id = connect(world, "calcom")
    return connection_id, automation(world, ACTIONS, [connection_id]), calcom.seed_event_type(world.tenant_id, **event)


def _bookings(world) -> list[dict]:
    return objects("calcom", world.tenant_id, "bk")


def test_the_catalog_reports_calcom_actions_and_simulator_but_no_live_connection():
    view = catalog.get("calcom").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("calcom") == ["BOOKING_READ", "BOOKING_WRITE", "EVENT_TYPE_READ"]


def test_a_booking_needs_approval_and_is_read_back(world):
    connection_id, automation_id, event_type_id = _setup(world)
    action = request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "consult-booking")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.provider_object_id.startswith("bk_sim") and result.receipt["status"] == "accepted"
    assert receipt_environment(world, result.receipt_id) == "simulator"
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(_bookings(world)) == 1


def test_shadow_reads_the_event_type_and_books_nothing(world):
    connection_id, automation_id, event_type_id = _setup(world, title="Fitting session", length_minutes=45)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview"
    assert preview.preview["would_book"]["event_type"] == "Fitting session"
    assert preview.preview["would_book"]["length_minutes"] == 45
    assert posted("calcom", world.tenant_id, "/") == []


def test_a_booking_awaiting_the_host_is_verified_but_not_confirmed(world):
    connection_id, automation_id, event_type_id = _setup(world, requires_confirmation=True)
    result = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "pending"))
    assert result.verified and result.receipt["status"] == "pending", result.reasons


def test_a_past_slot_is_refused_before_sending(world):
    connection_id, automation_id, event_type_id = _setup(world)
    past = (utcnow() - timedelta(days=1)).replace(second=0, microsecond=0).isoformat()
    result = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK,
                                            _booking(event_type_id, start=past), "past"))
    assert result.status == "failed"
    assert posted("calcom", world.tenant_id, "/v2/bookings") == []


def test_a_lost_response_is_recovered_without_a_second_booking_or_an_email_in_the_url(world):
    connection_id, automation_id, event_type_id = _setup(world)
    action = request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "lost-booking")
    simulator.inject_fault("calcom", world.tenant_id, "POST", r"/v2/bookings", 0)
    assert approve_and_run(world, action).status == "retry"
    seen: list[str] = []
    original = calcom.CalcomSimulator._list

    def spy(self, params, state):
        seen.append(str(params))
        return original(self, params, state)

    calcom.CalcomSimulator._list = spy
    try:
        recovered = gateway.execute(action)
    finally:
        calcom.CalcomSimulator._list = original
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_bookings(world)) == 1
    assert seen and all("asha" not in query.lower() and "%40" not in query for query in seen)


def test_a_moved_booking_fails_readback(world):
    connection_id, automation_id, event_type_id = _setup(world)
    original = calcom.BookingConnector.execute

    def moved(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        simulator.state("calcom", ctx.tenant_id).objects[f"bk:{result.provider_object_id}"]["start"] = _slot(days=31)
        return result

    calcom.BookingConnector.execute = moved
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "moved"))
    finally:
        calcom.BookingConnector.execute = original
    assert not result.verified and result.status == "mismatch"


def test_cancelling_is_read_back_and_never_repeated(world):
    connection_id, automation_id, event_type_id = _setup(world)
    booked = approve_and_run(world, request(world, automation_id, connection_id, calcom.BOOK, _booking(event_type_id), "to-cancel"))
    cancel = {"booking_uid": booked.provider_object_id, "reason": "Customer asked to rebook next month"}
    done = approve_and_run(world, request(world, automation_id, connection_id, calcom.CANCEL, cancel, "cancel-1"))
    assert done.verified, done.reasons
    assert calcom.booking(world.tenant_id, booked.provider_object_id)["status"] == "cancelled"
    # The same request under a new key reuses a spent approval, so the gateway stops it first.
    assert "APPROVAL_ALREADY_USED" in gateway.execute(
        request(world, automation_id, connection_id, calcom.CANCEL, cancel, "cancel-2")).reasons
    again = approve_and_run(world, request(world, automation_id, connection_id, calcom.CANCEL,
                                           {**cancel, "reason": "Second cancellation attempt"}, "cancel-3"))
    assert again.status == "failed" and "booking_already_cancelled" in again.warnings[0]
    assert len(posted("calcom", world.tenant_id, f"/v2/bookings/{booked.provider_object_id}/cancel")) == 1


@pytest.mark.parametrize("credential", [{"api_key": "cal_live_" + "0" * 32}, {"access_token": "oauth-" + "0" * 32}])
def test_a_live_credential_on_a_test_mode_connection_never_leaves(world, credential):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="calcom", environment="sandbox",
                          external_account_id="calcom-fixture", account_display="Cal.com test mode (fixture)",
                          granted_scopes=accounts.simulator_scopes("calcom"), account_confirmed_at=utcnow(),
                          created_by=world.user_id, credential_ref=vault.store(db, world.tenant_id, "calcom", credential)))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, calcom.BOOK, _booking(9001), "wrong-mode"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_the_simulator_enforces_each_paths_api_version():
    tenant = "org_calcom_sim_" + new_id("t")
    credential = simulator.credential("calcom")
    ctx = ConnectorContext(tenant_id=tenant, connection_id=None, provider="calcom", environment="simulator",
                           external_account_id=None, metadata={}, credentials=lambda: credential)
    event_type_id = calcom.seed_event_type(tenant)
    assert calcom.CALCOM.call(ctx, "GET", f"/v2/event-types/{event_type_id}",
                              headers={"cal-api-version": calcom.EVENT_TYPES_VERSION})["data"]["id"] == event_type_id
    with pytest.raises(ProviderError) as wrong:
        calcom.CALCOM.call(ctx, "GET", f"/v2/event-types/{event_type_id}", headers={"cal-api-version": calcom.BOOKINGS_VERSION})
    assert wrong.value.status == 400
    with pytest.raises(ValueError):
        calcom.Booking(**_booking(event_type_id, start="2027-01-01T10:00:30+00:00"))
    with pytest.raises(ValueError):
        calcom.Booking(**_booking(event_type_id, attendee_time_zone="Mars/Olympus"))
