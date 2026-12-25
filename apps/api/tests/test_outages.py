"""When a service is down or an account has lapsed, work waits, the owner hears it once, and everything continues by itself."""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from gluons.actions import ProviderError
from gluons.connections import gmail_sync, health
from gluons.connectors.erpnext import ErpOrderConnector
from gluons.core import GluonsError, utcnow
from gluons.db.models import (
    ActionReceipt,
    Approval,
    Connection,
    Incident,
    Job,
    Notification,
    StepRun,
)
from gluons.db.session import system_tx, tenant_tx
from gluons.runtime import engine
from helpers import drain, order_event
from test_gmail_sync import connect_gmail
from test_order_vertical import approve, pending_approval, run_row
from test_recovery import GOOD, new_key, set_key
from test_recovery import shop as shop


def told(world, kind):
    with tenant_tx(world.tenant_id) as session:
        return list(session.scalars(select(Notification.title).where(Notification.kind == kind)))


def hurry(world):
    """Brings every waiting job of this business forward, as if its delay had passed."""
    with system_tx() as session:
        session.execute(update(Job).where(Job.tenant_id == world.tenant_id, Job.status == "queued").values(run_at=utcnow()))
    drain()


def approved(shop, event, text="2 cases FISH-1"):
    run = order_event(shop, shop.task, event, text)["run_id"]
    drain()
    approve(shop, pending_approval(shop, run).id)
    return run


def refuse(*args, **kwargs):
    raise httpx.ConnectError("connection refused")


def test_an_erp_that_refuses_connections_is_waited_out_and_the_order_finishes_itself(shop, erp, monkeypatch):
    runs = [order_event(shop, shop.task, name, text)["run_id"] for name, text in (("down-1", "2 cases FISH-1"), ("down-2", "3 cases FISH-1"))]
    drain()
    for run in runs:
        approve(shop, pending_approval(shop, run).id)
    with monkeypatch.context() as patch:
        patch.setattr(httpx.Client, "send", refuse)
        for _ in range(engine.MAX_STEP_ATTEMPTS + 4):
            hurry(shop)
    assert [run_row(shop, run).status for run in runs] == ["retrying", "retrying"]
    with tenant_tx(shop.tenant_id) as session:
        assert set(session.scalars(select(ActionReceipt.status))) == {"not_applied"}, "nothing was sent, so nothing is in doubt"
        assert session.scalars(select(Incident.id)).all() == []
    assert len(told(shop, "provider_unreachable")) == 1 and told(shop, "run_failed") == []
    hurry(shop)
    assert [run_row(shop, run).status for run in runs] == ["completed", "completed"] and len(erp.orders()) == 2


def test_a_lost_answer_followed_by_an_outage_is_looked_up_before_anything_is_sent(shop, erp, monkeypatch):
    run = approved(shop, "lost-then-down")
    erp.fault(drop_response_next=True)
    with monkeypatch.context() as patch:
        lookup = ErpOrderConnector.lookup
        patch.setattr(ErpOrderConnector, "lookup", lambda self, *a: (_ for _ in ()).throw(
            ProviderError("ambiguous", "The ERP can't be reached.", unreachable=True)))
        for _ in range(engine.MAX_STEP_ATTEMPTS + 4):
            hurry(shop)
        assert run_row(shop, run).status == "retrying"
        with tenant_tx(shop.tenant_id) as session:
            assert session.scalar(select(ActionReceipt.status)) == "uncertain", "it never claims to know"
        patch.setattr(ErpOrderConnector, "lookup", lookup)
        hurry(shop)
    assert run_row(shop, run).status == "completed" and len(erp.orders()) == 1


@pytest.mark.parametrize(("reconciling", "kind"), [(False, "retryable"), (True, "ambiguous")])
def test_a_refused_connection_proves_nothing_about_an_earlier_attempt(reconciling, kind):
    with pytest.raises(ProviderError) as failed:
        ErpOrderConnector()._send(refuse, reconciling=reconciling)
    assert failed.value.kind == kind and failed.value.unreachable


def test_after_a_day_a_person_takes_over(shop, erp, monkeypatch):
    run = approved(shop, "long-outage")
    with monkeypatch.context() as patch:
        patch.setattr(httpx.Client, "send", refuse)
        hurry(shop)
        with tenant_tx(shop.tenant_id) as session:
            session.execute(update(StepRun).where(StepRun.run_id == run, StepRun.node_id == "write_erp").values(attempts=engine.MAX_OUTAGE_ATTEMPTS))
        hurry(shop)
    assert run_row(shop, run).status == "failed" and len(told(shop, "run_failed")) == 1


def test_orders_that_arrive_while_the_key_is_broken_can_be_approved_at_once(shop, erp):
    broken = order_event(shop, shop.task, "broke", "2 cases FISH-1")["run_id"]
    drain()
    set_key(shop, {"api_key": "revoked", "api_secret": "revoked"})
    approve(shop, pending_approval(shop, broken).id)
    drain()
    during = approved(shop, "during", "3 cases FISH-1")
    drain()
    assert run_row(shop, during).status == "waiting_external" and erp.orders() == []
    with tenant_tx(shop.tenant_id) as session:
        assert session.scalar(select(Approval.consumed_at).where(Approval.run_id == during)) is None, "the answer is kept for the write"
    new_key(shop, GOOD)
    from gluons.connections import service
    service.confirm_account(shop.owner, shop.connections["erp"])
    drain()
    assert [run_row(shop, run).status for run in (broken, during)] == ["completed", "completed"] and len(erp.orders()) == 2


