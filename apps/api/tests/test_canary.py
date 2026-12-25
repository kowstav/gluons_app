"""The pilot report counts what happened and never judges it. ERP and mailbox are labelled simulators."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import text

from gluons import canary, recovery
from gluons.authz import Role
from gluons.core import GluonsError, utcnow
from gluons.db.session import tenant_tx
from helpers import World, drain, order_event
from test_order_vertical import approve, pending_approval
from test_unclear_orders import decide

START = timedelta(days=30)


@pytest.fixture
def pilot(world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    world.owner = replace(world.owner, session_id="browser-session")
    world.task = world.supervised_automation()["id"]
    return world


def send(world, event, message):
    run = order_event(world, world.task, event, message)["run_id"]
    drain()
    return run


def report(world, **kwargs):
    return canary.report(world.owner, world.task, since=utcnow() - START, **kwargs)


def test_every_event_is_counted_once_under_what_the_records_show(pilot, erp):
    approved = send(pilot, "ok", "2 cases FISH-1")
    decide(pilot, approved)
    corrected = send(pilot, "fix", "3 oil")
    decide(pilot, corrected, resolution={"lines": [{"item_text": "OIL-A", "quantity": 3}]})
    decide(pilot, corrected)
    refused = send(pilot, "refused", "1 bag X-9")
    decide(pilot, refused, "deny")
    duplicate = send(pilot, "again", "2 cases FISH-1")
    decide(pilot, duplicate)
    altered = send(pilot, "altered", "4 cases FISH-1")
    erp.fault(alter_next=True)
    approve(pilot, pending_approval(pilot, altered).id)
    drain()
    waiting = send(pilot, "waiting", "5 cases FISH-1")

    result = report(pilot)
    assert result["events"] == 6 and sum(result["outcomes"].values()) == 6
    expected = {"approved": 1, "corrected": 1, "exception": 1, "duplicate": 1, "unresolved": 1, "waiting": 1}
    assert {name: count for name, count in result["outcomes"].items() if count} == expected
    assert result["receipts"] == {"confirmed_by_readback": 2, "of": 3}
    assert result["safety"] == {"writes_without_policy": 0, "supervised_writes_without_approval": 0, "repeated_records": 0}
    assert result["judged"] == {"count": 0, "of": 6} and result["correct"]["share"] == "0.0000"
    newest = result["recent_events"][0]
    assert newest["id"] == waiting and newest["message"] == "5 cases FISH-1" and newest["verdict"] is None
    assert waiting in result["not_judged"] and result["minutes_people_took_to_decide"]["events"] >= 6
    assert not result["gate"]["passed"] and "cannot pass it" in result["gate"]["misses"][0]


def test_a_person_judges_and_can_change_their_mind_without_erasing_it(pilot):
    run = send(pilot, "judge", "2 cases FISH-1")
    decide(pilot, run)
    canary.judge(pilot.owner, run, "wrong", "Wrong day")
    assert report(pilot)["correct"]["count"] == 0
    canary.judge(pilot.owner, run, "correct", "The day was right after all")
    canary.record_support(pilot.owner, pilot.task, 12, "Call about labels")
    result = report(pilot)
    assert result["correct"] == {"count": 1, "of": 1, "share": "1.0000"} and result["support_minutes"] == {"recorded": 12, "entries": 1}
    with tenant_tx(pilot.tenant_id) as session:
        assert session.execute(text("select count(*) from audit_events where event_type = 'canary.event_judged'")).scalar_one() == 2


def test_calling_unfinished_work_correct_does_not_make_it_count(pilot):
    run = send(pilot, "open", "2 cases FISH-1")
    canary.judge(pilot.owner, run, "correct", "Looks right so far")
    assert report(pilot)["correct"]["count"] == 0


def test_the_gate_passes_only_with_live_records_enough_events_days_and_verdicts(pilot, erp):
    run = send(pilot, "gate", "2 cases FISH-1")
    decide(pilot, run)
    with tenant_tx(pilot.tenant_id) as session:
        columns = "tenant_id, automation_id, skill_id, skill_version, policy_id, mode, status, source, input, state, outcome"
        session.execute(text(f"""insert into runs (id, source_event_id, created_at, {columns})
            select 'run_gate_' || n, 'gate-' || n, now() - (n % 8) * interval '1 day', {columns} from runs, generate_series(1, 59) n where id = :run"""), {"run": run})
        receipt = ("tenant_id, automation_id, skill_id, action, mode, payload_hash, connection_id, provider, status, expected, verified, verified_at, "
                   "policy_id, approval_id")
        session.execute(text(f"""insert into action_receipts (id, run_id, idempotency_key, environment, provider_object_id, {receipt})
            select 'rcp_gate_' || n, 'run_gate_' || n, 'gate-' || n, 'live', 'SO-' || n, {receipt} from action_receipts, generate_series(1, 59) n where run_id = :run"""), {"run": run})
    simulated = report(pilot)
    assert simulated["events"] == 60 and simulated["evidence"] == "simulated or sandbox" and not simulated["gate"]["passed"]
    with tenant_tx(pilot.tenant_id) as session:
        session.execute(text("update action_receipts set environment = 'live'"))
    assert report(pilot)["gate"]["misses"][0] == "60 events have not been judged by a person."
    events = report(pilot)["not_judged"]
    for number, event in enumerate(events):
        canary.judge(pilot.owner, event, "wrong" if number < 3 else "correct", "Compared with the email")
    passed = report(pilot)
    assert passed["correct"] == {"count": 57, "of": 60, "share": "0.9500"} and passed["gate"] == {**passed["gate"], "passed": True, "misses": []}
    canary.judge(pilot.owner, events[10], "wrong", "One more")
    assert report(pilot)["gate"]["misses"] == ["93.3% judged correct, below 95%."]
    canary.judge(pilot.owner, events[10], "correct", "Checked again")
    with tenant_tx(pilot.tenant_id) as session:
        session.execute(text("update action_receipts set approval_id = null where id = 'rcp_gate_1'"))
    assert report(pilot)["gate"]["misses"] == ["1 supervised writes without approval."]


def test_a_write_closed_by_a_person_is_unresolved_not_correct(pilot, erp, monkeypatch):
    run = send(pilot, "closed", "4 cases FISH-1")
    erp.fault(alter_next=True)
    approve(pilot, pending_approval(pilot, run).id)
    drain()
    recovery.close_action(pilot.owner, recovery.unresolved(pilot.owner)[0]["receipt_id"], note="Fixed by hand")
    canary.judge(pilot.owner, run, "correct", "Fixed by hand")
    result = report(pilot)
    assert result["outcomes"]["unresolved"] == 1 and result["correct"]["count"] == 0


def test_access_scope_and_input(pilot):
    run = send(pilot, "scope", "2 cases FISH-1")
    for principal in (replace(pilot.owner, session_id=None), replace(pilot.owner, kind="assistant"), replace(pilot.owner, role=Role.OPERATOR)):
        with pytest.raises(GluonsError):
            canary.judge(principal, run, "correct", "note")
    stranger = replace(World.create("Other").owner, session_id="s")
    with pytest.raises(GluonsError):
        canary.judge(stranger, run, "correct", "note")
    with pytest.raises(GluonsError):
        canary.report(stranger, pilot.task, since=utcnow() - START)
    with pytest.raises(GluonsError):
        canary.report(pilot.owner, pilot.task, since=utcnow() + START)
