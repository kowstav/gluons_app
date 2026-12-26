"""Plain causes for stopped work, and runs at a time of day in the business's own time zone."""
from __future__ import annotations

import ast
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text

import gluons
from gluons.core import GluonsError
from gluons.db.models import Run
from gluons.db.session import tenant_tx
from gluons.runtime import daily, engine, lifecycle, worker
from gluons.runtime.explain import CAUSES, UNKNOWN, explain
from helpers import drain, order_event
from test_order_vertical import approve, pending_approval, run_row

SOURCE = Path(gluons.__file__).parent
# Said when something is allowed, so they never explain a stop.
ALLOWED = {"READ_GRANTED", "WITHIN_POLICY"}


def test_every_reason_the_policy_and_gateway_give_has_a_plain_cause():
    codes = set()
    for name in ("policy.py", "gateway.py"):
        for node in ast.walk(ast.parse((SOURCE / name).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[A-Z]+(_[A-Z]+)+", node.value):
                codes.add(node.value)
    assert codes - ALLOWED <= set(CAUSES), sorted(codes - ALLOWED - set(CAUSES))


def test_no_cause_shows_a_code_or_a_dead_end():
    for code, cause in CAUSES.items():
        words = cause.what + cause.next
        assert not re.search(r"[A-Z]{2,}_|_", words), code
        assert cause.what.endswith(".") and cause.next.endswith("."), code


def test_what_a_person_can_do_comes_before_what_passes_by_itself():
    assert explain("PROVIDER_UNAVAILABLE,PROVIDER_UNREACHABLE")["code"] == "PROVIDER_UNREACHABLE"
    assert explain("POLICY_DENIED: PER_ACTION_LIMIT_EXCEEDED")["code"] == "PER_ACTION_LIMIT_EXCEEDED"
    assert explain("PROVIDER_UNREACHABLE", "OUTCOME_UNCERTAIN")["link"] == "/incidents"
    assert explain("PROVIDER_UNREACHABLE")["continues_by_itself"] and "stopped trying" in explain("PROVIDER_UNREACHABLE", ended=True)["what_to_do"]


def test_unknown_problems_are_never_guessed_and_plain_words_pass_through():
    assert explain(None, "") is None
    assert explain("SOMETHING_NEW: x")["what_happened"] == UNKNOWN.what and explain("SOMETHING_NEW: x")["code"] == "SOMETHING_NEW"
    assert explain("KeyError: 'sku'")["what_happened"] == UNKNOWN.what
    assert explain("Supply `stock` facts for reorder.")["what_happened"] == "Supply `stock` facts for reorder."


def test_a_stopped_order_says_why_and_a_healthy_one_says_nothing(world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    automation = world.supervised_automation()["id"]
    run = order_event(world, automation, "explain-1", "2 cases FISH-1")["run_id"]
    drain()
    assert engine.diagnose(world.tenant_id, run)["explanation"] is None, "waiting for approval isn't a problem"
    erp.fault(alter_next=True)
    approve(world, pending_approval(world, run).id)
    drain()
    assert run_row(world, run).status == "reconciliation_required"
    found = engine.diagnose(world.tenant_id, run)["explanation"]
    assert found["code"] == "READBACK_MISMATCH" and found["link"] == "/incidents"


AT = {"kind": "daily", "at": "07:30"}
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(("zone", "now", "slot"), [
    ("America/Los_Angeles", "2026-12-26T15:29", None), ("America/Los_Angeles", "2026-12-26T15:30", "2026-12-26T07:30"),
    ("America/Los_Angeles", "2026-07-01T14:30", "2026-07-01T07:30"),  # Summer time: one hour earlier in UTC, still 7:30 for the owner.
    ("Asia/Kolkata", "2026-12-26T02:00", "2026-12-26T07:30"), ("Pacific/Auckland", "2026-12-25T18:30", "2026-12-26T07:30"),
    ("America/Los_Angeles", "2026-12-26T21:29", "2026-12-26T07:30"), ("America/Los_Angeles", "2026-12-26T21:30", None), (None, "2026-12-26T07:31", "2026-12-26T07:30")])
def test_the_time_is_the_businesss_own(zone, now, slot):
    assert daily.due(AT, zone, datetime.fromisoformat(now).replace(tzinfo=UTC), LONG_AGO) == slot


def test_a_time_that_the_clock_change_skips_or_repeats_runs_once():
    skipped, repeated = {"kind": "daily", "at": "02:30"}, {"kind": "daily", "at": "01:30"}
    for trigger, start in ((skipped, datetime(2026, 3, 8, 6, tzinfo=UTC)), (repeated, datetime(2026, 11, 1, 5, tzinfo=UTC))):
        slots = {daily.due(trigger, "America/New_York", start + timedelta(minutes=15 * step), LONG_AGO) for step in range(24)}
        assert len(slots - {None}) == 1


def test_weekdays_late_evenings_and_new_automations():
    evening = {"kind": "daily", "at": "23:50", "weekdays": [4]}  # Friday, December 25, 2026
    past_midnight = datetime(2026, 12, 26, 8, 5, tzinfo=UTC)
    assert daily.due(evening, "America/Los_Angeles", past_midnight, LONG_AGO) == "2026-12-25T23:50"
    assert daily.due({**evening, "weekdays": [5]}, "America/Los_Angeles", past_midnight, LONG_AGO) is None
    assert daily.due(evening, "America/Los_Angeles", past_midnight, past_midnight - timedelta(minutes=1)) is None


@pytest.mark.parametrize("change", [{"at": "7:30"}, {"at": "24:00"}, {"at": None}, {"weekdays": []}, {"weekdays": [7]}, {"weekdays": [True]}, {"seconds": 5}])
def test_an_unclear_schedule_is_refused(world, change):
    with pytest.raises(GluonsError):
        lifecycle.create(world.owner, skill_id="multichannel_order_entry", trigger={**AT, **change})


def test_the_scheduler_makes_one_run_a_day(world, monkeypatch):
    automation = lifecycle.create(world.owner, skill_id="multichannel_order_entry", trigger=AT)
    lifecycle.start_trial(world.owner, automation["id"], "shadow", automation["version"])
    with tenant_tx(world.tenant_id) as session:
        session.execute(text("update automations set created_at = '2026-12-01' where id = :i"), {"i": automation["id"]})
        session.execute(text("update organizations set timezone = 'Asia/Kolkata' where id = :i"), {"i": world.tenant_id})
    for moment in ("2026-12-26T01:59", "2026-12-26T02:00", "2026-12-26T02:01", "2026-12-26T05:00", "2026-12-27T02:00"):
        monkeypatch.setattr(worker, "utcnow", lambda moment=moment: datetime.fromisoformat(moment).replace(tzinfo=UTC))
        worker.scheduler_tick()
    with tenant_tx(world.tenant_id) as session:
        found = session.scalars(select(Run.source_event_id).where(Run.automation_id == automation["id"]).order_by(Run.source_event_id)).all()
    assert found == ["schedule:2026-12-26T07:30", "schedule:2026-12-27T07:30"]
