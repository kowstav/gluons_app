"""Klaviyo draft campaigns through the real gateway against the offline simulator.

Simulator evidence only: no Klaviyo account, key or network call is involved. The simulator answers
Klaviyo's documented campaign paths for revision 2026-10-15, so these tests prove connector, gateway
and readback behaviour, not that Klaviyo accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx

from gluons import gateway, vault
from gluons.connectors import klaviyo
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, objects, posted, receipt_environment, request

ACTIONS = [klaviyo.DRAFT]


def _setup(world) -> tuple[str, str, str, str]:
    connection_id = connect(world, "klaviyo")
    return (connection_id, automation(world, ACTIONS, [connection_id]), klaviyo.seed_list(world.tenant_id),
            klaviyo.seed_list(world.tenant_id))


def _draft(included: list[str], excluded: list[str] | None = None) -> dict:
    return {"name": "Spring drop early access", "included": included, "excluded": excluded or [], "reference": "spring-drop"}


def test_the_catalog_reports_klaviyo_actions_and_simulator_but_no_live_connection():
    view = catalog.get("klaviyo").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("klaviyo") == ["campaigns:read", "campaigns:write", "lists:write", "profiles:read",
                                                    "profiles:write", "subscriptions:write"]


def test_a_draft_campaign_is_read_back_and_has_nothing_to_send(world):
    connection_id, automation_id, vip, unsubscribed = _setup(world)
    action = request(world, automation_id, connection_id, klaviyo.DRAFT, _draft([vip], [unsubscribed]), "spring-draft")
    result = approve_and_run(world, action)
    assert result.verified and result.status == "success", result.reasons
    assert result.receipt["sends"] is False and result.receipt["name"].startswith("Spring drop early access (gluons-")
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert objects("klaviyo", world.tenant_id, "msg") == []
    again = gateway.execute(action)
    assert again.duplicate and again.provider_object_id == result.provider_object_id
    assert len(objects("klaviyo", world.tenant_id, "cmp")) == 1


def test_shadow_writes_nothing(world):
    connection_id, automation_id, vip, _ = _setup(world)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, klaviyo.DRAFT, _draft([vip]), "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["sends"] is False
    assert posted("klaviyo", world.tenant_id, "/") == []


def test_an_unknown_audience_is_rejected_by_the_provider(world):
    connection_id, automation_id, _, _ = _setup(world)
    result = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.DRAFT, _draft(["NoSuchList1"]), "bad"))
    assert result.status == "failed"
    assert objects("klaviyo", world.tenant_id, "cmp") == []


def test_a_lost_response_is_recovered_by_the_name_marker(world):
    connection_id, automation_id, vip, _ = _setup(world)
    action = request(world, automation_id, connection_id, klaviyo.DRAFT, _draft([vip]), "lost-draft")
    simulator.inject_fault("klaviyo", world.tenant_id, "POST", r"/api/campaigns", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(objects("klaviyo", world.tenant_id, "cmp")) == 1


def test_a_scheduled_message_fails_readback(world):
    connection_id, automation_id, vip, _ = _setup(world)
    original = klaviyo.DraftCampaignConnector.execute

    def scheduled(self, ctx, payload, key):
        result = original(self, ctx, payload, key)
        klaviyo.add_scheduled_message(ctx.tenant_id, result.provider_object_id)
        return result

    klaviyo.DraftCampaignConnector.execute = scheduled
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.DRAFT, _draft([vip]), "scheduled"))
    finally:
        klaviyo.DraftCampaignConnector.execute = original
    assert not result.verified and result.status == "mismatch"


def test_a_simulator_credential_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="klaviyo", environment="production",
                          external_account_id="klaviyo-fixture", account_display="Klaviyo (fixture)",
                          granted_scopes=accounts.simulator_scopes("klaviyo"), account_confirmed_at=utcnow(),
                          created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "klaviyo", simulator.credential("klaviyo"))))
    automation_id = automation(world, ACTIONS, [connection_id])
    action = replace(request(world, automation_id, connection_id, klaviyo.DRAFT, _draft(["ListAbc123"]), "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []
