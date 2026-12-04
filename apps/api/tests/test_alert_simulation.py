"""Fictional business exceptions through the actual Gluons inbox, mail, and MCP tools."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from gluons import events, identity, tasks
from gluons.authz import Role
from gluons.config import get_settings
from gluons.core import new_id, utcnow
from gluons.db.models import AuditEvent, Incident, Membership, Notification, User
from gluons.db.session import public_tx, tenant_tx
from helpers import World, add_member, make_user
from test_mcp_tools_contract import error_code, payload, session
from test_mcp_tools_contract import mcp_url as mcp_url
from test_security_hardening import mail_for


def _incident(world, title, deadline, *, deliver_after=None):
    incident_id = new_id("inc")
    with tenant_tx(world.tenant_id) as db:
        db.add(Incident(id=incident_id, tenant_id=world.tenant_id, kind="dispatch_exception", summary=title))
        events.notify(db, world.tenant_id, kind="dispatch_exception", title=title, severity="action",
                      resource_type="incident", resource_id=incident_id, link=f"/incidents/{incident_id}",
                      recipient_role=Role.OPERATOR, deliver_after=deliver_after, escalate_after=deadline)
        db.flush()
        notification_id = db.scalar(select(Notification.id).where(Notification.resource_id == incident_id))
    return incident_id, notification_id


def _delivered(address, title):
    return sum(message["subject"] == f"Gluons: {title}" for message in mail_for(address))


def test_quiet_hours_and_acknowledgement_keep_dispatch_exceptions_distinct(mcp_url, world, monkeypatch):
    primary_id, primary_email = make_user()
    primary = add_member(world.tenant_id, primary_id, "operator")
    former_id, former_email = make_user()
    add_member(world.tenant_id, former_id, "operator")
    with tenant_tx(world.tenant_id) as db:
        former_membership = db.scalar(select(Membership.id).where(Membership.user_id == former_id))
    identity.change_member_role(world.owner, former_membership, "viewer")
    former = identity.principal_for_user(former_id, world.tenant_id)
    staff = replace(world, owner=primary, user_id=primary_id, email=primary_email)
    viewer = replace(world, owner=former, user_id=former_id, email=former_email)
    other = World.create("Unrelated Fieldstone Services")
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", f"{world.email},{primary_email},{former_email}")
    now = utcnow()
    morning = now + timedelta(hours=8)
    _, deferred = _incident(world, "Fieldstone appointment needs a dispatcher", morning + timedelta(minutes=20), deliver_after=morning)
    incident_id, urgent = _incident(world, "Fieldstone confirmed job has no available technician", now + timedelta(minutes=10))
    clock = now
    monkeypatch.setattr(events, "utcnow", lambda: clock)

    events.deliver_urgent()
    events.deliver_urgent()
    assert _delivered(primary_email, "Fieldstone appointment needs a dispatcher") == 0
    assert _delivered(primary_email, "Fieldstone confirmed job has no available technician") == 1
    assert _delivered(former_email, "Fieldstone confirmed job has no available technician") == 0
    assert _delivered(world.email, "Fieldstone confirmed job has no available technician") == 0
    tasks.mark_notification_read(primary, urgent)

    _, (alerts, denied) = session(mcp_url, viewer, ("get_alerts", {}), ("acknowledge_alert", {"notification_id": urgent}))
    assert payload(alerts)["notifications"] == []
    assert error_code(denied) == "FORBIDDEN"
    _, (missing,) = session(mcp_url, other, ("acknowledge_alert", {"notification_id": urgent}))
    assert error_code(missing) == "NOT_FOUND"

    clock = now + timedelta(minutes=10)
    events.deliver_urgent()
    events.deliver_urgent()
    assert _delivered(world.email, "Fieldstone confirmed job has no available technician") == 1
    clock = morning
    events.deliver_urgent()
    assert _delivered(primary_email, "Fieldstone appointment needs a dispatcher") == 1

    calls = ("acknowledge_alert", {"notification_id": deferred})
    _, (ack, repeated) = session(mcp_url, staff, calls, calls)
    assert payload(ack) == payload(repeated)
    clock = morning + timedelta(minutes=30)
    events.deliver_urgent()
    assert _delivered(world.email, "Fieldstone appointment needs a dispatcher") == 0
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Incident, incident_id).status == "open"
        assert db.get(Notification, urgent).acknowledged_at is None
        assert db.get(Notification, deferred).acknowledged_by == primary_id
        recorded = db.scalars(select(AuditEvent.id).where(
            AuditEvent.event_type == "notification.acknowledged", AuditEvent.resource_id == deferred,
        )).all()
        assert len(recorded) == 1


def test_delivery_failure_falls_back_and_confirmed_recipient_is_not_replayed(world, monkeypatch):
    primary_id, primary_email = make_user()
    add_member(world.tenant_id, primary_id, "operator")
    backup_id, backup_email = make_user()
    add_member(world.tenant_id, backup_id, "owner")
    disabled_id, disabled_email = make_user()
    add_member(world.tenant_id, disabled_id, "owner")
    with public_tx() as db:
        db.get(User, disabled_id).disabled_at = utcnow()
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", f"{primary_email},{world.email},{backup_email},{disabled_email}")
    title = "Fieldstone dispatch review needs a fallback"
    deadline = utcnow() + timedelta(minutes=20)
    _, notification_id = _incident(world, title, deadline)
    send = events.mail.send

    def fail_two_recipients(address, subject, body):
        if address in {primary_email, backup_email}:
            raise OSError("fictional mailbox temporarily unavailable")
        send(address, subject, body)

    monkeypatch.setattr(events.mail, "send", fail_two_recipients)
    with pytest.raises(OSError, match="fictional mailbox"):
        events.deliver_urgent()
    assert _delivered(world.email, title) == 1
    assert _delivered(disabled_email, title) == 0

    monkeypatch.setattr(events, "utcnow", lambda: deadline)
    monkeypatch.setattr(events.mail, "send", send)
    events.deliver_urgent()
    events.deliver_urgent()
    assert _delivered(world.email, title) == 1
    assert _delivered(backup_email, title) == 1
    assert _delivered(primary_email, title) == 0
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Notification, notification_id).escalated_at == deadline


def test_owner_sets_role_and_quiet_hours_in_chat(mcp_url, world, monkeypatch):
    reviewer_id, reviewer_email = make_user()
    reviewer = add_member(world.tenant_id, reviewer_id, "approver")
    dispatcher_id, dispatcher_email = make_user()
    add_member(world.tenant_id, dispatcher_id, "operator")
    staff = replace(world, owner=reviewer, user_id=reviewer_id, email=reviewer_email)
    unrelated = World.create("Unrelated company with independent alerts")
    scope = "gluons.read gluons.tasks gluons.alert_settings"
    _, (first,) = session(mcp_url, world, ("get_alert_settings", {}), scopes=scope)
    current = payload(first)
    route = {"recipient_role": "approver", "acknowledge_within_minutes": 20,
             "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "Asia/Kolkata"}}
    request = {"kind": "gmail_attachment_review", "rule": route, "expected_version": current["version"]}
    write = ("configure_alert_setting", request)
    _, (no_scope,) = session(mcp_url, world, write, scopes="gluons.read gluons.tasks")
    assert error_code(no_scope) == "FORBIDDEN"
    _, (no_role,) = session(mcp_url, staff, write, scopes=scope)
    assert error_code(no_role) == "FORBIDDEN"

    _, (updated, repeated, stale) = session(
        mcp_url, world, write, write,
        ("configure_alert_setting", request | {"rule": route | {"recipient_role": "admin"}}), scopes=scope,
    )
    revisions = payload(updated)
    assert payload(repeated) == revisions
    assert revisions["rules"] == {"gmail_attachment_review": route}
    assert error_code(stale) == "CONFLICT_VERSION"
    _, (other,) = session(mcp_url, unrelated, ("get_alert_settings", {}), scopes=scope)
    assert payload(other)["rules"] == {}

    clock = datetime(2026, 12, 7, 18, tzinfo=UTC)
    next_shift = datetime(2026, 12, 8, 1, 30, tzinfo=UTC)
    monkeypatch.setattr(events, "utcnow", lambda: clock)
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", f"{reviewer_email},{dispatcher_email},{world.email}")
    title = "Fieldstone order file must be checked"
    with tenant_tx(world.tenant_id) as db:
        events.notify(db, world.tenant_id, kind="gmail_attachment_review", severity="action", title=title,
                      recipient_role=Role.OPERATOR, escalate_after=clock + timedelta(minutes=20))
        db.flush()
        row = db.scalar(select(Notification).where(Notification.title == title))
        assert row.recipient_role == "approver" and row.deliver_after == next_shift
        assert row.escalate_after == next_shift + timedelta(minutes=20)
        alert_id = row.id
    events.deliver_urgent()
    assert _delivered(reviewer_email, title) == _delivered(dispatcher_email, title) == 0
    clock = next_shift
    events.deliver_urgent()
    assert _delivered(reviewer_email, title) == 1 and _delivered(dispatcher_email, title) == 0
    _, (acknowledged,) = session(mcp_url, staff, ("acknowledge_alert", {"notification_id": alert_id}), scopes=scope)
    assert payload(acknowledged)["id"] == alert_id
    clock += timedelta(minutes=25)
    events.deliver_urgent()
    assert _delivered(world.email, title) == 0
