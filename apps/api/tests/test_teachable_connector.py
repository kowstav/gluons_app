"""Teachable enrolment and unenrolment through the real gateway against the offline simulator.

Simulator evidence only: no Teachable school, key or network call is involved. The simulator answers
Teachable's documented paths and shapes, so these tests prove connector, gateway and readback
behaviour, not that Teachable accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx

from gluons import gateway, vault
from gluons.actions import ConnectorContext
from gluons.connectors import teachable
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [teachable.GRANT, teachable.REVOKE]
COURSE = 2_024_001
GRANT_INPUT = {"email": "New.Student@Example.test", "name": "Ravi Shah", "course_id": COURSE, "reference": "sale-6001"}


def _setup(world) -> tuple[str, str]:
    teachable.seed_course(world.tenant_id, COURSE, "Natural dyeing")
    connection_id = connect(world, "teachable")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _revoke(email: str = "new.student@example.test") -> dict:
    return {"email": email, "course_id": COURSE, "reason": "Refunded within 14 days"}


def test_the_catalog_reports_teachable_actions_and_simulator_but_no_live_connection():
    view = catalog.get("teachable").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert view["auth"] == "api_key" and accounts.simulator_scopes("teachable") == []


def test_enrolling_creates_the_student_once_and_reads_the_enrolment_back(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "grant-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.receipt["student_created"] is True and receipt_environment(world, result.receipt_id) == "simulator"
    users = objects("teachable", world.tenant_id, "user")
    assert [user["email"] for user in users] == ["new.student@example.test"] and users[0]["src"].startswith("gluons-")
    again = gateway.execute(action)
    assert again.duplicate and len(posted("teachable", world.tenant_id, "/v1/enroll")) == 1


def test_an_existing_student_is_enrolled_without_creating_another(world):
    connection_id, automation_id = _setup(world)
    student = teachable.seed_student(world.tenant_id, "new.student@example.test")
    result = approve_and_run(world, request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "existing"))
    assert result.verified and result.receipt["student_created"] is False and result.receipt["user_id"] == student
    assert posted("teachable", world.tenant_id, "/v1/users") == []


def test_shadow_reads_and_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["student_exists"] is False
    assert posted("teachable", world.tenant_id, "/") == []


def test_an_already_enrolled_student_is_refused_so_success_always_means_gluons_did_it(world):
    connection_id, automation_id = _setup(world)
    approve_and_run(world, request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "first"))
    second = approve_and_run(world, request(world, automation_id, connection_id, teachable.GRANT,
                                            {**GRANT_INPUT, "reference": "sale-6002"}, "second"))
    assert second.status == "failed" and "already_enrolled" in second.warnings[0]
    assert len(posted("teachable", world.tenant_id, "/v1/enroll")) == 1


def test_a_lost_enrolment_response_is_read_back_not_resent(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "lost-grant")
    simulator.inject_fault("teachable", world.tenant_id, "POST", r"/v1/enroll", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("teachable", world.tenant_id, "/v1/enroll")) == 1


def test_a_lost_new_student_response_enrols_the_student_it_created(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "lost-user")
    simulator.inject_fault("teachable", world.tenant_id, "POST", r"/v1/users", 0)
    assert approve_and_run(world, action).status == "retry"
    finished = gateway.execute(action)
    assert finished.verified, finished.reasons
    assert len(objects("teachable", world.tenant_id, "user")) == 1
    assert len(posted("teachable", world.tenant_id, "/v1/users")) == 1


def test_unenrolling_is_checked_first_and_read_back(world):
    connection_id, automation_id = _setup(world)
    stranger = approve_and_run(world, request(world, automation_id, connection_id, teachable.REVOKE,
                                              _revoke("nobody@example.test"), "stranger"))
    assert stranger.status == "failed" and "no_such_student" in stranger.warnings[0]
    approve_and_run(world, request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "grant-then-revoke"))
    revoked = approve_and_run(world, request(world, automation_id, connection_id, teachable.REVOKE, _revoke(), "revoke"))
    assert revoked.verified and revoked.status == "success", revoked.reasons
    twice = approve_and_run(world, request(world, automation_id, connection_id, teachable.REVOKE,
                                           {**_revoke(), "reason": "Second try"}, "revoke-2"))
    assert twice.status == "failed" and "not_enrolled" in twice.warnings[0]
    assert len(posted("teachable", world.tenant_id, "/v1/unenroll")) == 1


def test_a_simulator_key_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="teachable", environment="production",
                          external_account_id="teachable-fixture", account_display="Teachable (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "teachable", simulator.credential("teachable"))))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, teachable.GRANT, GRANT_INPUT, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_a_school_key_reaches_teachable_in_its_api_key_header():
    """Provider double, not Teachable: checks the request Gluons would send in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"users": [], "meta": {"total": 0}})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="teachable", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "school-key-" + "0" * 20})
    preview = teachable.GrantConnector().prepare(ctx, teachable.GrantEnrollment(**GRANT_INPUT))
    assert preview["student_exists"] is False
    assert seen[0].url.host == "developers.teachable.com" and seen[0].url.path == "/v1/users"
    assert seen[0].headers["apikey"].startswith("school-key-") and "authorization" not in seen[0].headers
