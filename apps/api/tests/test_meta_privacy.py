"""What Meta sends when someone takes access away. The events are written here from Meta's published examples."""
from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gluons.api.app import app
from gluons.config import get_settings
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Automation, Connection, Notification, VaultSecret, WebhookInbox
from gluons.db.session import system_tx, tenant_tx
from gluons.whatsapp import data_deletion
from test_whatsapp import deliver
from test_whatsapp import wa as wa

SECRET = "double-app-secret"
_later = itertools.count(2)  # Meta sends the same second only for the same event.


def update(event, *, account="777777", at=None, **extra):
    return {"object": "whatsapp_business_account", "entry": [{"id": account, "time": int((at or utcnow() + timedelta(seconds=next(_later))).timestamp()), "changes": [
        {"field": "account_update", "value": {"event": event, **extra}}]}]}


def removed(account="777777", **kwargs):
    return update("PARTNER_REMOVED", account="2949482758682047", waba_info={"waba_id": account, "owner_business_id": "2329417887457253"}, **kwargs)


def state(world, wa):
    with tenant_tx(world.tenant_id) as session:
        alerts = session.scalars(select(Notification).where(Notification.resource_id == wa.id)).all()
        return session.get(Connection, wa.id), alerts, session.get(VaultSecret, wa.credential_ref)


def test_a_business_that_removes_gluons_is_disconnected_and_its_work_stops(world, wa):
    with tenant_tx(world.tenant_id) as session:
        work = Automation(id=new_id("aut"), tenant_id=world.tenant_id, name="Orders from WhatsApp", skill_id="multichannel_order_entry", skill_version="1.0.0",
                          status="active", mode="supervised", risk_tier="R2", config={"connections": {"whatsapp": wa.id}}, created_by=world.user_id)
        session.add(work)
    payload = removed()
    assert deliver(payload)["accepted"] == 1 and deliver(payload)["accepted"] == 0
    connection, [alert], secret = state(world, wa)
    assert connection.status == "disconnected" and connection.credential_ref is None and secret.destroyed_at is not None
    assert alert.kind == "connection_removed" and "paused" in alert.body
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Automation, work.id).status == "waiting_external"


@pytest.mark.parametrize("payload", [removed(account="123123"), removed(at=utcnow() - timedelta(days=30)), update("PARTNER_ADDED"), update("ACCOUNT_VIOLATION"),
                                     {**removed(), "entry": [{**removed()["entry"][0], "time": "soon"}]}], ids=["another account", "an old event", "added", "violation", "no time"])
def test_events_about_something_else_change_nothing(world, wa, payload):
    assert deliver(payload)["accepted"] == 0
    connection, alerts, _ = state(world, wa)
    assert connection.disconnected_at is None and connection.credential_ref and alerts == []


@pytest.mark.parametrize(("event", "extra", "title"), [
    ("DISABLED_UPDATE", {"ban_info": {"waba_ban_state": "DISABLE", "waba_ban_date": "December 26, 2026"}}, "turned off"),
    ("DISABLED_UPDATE", {"ban_info": {"waba_ban_state": "SCHEDULE_FOR_DISABLE"}}, "plans to turn off"),
    ("DISABLED_UPDATE", {"ban_info": {"waba_ban_state": "REINSTATE"}}, None),
    ("ACCOUNT_RESTRICTION", {"restriction_info": [{"restriction_type": "RESTRICTED_BIZ_INITIATED_MESSAGING"}]}, "limited")])
def test_a_blocked_account_is_told_and_stays_connected(world, wa, event, extra, title):
    deliver(update(event, **extra))
    connection, alerts, _ = state(world, wa)
    assert connection.disconnected_at is None and ([title in alert.title for alert in alerts] == [True] if title else alerts == [])


def test_one_of_several_accounts_removed_asks_the_owner_to_check(world, wa):
    with tenant_tx(world.tenant_id) as session:
        row = session.get(Connection, wa.id)
        row.metadata_json = {**row.metadata_json, "account_ids": ["777777", "888888"]}
    deliver(removed())
    connection, [alert], _ = state(world, wa)
    assert connection.disconnected_at is None and alert.kind == "connection_changed" and "one of several" in alert.body


def signed(body, secret=SECRET):
    payload = base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")
    return base64.urlsafe_b64encode(hmac.digest(secret.encode(), payload.encode(), hashlib.sha256)).decode().rstrip("=") + "." + payload


def test_a_deletion_request_gets_a_code_a_readable_page_and_leaves_no_id(wa):
    client = TestClient(app)
    person = "218471928374650"
    body = {"algorithm": "HMAC-SHA256", "issued_at": 1798270000, "expires": 1798280000, "user_id": person}
    first = client.post("/v1/webhooks/meta/data-deletion", data={"signed_request": signed(body)})
    assert first.status_code == 200 and set(first.json()) == {"url", "confirmation_code"}
    code = first.json()["confirmation_code"]
    assert code.isalnum() and first.json()["url"] == f"{get_settings().public_web_url.rstrip('/')}/data-deletion/{code}"
    assert client.post("/v1/webhooks/meta/data-deletion", data={"signed_request": signed(body)}).json() == first.json()
    assert client.get(f"/v1/data-deletion/{code}").json()["status"] == "completed"
    assert client.get("/v1/data-deletion/" + "0" * 24).status_code == 404 == client.get("/v1/data-deletion/anything").status_code
    with system_tx() as session:
        [row] = session.scalars(select(WebhookInbox).where(WebhookInbox.event_id == code)).all()
        assert person not in str({column.name: getattr(row, column.name) for column in WebhookInbox.__table__.columns})


@pytest.mark.parametrize("request_text", [
    signed({"algorithm": "HMAC-SHA256", "user_id": "1"}, "another-secret"), signed({"algorithm": "none", "user_id": "1"}), signed({"algorithm": "HMAC-SHA256"}),
    signed({"algorithm": "HMAC-SHA256", "user_id": "<b>"}), signed(["list"]), "no-dot", ".", "a.b", "é.é", ""])
def test_a_request_that_meta_did_not_sign_is_refused(wa, request_text):
    with pytest.raises(GluonsError) as error:
        data_deletion.receive(request_text)
    assert error.value.status == 403
