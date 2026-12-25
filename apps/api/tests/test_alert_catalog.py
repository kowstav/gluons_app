"""No alert without an entry that says what to do, and no storm of emails when many things stop at once."""
from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

import gluons
from gluons import events, tasks
from gluons.alert_catalog import ALERTS, table
from gluons.core import utcnow
from gluons.db.models import Notification
from gluons.db.session import tenant_tx
from gluons.reports import ANOMALY_PREFIX
from helpers import drain, order_event
from test_security_hardening import deliver_backlog, mail_for, owner_email

SOURCE = Path(gluons.__file__).parent
# Calls whose alert kind is an argument of a helper: function name, then where the kind sits and what goes in front of it.
# `notify_once` takes its kind by keyword, like `notify`.
HELPERS = {"_open_incident": (2, ""), "_notify_once": (2, "connection_"), "_warn_once": (2, "")}
# Kinds that pass through a variable. Each helper above, or a constant, supplies them.
PASSED_ON = {"kind", "events.TRIAL_SAFETY_ALERT", "GROUPED", "f'connection_{notice}'", "post['kind']"}


def constants(node: ast.expr) -> set[str]:
    return {part.value for part in ast.walk(node) if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.replace("_", "").replace(".", "").isalpha()}


def raised() -> set[str]:
    kinds = {events.TRIAL_SAFETY_ALERT, events.GROUPED}
    for path in SOURCE.rglob("*.py"):
        for call in (n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)):
            name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
            kind = next((k.value for k in call.keywords if k.arg == "kind"), None)
            if name in HELPERS:
                position, prefix = HELPERS[name]
                kinds |= {prefix + value for value in constants(call.args[position])}
            elif name == "_open" and kind is not None and path.name == "reports.py":
                kinds |= {ANOMALY_PREFIX + value for value in constants(kind)}
            elif name in ("notify", "notify_once") and kind is not None and path.name != "demo.py":
                found = constants(kind)
                assert ast.unparse(kind) in PASSED_ON or found, f"{path.name}:{call.lineno} raises an alert this test can't follow"
                if ast.unparse(kind) not in PASSED_ON:
                    kinds |= found
    return kinds


def test_every_alert_the_code_raises_says_what_to_do():
    assert raised() == set(ALERTS)
    assert all(alert.when.endswith(".") and alert.do.endswith(".") for alert in ALERTS.values())


def test_the_runbook_matches_the_catalog():
    page = (SOURCE.parents[3] / "docs/runbooks/ALERTS.md").read_text(encoding="utf-8")
    assert page.split("<!-- alerts:start -->\n")[1].split("\n<!-- alerts:end -->")[0] == table()


def raise_alerts(world, count, kind="run_failed", **kwargs):
    for number in range(count):
        with tenant_tx(world.tenant_id) as session:
            events.notify(session, world.tenant_id, kind=kind, title=f"Task {number} stopped", severity="action", **kwargs)


def test_an_outage_sends_a_few_emails_and_one_that_says_there_are_more(world):
    deliver_backlog()
    raise_alerts(world, 40)
    raise_alerts(world, 1, kind="stale_action")
    deliver_backlog()
    subjects = [m["subject"] for m in mail_for(owner_email(world)) if m["subject"].startswith("Gluons: ")]
    assert len([s for s in subjects if "stopped" in s]) == events.STORM_LIMIT + 1  # One of them is the other kind.
    assert len([s for s in subjects if "Several alerts at once" in s]) == 1 and len(subjects) == events.STORM_LIMIT + 2
    page = tasks.notification_page(world.owner)["notifications"]
    assert len(page) == 42 and [n["email"] for n in page].count("grouped") == 35, "nothing is dropped from the feed"
    assert all(n["severity"] == "action" for n in page)


def test_safety_alerts_are_never_held_back(world):
    deliver_backlog()
    raise_alerts(world, 9, kind="safety_escalation")
    with tenant_tx(world.tenant_id) as session:
        assert {row.deliver_after for row in session.scalars(select(Notification))} == {None}


def test_an_email_that_never_went_out_shows_in_the_feed(world, monkeypatch):
    deliver_backlog()
    raise_alerts(world, 1)
    monkeypatch.setattr(events.mail, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("smtp down")))
    with pytest.raises(OSError):
        events.deliver_urgent()
    state = lambda: tasks.notification_page(world.owner)["notifications"][0]["email"]  # noqa: E731
    assert state() == "sending"
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Notification).values(created_at=utcnow() - timedelta(minutes=20)))
    assert state() == "not_sent"
    monkeypatch.undo()
    events.deliver_urgent()
    assert state() == "sent"


def test_an_unclear_write_emails_the_owner(world, erp, sandbox_erp):
    from test_unclear_orders import decide

    deliver_backlog()
    world.connect_erp(sandbox_erp)
    task = world.supervised_automation()["id"]
    run = order_event(world, task, "unclear-write", "2 cases FISH-1")["run_id"]
    drain()
    erp.fault(alter_next=True)
    decide(world, run)
    deliver_backlog()
    letters = mail_for(owner_email(world))
    assert any("needs a person to check it" in m["subject"] and m["body"].rstrip().endswith("/incidents") for m in letters)


def test_a_case_nobody_has_seen_is_announced_and_a_refused_one_is_not(world, erp, sandbox_erp):
    from test_unclear_orders import decide

    world.connect_erp(sandbox_erp)
    task = world.supervised_automation()["id"]
    refused = order_event(world, task, "refused", "1 bag X-9")["run_id"]
    expired = order_event(world, task, "expired", "3 oil")["run_id"]
    drain()
    decide(world, refused, "deny")
    from gluons import approvals
    from gluons.db.models import Approval
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Approval).where(Approval.run_id == expired).values(expires_at=utcnow() - timedelta(minutes=1)))
        approvals.expire_due(session)
    drain()
    with tenant_tx(world.tenant_id) as session:
        told = session.scalars(select(Notification.resource_id).where(Notification.kind == "human_escalation")).all()
    assert told == [expired]
