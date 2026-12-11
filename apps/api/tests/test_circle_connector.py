"""Circle space membership through the real gateway against the offline simulator.

Simulator evidence only: no Circle community, token or network call is involved. The simulator
answers Circle's documented paths and shapes, so these tests prove connector, gateway and readback
behaviour, not that Circle accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx

from gluons import gateway, vault
from gluons.actions import ConnectorContext
from gluons.connectors import circle
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [circle.ADD, circle.REMOVE]
SPACE = 4_401
MEMBER = {"email": "Ana@Example.test", "space_id": SPACE, "reference": "sale-7001"}


def _setup(world, *, in_community: bool = True) -> tuple[str, str]:
    circle.seed_space(world.tenant_id, SPACE)
    circle.seed_person(world.tenant_id, "ana@example.test", "Ana", in_community=in_community)
    connection_id = connect(world, "circle")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _deleted(world) -> list[str]:
    return [path for method, path in simulator.state("circle", world.tenant_id).requests if method == "DELETE"]


def test_the_catalog_reports_circle_actions_and_simulator_but_no_live_connection():
    view = catalog.get("circle").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("circle") == []


def test_adding_a_member_is_read_back_and_never_repeated(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, circle.ADD, MEMBER, "add-1")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert "ana" not in result.provider_object_id
    again = gateway.execute(action)
    assert again.duplicate
    member = approve_and_run(world, request(world, automation_id, connection_id, circle.ADD,
                                            {**MEMBER, "reference": "sale-7002"}, "add-2"))
    assert member.status == "failed" and "already_a_member" in member.warnings[0]
    assert len(posted("circle", world.tenant_id, "/api/admin/v2/space_members")) == 1


def test_adding_someone_outside_the_community_invites_them(world):
    connection_id, automation_id = _setup(world, in_community=False)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, circle.ADD, MEMBER, "shadow"), mode="shadow"))
    assert preview.status == "preview" and "emails them an invitation" in preview.preview["notice"]
    assert posted("circle", world.tenant_id, "/") == []
    result = approve_and_run(world, request(world, automation_id, connection_id, circle.ADD, MEMBER, "invite"))
    assert result.verified, result.reasons
    assert simulator.state("circle", world.tenant_id).objects["person:ana@example.test"]["invitation_emails"] == 1


def test_a_lost_add_response_is_read_back_not_resent(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, circle.ADD, MEMBER, "lost-add")
    simulator.inject_fault("circle", world.tenant_id, "POST", r"/api/admin/v2/space_members", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(posted("circle", world.tenant_id, "/api/admin/v2/space_members")) == 1


def test_removing_keeps_community_membership_and_is_checked_first(world):
    connection_id, automation_id = _setup(world)
    not_yet = approve_and_run(world, request(world, automation_id, connection_id, circle.REMOVE,
                                             {**MEMBER, "reference": "too-early"}, "remove-early"))
    assert not_yet.status == "failed" and "not_a_member" in not_yet.warnings[0]
    approve_and_run(world, request(world, automation_id, connection_id, circle.ADD, MEMBER, "add-then-remove"))
    removed = approve_and_run(world, request(world, automation_id, connection_id, circle.REMOVE, MEMBER, "remove"))
    assert removed.verified and removed.status == "success", removed.reasons
    assert objects("circle", world.tenant_id, "space_member")[0]["status"] == "inactive"
    assert simulator.state("circle", world.tenant_id).objects["person:ana@example.test"]["community_member"] is True
    assert len(_deleted(world)) == 1


def test_a_lost_removal_is_read_back_not_resent(world):
    connection_id, automation_id = _setup(world)
    approve_and_run(world, request(world, automation_id, connection_id, circle.ADD, MEMBER, "add-before-lost-remove"))
    action = request(world, automation_id, connection_id, circle.REMOVE, MEMBER, "lost-remove")
    simulator.inject_fault("circle", world.tenant_id, "DELETE", r"/api/admin/v2/space_members", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_deleted(world)) == 1


def test_a_reactivated_membership_after_removal_fails_readback(world):
    connection_id, automation_id = _setup(world)
    approve_and_run(world, request(world, automation_id, connection_id, circle.ADD, MEMBER, "add-before-race"))
    original = circle.RemoveConnector.execute

    def readded(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        objects("circle", ctx.tenant_id, "space_member")[0]["status"] = "active"
        return result

    circle.RemoveConnector.execute = readded
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, circle.REMOVE, MEMBER, "race"))
    finally:
        circle.RemoveConnector.execute = original
    assert result.status == "mismatch" and "status" in result.warnings


def test_a_simulator_token_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="circle", environment="production",
                          external_account_id="circle-fixture", account_display="Circle (fixture)", granted_scopes=[],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "circle", simulator.credential("circle"))))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, circle.ADD, MEMBER, "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_an_admin_token_reaches_the_admin_api_as_a_bearer_token():
    """Provider double, not Circle: checks the request Gluons would send in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(404, json={"success": False, "message": "not found", "error_details": None})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="circle", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "circle-token-" + "0" * 20})
    preview = circle.AddConnector().prepare(ctx, circle.SpaceMember(**MEMBER))
    assert preview["already_a_member"] is False
    assert seen[0].url.host == "app.circle.so" and seen[0].url.path == "/api/admin/v2/space_member"
    assert seen[0].headers["authorization"] == "Bearer circle-token-" + "0" * 20