def test_an_answer_that_ran_out_while_waiting_is_asked_again(shop, erp):
    first = order_event(shop, shop.task, "expire-1", "2 cases FISH-1")["run_id"]
    drain()
    set_key(shop, {"api_key": "revoked", "api_secret": "revoked"})
    approve(shop, pending_approval(shop, first).id)
    drain()
    during = approved(shop, "expire-2", "3 cases FISH-1")
    drain()
    with tenant_tx(shop.tenant_id) as session:
        session.execute(update(Approval).where(Approval.run_id == during).values(expires_at=utcnow() - timedelta(minutes=1)))
    new_key(shop, GOOD)
    from gluons.connections import service
    service.confirm_account(shop.owner, shop.connections["erp"])
    drain()
    assert run_row(shop, during).status == "waiting_approval"
    approve(shop, pending_approval(shop, during).id)
    drain()
    assert run_row(shop, during).status == "completed" and len(erp.orders()) == 2


# ---- The mailbox ----


def queued(world, kind, **payload):
    from gluons import queue
    with tenant_tx(world.tenant_id) as session:
        queue.enqueue(session, kind, payload, tenant_id=world.tenant_id, dedupe_key=f"{kind}:{payload}")


def jobs(world):
    with system_tx() as session:
        return {(job.kind, job.payload.get("message_id")): (job.status, job.attempts) for job in session.scalars(select(Job).where(Job.tenant_id == world.tenant_id))}


def test_a_mail_outage_is_one_alert_and_no_stopped_job(world, monkeypatch):
    mailbox = connect_gmail(world)
    answers = {"down": True}
    read = []

    def ingest(tenant_id, connection_id, message_id):
        if answers["down"]:
            raise GluonsError("GMAIL_UNAVAILABLE", "Gmail is unavailable.", status=502)
        read.append(message_id)

    monkeypatch.setattr(gmail_sync, "ingest_or_hold", ingest)
    monkeypatch.setattr(gmail_sync, "sync_connection", lambda tenant_id, connection_id: ingest(tenant_id, connection_id, "sync"))
    for number in range(8):
        queued(world, "gmail.ingest", connection_id=mailbox, message_id=f"m{number}")
    queued(world, "gmail.sync", connection_id=mailbox)
    for minutes in (0, 5, 20, 90):
        with system_tx() as session:
            session.execute(update(Job).where(Job.tenant_id == world.tenant_id).values(created_at=utcnow() - timedelta(minutes=minutes)))
        for _ in range(3):
            hurry_once(world)
    assert set(jobs(world).values()) == {("queued", 0)} and told(world, "job.dead_letter") == []
    assert told(world, "provider_unreachable") == ["Gmail isn't answering"]
    answers["down"] = False
    hurry(world)
    assert sorted(read) == sorted([*(f"m{n}" for n in range(8)), "sync"]) and {status for status, _ in jobs(world).values()} == {"done"}


def hurry_once(world):
    from gluons.runtime import worker
    with system_tx() as session:
        session.execute(update(Job).where(Job.tenant_id == world.tenant_id, Job.status == "queued").values(run_at=utcnow()))
    worker.run_once("test", limit=50)


def test_mail_already_found_waits_for_the_owner_to_reconnect(world, monkeypatch):
    mailbox = connect_gmail(world)
    monkeypatch.setattr(gmail_sync, "ingest_or_hold", lambda *a: (_ for _ in ()).throw(GluonsError("GMAIL_RECONNECT_REQUIRED", "Google refused access.")))
    queued(world, "gmail.ingest", connection_id=mailbox, message_id="m1")
    hurry_once(world)
    hurry_once(world)
    assert jobs(world)[("gmail.ingest", "m1")] == ("queued", 0) and len(told(world, "connection_needs_reauth")) == 1
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Connection, mailbox).status == "needs_reauth"
        session.get(Connection, mailbox).disconnected_at = utcnow()
    hurry_once(world)
    assert jobs(world)[("gmail.ingest", "m1")][0] == "done", "an owner who disconnected the mailbox ends its work"
    assert health.mark_needs_reauth(world.tenant_id, mailbox, "again") is False


def test_a_request_gmail_does_not_accept_is_still_reported(world, monkeypatch):
    mailbox = connect_gmail(world)
    monkeypatch.setattr(gmail_sync, "ingest_or_hold", lambda *a: (_ for _ in ()).throw(GluonsError("GMAIL_REJECTED", "Gmail did not accept the request.")))
    queued(world, "gmail.ingest", connection_id=mailbox, message_id="bad")
    for _ in range(7):
        hurry_once(world)
    assert jobs(world)[("gmail.ingest", "bad")][0] == "dead" and len(told(world, "job.dead_letter")) == 1

