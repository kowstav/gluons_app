"""Loop Returns processing and closing through the real gateway against the offline simulator.

Simulator evidence only: no Loop account, key or network call is involved. The simulator answers
Loop's documented paths, return shape and error codes, so these tests prove connector, gateway and
readback behaviour, not that Loop accepted anything.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway, vault
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import loop_returns
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [loop_returns.PROCESS, loop_returns.CLOSE]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "loop_returns")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="USD", limit_minor=20_000)


def _process(return_id: int, total: int = 6_330, currency: str = "USD") -> dict:
    return {"return_id": return_id, "total_minor": total, "currency": currency}


def _sent(world, return_id: int, action: str) -> list[str]:
    return posted("loop_returns", world.tenant_id, f"/api/2026-10/warehouse/return/{return_id}/{action}")


def _row(world, return_id: int) -> dict:
    return simulator.state("loop_returns", world.tenant_id).objects[f"return:{return_id}"]


def test_the_catalog_reports_loop_actions_and_simulator_but_no_live_connection():
    view = catalog.get("loop_returns").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("loop_returns") == ["returns"]


def test_processing_is_queued_then_read_back_once_loop_closes_the_return(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="63.30")
    action = request(world, automation_id, connection_id, loop_returns.PROCESS, _process(return_id), "process-1")
    pending = approve_and_run(world, action)
    assert pending.status == "retry" and "VERIFICATION_PENDING" in pending.reasons
    assert loop_returns.finish_processing(world.tenant_id) == 1
    done = gateway.execute(action)
    assert done.verified and done.status == "success", done.reasons
    assert receipt_environment(world, done.receipt_id) == "simulator"
    assert len(_sent(world, return_id, "process")) == 1 and _row(world, return_id)["_queued"] == 1


def test_shadow_reads_the_return_and_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="63.30")
    preview = gateway.execute(replace(request(world, automation_id, connection_id, loop_returns.PROCESS, _process(return_id),
                                              "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["return"]["total_minor"] == 6_330
    assert posted("loop_returns", world.tenant_id, "/") == []


def test_a_changed_total_or_a_flagged_return_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="63.30")
    changed = approve_and_run(world, request(world, automation_id, connection_id, loop_returns.PROCESS,
                                             _process(return_id, total=6_000), "changed"))
    assert changed.status == "failed" and "total_changed" in changed.warnings[0]
    flagged_id = loop_returns.seed_return(world.tenant_id, total="20.00", state="review")
    flagged = approve_and_run(world, request(world, automation_id, connection_id, loop_returns.PROCESS,
                                             _process(flagged_id, total=2_000), "flagged"))
    assert flagged.status == "failed" and "return_flagged_for_review" in flagged.warnings[0]
    assert posted("loop_returns", world.tenant_id, "/") == []


def test_a_refusal_inside_a_200_reply_is_a_failure(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="63.30")
    original = loop_returns._act

    def flagged_meanwhile(ctx, flagged_id, action):
        # Someone flags the return in Loop between Gluons' check and its request.
        _row(world, flagged_id)["state"] = "review"
        return original(ctx, flagged_id, action)

    loop_returns._act = flagged_meanwhile
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, loop_returns.PROCESS,
                                                _process(return_id), "raced"))
    finally:
        loop_returns._act = original
    assert result.status == "failed" and "UNPROCESSABLE_FLAGGED_RETURN" in result.warnings[0]


def test_a_lost_process_response_waits_for_the_return_to_close_instead_of_resending(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="63.30")
    action = request(world, automation_id, connection_id, loop_returns.PROCESS, _process(return_id), "lost-process")
    simulator.inject_fault("loop_returns", world.tenant_id, "POST", r".+/process", 0)
    assert approve_and_run(world, action).status == "retry"
    still_open = gateway.execute(action)
    assert still_open.status == "retry" and not still_open.verified
    loop_returns.finish_processing(world.tenant_id)
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_sent(world, return_id, "process")) == 1


def test_closing_is_read_back_and_never_fulfils_anything(world):
    connection_id, automation_id = _setup(world)
    return_id = loop_returns.seed_return(world.tenant_id, total="12.00")
    action = request(world, automation_id, connection_id, loop_returns.CLOSE,
                     {"return_id": return_id, "reason": "Item never shipped back"}, "close-1")
    closed = approve_and_run(world, action)
    assert closed.verified and closed.status == "success", closed.reasons
    assert _row(world, return_id)["gift_card"] is None
    again = approve_and_run(world, request(world, automation_id, connection_id, loop_returns.CLOSE,
                                           {"return_id": return_id, "reason": "Second try"}, "close-2"))
    assert again.status == "failed" and "return_not_open" in again.warnings[0]
    assert len(_sent(world, return_id, "close")) == 1


def test_a_simulator_key_on_a_production_connection_never_leaves(world):
    calls: list[str] = []
    with tenant_tx(world.tenant_id, world.user_id) as db:
        connection_id = new_id("con")
        db.add(Connection(id=connection_id, tenant_id=world.tenant_id, provider="loop_returns", environment="production",
                          external_account_id="loop-fixture", account_display="Loop (fixture)", granted_scopes=["returns"],
                          account_confirmed_at=utcnow(), created_by=world.user_id,
                          credential_ref=vault.store(db, world.tenant_id, "loop_returns", simulator.credential("loop_returns"))))
    automation_id = automation(world, ACTIONS, [connection_id], limit_minor=20_000)
    action = replace(request(world, automation_id, connection_id, loop_returns.PROCESS, _process(910_000_001), "wrong-env"),
                     transport=httpx.MockTransport(lambda req: calls.append(req.url.path) or httpx.Response(500)))
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and "CONNECTION_REAUTH_REQUIRED" in result.reasons
    assert calls == []


def test_a_production_key_reaches_the_pinned_version_in_the_loop_header():
    """Provider double, not Loop: checks the request Gluons would send in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"id": 5, "state": "open", "currency": "USD", "total": "10.00", "outcome": "refund"})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="loop_returns", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "loop-key-" + "0" * 20})
    preview = loop_returns.ProcessReturnConnector().prepare(ctx, loop_returns.ProcessReturn(return_id=5, total_minor=1_000,
                                                                                            currency="USD"))
    assert preview["return"]["problems"] == []
    assert seen[0].url.host == "api.loopreturns.com" and seen[0].url.path == "/api/2026-10/warehouse/return/details"
    assert seen[0].headers["x-authorization"].startswith("loop-key-") and "authorization" not in seen[0].headers


def test_the_simulator_refuses_an_unpinned_version():
    credential = simulator.credential("loop_returns")
    ctx = ConnectorContext(tenant_id="org_loop_sim_" + new_id("t"), connection_id=None, provider="loop_returns",
                           environment="simulator", external_account_id=None, metadata={}, credentials=lambda: credential)
    unpinned = replace(loop_returns.LOOP, production="https://api.loopreturns.com/api")
    with pytest.raises(ProviderError) as refused:
        unpinned.call(ctx, "GET", "/warehouse/return/details", params={"return_id": 1})
    assert refused.value.status == 404
