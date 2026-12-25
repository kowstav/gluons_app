"""Work that stopped can always go on: a new key, an answer that got lost, a job that gave up.

The ERP is the labelled simulator, reached over real HTTP, so "nothing was written" is counted there.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from gluons import gateway, queue, recovery, vault
from gluons.authz import Role
from gluons.connections import erpnext, service
from gluons.core import GluonsError, fingerprint, utcnow
from gluons.db.models import (
    ActionReceipt,
    AuditEvent,
    Automation,
    Connection,
    Incident,
    Job,
    Organization,
    Run,
    StepRun,
)
from gluons.db.session import system_tx, tenant_tx
from gluons.mcp import operations
from gluons.runtime import engine, worker
from helpers import World, drain, order_event
from test_order_vertical import approve, pending_approval, receipts, run_row

ACCOUNT = "orders@harbor-erp.example"
GOOD = {"api_key": "sandbox-key", "api_secret": "sandbox-secret"}


@pytest.fixture
def shop(world, erp, sandbox_erp, monkeypatch):
    world.connect_erp(sandbox_erp)
    monkeypatch.setattr(erpnext, "target", lambda: (sandbox_erp, "simulator"))
    monkeypatch.setattr(erpnext, "identity", lambda site, credentials: ACCOUNT)
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Connection).values(
            external_account_id=fingerprint({"site": sandbox_erp, "user": ACCOUNT, "environment": "simulator"}), account_display=ACCOUNT))
    world.owner = replace(world.owner, session_id="browser-session")
    world.task = world.supervised_automation()["id"]
    return world


def set_key(world, credentials):
    with tenant_tx(world.tenant_id) as session:
        connection = session.execute(select(Connection)).scalar_one()
        vault.replace(session, world.tenant_id, connection.credential_ref, credentials)


def new_key(world, credentials=GOOD):
    begun = service.begin_session(world.owner, "erpnext", capabilities=[])
    return service.authorize_erpnext(world.owner, begun["session_id"], **credentials)


def stuck(world, erp, event="lost", altered=None):
    """An approved order whose write landed, or was altered, while Gluons never got a clear answer."""
    run = order_event(world, world.task, event, "2 cases FISH-1")["run_id"]
    drain()
    erp.fault(**({"alter_next": altered} if altered else {"drop_response_next": True}))
    approve(world, pending_approval(world, run).id)
    drain()
    return run


def exhaust(world, run_id, monkeypatch, error="timed out"):
    """Every later attempt fails to reach the ERP, until the engine stops trying."""
    from gluons.actions import ProviderError
    from gluons.connectors.erpnext import ErpOrderConnector

    def down(*args, **kwargs):
        raise ProviderError("ambiguous", error)

    with monkeypatch.context() as patch:
        patch.setattr(ErpOrderConnector, "lookup", down)
        for _ in range(engine.MAX_STEP_ATTEMPTS + 1):
            engine.advance(world.tenant_id, run_id, "test")


def incidents(world, *, status="open"):
    with tenant_tx(world.tenant_id) as session:
        return list(session.execute(select(Incident).where(Incident.status == status)).scalars())


# ---- Accounts and budgets ----


def test_a_revoked_key_pauses_the_order_and_a_new_key_finishes_it(shop, erp):
    waiting = order_event(shop, shop.task, "approved-before", "2 cases FISH-1")["run_id"]
    drain()
    set_key(shop, {"api_key": "revoked", "api_secret": "revoked"})
    approve(shop, pending_approval(shop, waiting).id)
    drain()
    # This one arrives after the account was already marked as lapsed.
    later = order_event(shop, shop.task, "arrived-during", "3 cases FISH-1")["run_id"]
    drain()
    assert [run_row(shop, run).status for run in (waiting, later)] == ["waiting_external", "waiting_approval"], "the owner sees new orders meanwhile"
    policy = _automation(shop).current_policy_id

    replaced = new_key(shop)
    assert replaced["account"]["confirmed"] is False and replaced["connection_id"] == shop.connections["erp"]
    drain()
    assert erp.orders() == [], "a new key does nothing until the owner confirms the account"
    confirmed = service.confirm_account(shop.owner, shop.connections["erp"])
    assert confirmed["resumed_tasks"] == 1
    drain()
    assert run_row(shop, waiting).status == "completed", "the earlier approval still counts"
    approve(shop, pending_approval(shop, later).id)
    drain()
    assert len(erp.orders()) == 2 and _automation(shop).current_policy_id == policy
    service.confirm_account(shop.owner, shop.connections["erp"])
    drain()
    assert len(erp.orders()) == 2


def _automation(world) -> Automation:
    with tenant_tx(world.tenant_id) as session:
        return session.get(Automation, world.task)


def test_a_key_for_another_account_is_a_new_connection_and_wakes_nothing(shop, erp, monkeypatch):
    run = order_event(shop, shop.task, "other", "2 cases FISH-1")["run_id"]
    drain()
    set_key(shop, {"api_key": "revoked", "api_secret": "revoked"})
    approve(shop, pending_approval(shop, run).id)
    drain()
    monkeypatch.setattr(erpnext, "identity", lambda site, credentials: "someone-else@erp.example")
    other = new_key(shop)
    assert other["connection_id"] != shop.connections["erp"]
    assert service.confirm_account(shop.owner, other["connection_id"])["resumed_tasks"] == 0
    drain()
    assert run_row(shop, run).status == "waiting_external" and erp.orders() == []


def test_a_working_account_takes_a_different_key_but_not_the_same_one(shop):
    with pytest.raises(GluonsError) as same:
        new_key(shop)
    assert same.value.code == "CONNECTION_ALREADY_EXISTS"
    rotated = new_key(shop, {"api_key": "next-key", "api_secret": "next-secret"})
    assert rotated["connection_id"] == shop.connections["erp"]
    with tenant_tx(shop.tenant_id) as session:
        connection = session.get(Connection, shop.connections["erp"])
        assert vault.read(session, shop.tenant_id, connection.credential_ref)["api_key"] == "next-key"
        assert "connection.key_replaced" in set(session.execute(select(AuditEvent.event_type)).scalars())


def test_a_raised_budget_and_a_new_month_continue_the_work(shop):
    run = order_event(shop, shop.task, "budget", "2 cases FISH-1")["run_id"]
    with tenant_tx(shop.tenant_id) as session:
        session.execute(update(Organization).values(monthly_budget_usd=5))

    def stop(started_at):
        with tenant_tx(shop.tenant_id) as session:
            session.execute(update(Run).where(Run.id == run).values(status="waiting_external", cursor="extract"))
            session.execute(text("delete from step_runs"))
            session.add(StepRun(id="stp_budget", tenant_id=shop.tenant_id, run_id=run, node_id="extract", primitive="domain",
                                status="waiting_external", error="BUDGET_EXCEEDED", started_at=started_at))
        with system_tx() as session:
            session.execute(text("delete from jobs where tenant_id = :t"), {"t": shop.tenant_id})

    stop(utcnow())
    service.confirm_account(shop.owner, shop.connections["erp"])
    operations.set_budget(shop.owner, 4)
    assert recovery.wake_new_month(shop.tenant_id) == 0 and _queued(shop) == 0, "neither an account nor a lower budget helps"
    operations.set_budget(shop.owner, 50)
    assert _queued(shop) == 1
    stop(utcnow() - timedelta(days=40))
    assert recovery.wake_new_month(shop.tenant_id) == 1


def _queued(world) -> int:
    with system_tx() as session:
        return len(session.execute(select(Job.id).where(Job.tenant_id == world.tenant_id, Job.kind == "run.advance", Job.status == "queued")).all())


# ---- Uncertain writes ----


def test_a_lost_answer_is_not_called_a_failure_and_a_check_finishes_the_order(shop, erp, monkeypatch):
    run = stuck(shop, erp)
    exhaust(shop, run, monkeypatch)
    assert run_row(shop, run).status == "reconciliation_required"
    (item,) = recovery.unresolved(shop.owner)
    assert item["approved"]["items"][0]["sku"] == "FISH-1" and "may or may not exist" in item["explanation"]

    result = recovery.check_action(shop.owner, item["receipt_id"])
    assert result["result"] == "matches"
    drain()
    assert run_row(shop, run).status == "completed" and len(erp.orders()) == 1
    assert recovery.unresolved(shop.owner) == [] and incidents(shop) == []
    with pytest.raises(GluonsError, match="already settled"):
        recovery.check_action(shop.owner, item["receipt_id"])


def test_a_record_that_differs_stays_open_until_it_is_corrected_there(shop, erp, sandbox_erp, monkeypatch):
    run = stuck(shop, erp, "altered", altered=True)
    assert run_row(shop, run).status == "reconciliation_required"
    (item,) = recovery.unresolved(shop.owner)
    again = recovery.check_action(shop.owner, item["receipt_id"])
    assert again["result"] == "differs" and again["differences"] and run_row(shop, run).status == "reconciliation_required"
    with pytest.raises(GluonsError, match="Correct it there"):
        recovery.send_again(shop.owner, item["receipt_id"], note="try again")
    # The owner fixes the draft in the ERP.
    from gluons.actions import Readback
    from gluons.connectors.erpnext import ErpOrderConnector
    monkeypatch.setattr(ErpOrderConnector, "verify", lambda self, ctx, payload, result: Readback(found=True, matches=True, record={"name": result.provider_object_id}))
    assert recovery.check_action(shop.owner, item["receipt_id"])["result"] == "matches"
    drain()
    assert run_row(shop, run).status == "completed" and len(erp.orders()) == 1


def nothing_landed(world, erp, monkeypatch):
    run = stuck(world, erp, "absent")
    erp.reset()  # The write never reached the ERP after all.
    exhaust(world, run, monkeypatch)
    return run, recovery.unresolved(world.owner)[0]["receipt_id"]


def test_sending_again_needs_a_fresh_empty_check_and_the_owner_in_the_browser(shop, erp, monkeypatch):
    run, receipt = nothing_landed(shop, erp, monkeypatch)
    with pytest.raises(GluonsError, match="Check for the record first"):
        recovery.send_again(shop.owner, receipt, note="It is not in the ERP")
    assert recovery.check_action(shop.owner, receipt)["result"] == "not_found"
    assert erp.orders() == [] and run_row(shop, run).status == "reconciliation_required", "a check never writes"
    for principal in (replace(shop.owner, session_id=None), replace(shop.owner, kind="assistant"), replace(shop.owner, role=Role.OPERATOR)):
        with pytest.raises(GluonsError):
            recovery.send_again(principal, receipt, note="It is not in the ERP")
    assert recovery.send_again(shop.owner, receipt, note="It is not in the ERP")["status"] == "sending_again"
    drain()
    assert run_row(shop, run).status == "completed" and len(erp.orders()) == 1


def test_an_old_check_is_not_enough_to_send_again(shop, erp, monkeypatch):
    _, receipt = nothing_landed(shop, erp, monkeypatch)
    recovery.check_action(shop.owner, receipt)
    monkeypatch.setattr(recovery, "utcnow", lambda: utcnow() + timedelta(minutes=16))
    with pytest.raises(GluonsError, match="15 minutes"):
        recovery.send_again(shop.owner, receipt, note="It is not in the ERP")


def test_a_person_can_close_it_and_it_is_never_called_verified(shop, erp, monkeypatch):
    run, receipt = nothing_landed(shop, erp, monkeypatch)
    recovery.close_action(shop.owner, receipt, note="Entered by hand")
    row = next(item for item in receipts(shop) if item.id == receipt)
    assert row.status == "closed_unverified" and row.verified is False
    finished = run_row(shop, run)
    assert finished.status == "cancelled" and finished.outcome["verified"] is False and incidents(shop) == []
    with tenant_tx(shop.tenant_id) as session:
        event = session.execute(select(AuditEvent).where(AuditEvent.event_type == "action.closed_unverified")).scalar_one()
    assert event.data["note"] == "Entered by hand"
    replay = gateway.execute(gateway.ActionRequest(
        tenant_id=shop.tenant_id, action=row.action, input=row.expected, idempotency_key=row.idempotency_key, mode="supervised",
        automation_id=shop.task, run_id=run, connection_id=row.connection_id, skill_actions=("erp.order.create",)))
    assert replay.status == "denied" and replay.reasons == ("ACTION_CLOSED_BY_PERSON",) and erp.orders() == []


def test_the_sweep_checks_a_few_times_further_apart_and_finishes_what_it_can(shop, erp, monkeypatch):
    run = stuck(shop, erp, "sweep")
    exhaust(shop, run, monkeypatch)
    looks = []
    real = recovery._look
    monkeypatch.setattr(recovery, "_look", lambda *args: (looks.append(1), ("unavailable", None, "down"))[1])
    with tenant_tx(shop.tenant_id) as session:
        session.execute(update(ActionReceipt).values(updated_at=utcnow() - timedelta(hours=1)))
    clock = [utcnow()]
    monkeypatch.setattr(recovery, "utcnow", lambda: clock[0])
    worker.HANDLERS["reconcile.sweep"](None, "test")
    worker.HANDLERS["reconcile.sweep"](None, "test")
    assert len(looks) == 1, "the second look waits"
    for _ in range(20):
        clock[0] += timedelta(hours=12)
        recovery.sweep(shop.tenant_id)
    assert len(looks) == recovery.MAX_AUTOMATIC_CHECKS, "then it is left to a person"
    with tenant_tx(shop.tenant_id) as session:
        for incident in session.execute(select(Incident).where(Incident.kind == "stale_action")).scalars():
            incident.diagnosis = {**incident.diagnosis, "checks": 0}
    monkeypatch.setattr(recovery, "_look", real)
    clock[0] += timedelta(hours=12)
    assert recovery.sweep(shop.tenant_id) == {"checked": 1, "confirmed": 1}
    drain()
    assert run_row(shop, run).status == "completed" and incidents(shop) == []


def test_another_business_and_a_busy_action_are_refused(shop, erp, monkeypatch):
    run = stuck(shop, erp, "scope")
    receipt = recovery.unresolved(shop.owner)[0]["receipt_id"]
    stranger = World.create("Other")
    with pytest.raises(GluonsError) as hidden:
        recovery.check_action(stranger.owner, receipt)
    assert hidden.value.code == "NOT_FOUND" and recovery.unresolved(stranger.owner) == []
    from gluons.db.session import operation_lock
    row = next(item for item in receipts(shop) if item.id == receipt)
    with operation_lock(f"action:{shop.tenant_id}:{row.action}:{row.idempotency_key}"):
        with pytest.raises(GluonsError, match="right now"):
            recovery.check_action(shop.owner, receipt)
    assert run_row(shop, run).status == "retrying"


def test_the_web_routes_and_assistant_tools_reach_the_same_recovery(shop, erp, monkeypatch):
    from fastapi.testclient import TestClient

    from gluons.api.app import create_app
    from gluons.api.deps import current_principal

    _, receipt = nothing_landed(shop, erp, monkeypatch)
    app = create_app()
    app.dependency_overrides[current_principal] = lambda: shop.owner
    with TestClient(app) as client:
        (item,) = client.get("/v1/actions/unresolved").json()["actions"]
        assert item["receipt_id"] == receipt and item["automation"]
        assert client.post(f"/v1/actions/{receipt}/check").json()["result"] == "not_found"
        assert client.post(f"/v1/actions/{receipt}/close", json={}).status_code == 422, "a reason is required"
        assert client.post(f"/v1/actions/{receipt}/close", json={"note": "Entered by hand"}).json()["status"] == "closed_unverified"
        assert client.post("/v1/incidents/inc_missing/retry").status_code == 404


# ---- Jobs ----


def dead_job(world, monkeypatch, kind="gmail.ingest", payload=None, error=RuntimeError("mail server down")):
    def broken(job, worker_id):
        raise error

    with monkeypatch.context() as patch:
        patch.setitem(worker.HANDLERS, kind, broken)
        with tenant_tx(world.tenant_id) as session:
            queue.enqueue(session, kind, payload or {"connection_id": "con_x", "message_id": "m1"}, tenant_id=world.tenant_id, max_attempts=1)
        drain()
    return next(item for item in incidents(world) if item.kind == "dead_letter")


def test_a_stopped_job_runs_again_once_and_a_second_stop_is_a_new_incident(shop, monkeypatch):
    incident = dead_job(shop, monkeypatch)
    seen = []
    monkeypatch.setitem(worker.HANDLERS, "gmail.ingest", lambda job, worker_id: seen.append(job.payload["message_id"]))
    assert recovery.retry_job(shop.owner, incident.id)["status"] == "queued"
    with pytest.raises(GluonsError, match="already sent again"):
        recovery.retry_job(shop.owner, incident.id)
    drain()
    assert seen == ["m1"]
    again = dead_job(shop, monkeypatch)
    assert again.id != incident.id


def test_work_that_stays_busy_or_has_no_handler_is_reported_not_lost(shop, monkeypatch):
    dead_job(shop, monkeypatch, error=worker.RetryLater(1))
    with tenant_tx(shop.tenant_id) as session:
        queue.enqueue(session, "nobody.handles", {}, tenant_id=shop.tenant_id, max_attempts=1)
    drain()
    unknown = next(item for item in incidents(shop) if item.diagnosis["kind"] == "nobody.handles")
    with pytest.raises(GluonsError, match="can't be repeated safely"):
        recovery.retry_job(shop.owner, unknown.id)


def test_a_job_retry_is_scoped_and_needs_task_control(shop, monkeypatch):
    incident = dead_job(shop, monkeypatch)
    with pytest.raises(GluonsError) as viewer:
        recovery.retry_job(replace(shop.owner, role=Role.VIEWER), incident.id)
    assert viewer.value.code == "FORBIDDEN"
    with pytest.raises(GluonsError) as stranger:
        recovery.retry_job(World.create("Other").owner, incident.id)
    assert stranger.value.code == "NOT_FOUND"


def test_every_retryable_job_has_a_handler():
    assert recovery.RETRYABLE_JOBS <= set(worker.HANDLERS)
