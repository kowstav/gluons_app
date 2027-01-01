"""Alerts to the iPhone, iPad and Mac app. Apple is a provider double here: these tests prove who is
sent what and how Gluons reacts to an answer, not that Apple delivers anything."""
from __future__ import annotations

import json
from datetime import timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import ProgrammingError

from gluons import account, events, identity, push
from gluons.api.app import app
from gluons.config import Settings, get_settings, validate_for_environment
from gluons.core import new_id, utcnow
from gluons.db.models import AppDevice, IdentitySession, Membership, Notification
from gluons.db.session import system_tx, tenant_tx, user_tx
from helpers import PASSWORD, World, add_member, make_user


@pytest.fixture(autouse=True)
def push_on(monkeypatch, tmp_path):
    monkeypatch.setenv("GLUONS_PUSH_TRANSPORT", "file")
    monkeypatch.setenv("GLUONS_PUSH_DIR", str(tmp_path / "push"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def view_of(email: str) -> identity.SessionView:
    return identity.resolve_session(identity.login(email, PASSWORD, ip="203.0.113.9", user_agent="Gluons iOS").token)


def device(email: str, token: str | None = None, environment: str = "production") -> tuple[identity.SessionView, str]:
    view, token = view_of(email), token or (new_id("t").encode().hex() * 2)[:64]
    push.register(view, push.Registration(token=token, platform="ios", environment=environment, app_version="1.0 (1)"))
    return view, token


def alert(world, *, severity: str = "action", title: str = "Order needs your decision", **details) -> str:
    with tenant_tx(world.tenant_id) as session:
        events.notify(session, world.tenant_id, kind=details.pop("kind", "safety_escalation"), title=title, severity=severity,
                      body="Harbor Bistro wrote: two cases please", link=details.pop("link", "/approvals/apr_1"), **details)
        session.flush()
        return session.scalars(select(Notification.id).order_by(Notification.created_at.desc()).limit(1)).one()


class Phone:
    """Collects what would have gone to Apple."""

    def __init__(self, *tokens: str) -> None:
        self.tokens, self.alerts = set(tokens), []

    def __call__(self, item: push.Alert) -> None:
        if item.token in self.tokens:
            self.alerts.append(item)


def test_the_owners_device_hears_about_urgent_work_once(world):
    _, token = device(world.email)
    phone = Phone(token)
    note = alert(world)
    alert(world, severity="info")
    push.deliver(send=phone)
    push.deliver(send=phone)
    assert [item.notification_id for item in phone.alerts] == [note]
    sent = phone.alerts[0].payload
    assert sent["aps"]["alert"] == {"title": "Acme Foods", "body": "Order needs your decision"}
    assert sent["gluons"] == {"organization_id": world.tenant_id, "notification_id": note, "link": "/approvals/apr_1"}
    assert "Harbor Bistro" not in json.dumps(sent)  # The body may quote a customer, so it stays in Gluons.


def test_each_signed_in_device_hears_it_and_other_people_do_not(world):
    _, first = device(world.email)
    _, second = device(world.email)
    viewer_id, viewer = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    _, viewers = device(viewer)
    stranger = World.create("Another Business")
    _, strangers = device(stranger.email)
    phone = Phone(first, second, viewers, strangers)
    alert(world)
    push.deliver(send=phone)
    assert {item.token for item in phone.alerts} == {first, second}


def test_signing_out_ending_a_session_or_leaving_stops_alerts_at_once(world):
    signed_out, first = device(world.email)
    ended, second = device(world.email)
    partner_id, partner = make_user()
    add_member(world.tenant_id, partner_id, "owner")
    _, third = device(partner)
    alert(world)
    identity.revoke_session(world.user_id, signed_out.session_id)
    push.unregister(ended)
    with tenant_tx(world.tenant_id, partner_id) as session:
        session.execute(update(Membership).where(Membership.user_id == partner_id).values(removed_at=utcnow()))
    phone = Phone(first, second, third)
    push.deliver(send=phone)
    assert phone.alerts == []


def test_a_timed_out_sign_in_is_told_something_waits_and_not_what(world):
    view, token = device(world.email)
    with system_tx() as session:
        session.execute(update(IdentitySession).where(IdentitySession.id == view.session_id).values(expires_at=utcnow() - timedelta(minutes=1)))
    alert(world, title="Refund for Harbor Bistro")
    phone = Phone(token)
    push.deliver(send=phone)
    assert phone.alerts[0].payload["aps"]["alert"] == {"title": "Gluons", "body": push.SIGNED_OUT_TEXT}
    assert "Harbor" not in json.dumps(phone.alerts[0].payload) and "Acme" not in json.dumps(phone.alerts[0].payload)


def test_a_device_passed_to_someone_else_only_hears_the_new_persons_alerts(world):
    shared = "ab" * 32
    device(world.email, shared)
    other = World.create("Second Owner Ltd")
    device(other.email, shared)
    phone = Phone(shared)
    alert(world, title="For the first owner")
    alert(other, title="For the second owner")
    push.deliver(send=phone)
    assert [item.payload["aps"]["alert"]["body"] for item in phone.alerts] == ["For the second owner"]
    assert push.purge_replaced() >= 1
    with system_tx() as session:
        assert session.scalars(select(AppDevice.user_id).where(AppDevice.push_token == shared)).all() == [other.user_id]


def test_acknowledged_old_future_and_grouped_alerts_stay_quiet(world):
    note = alert(world, title="Before the phone was added")
    _, token = device(world.email)
    done, later, old = alert(world), alert(world, deliver_after=utcnow() + timedelta(hours=2)), alert(world)
    with tenant_tx(world.tenant_id) as session:
        session.get(Notification, done).acknowledged_at = utcnow()
        session.get(Notification, old).created_at = utcnow() - timedelta(days=2)
    grouped = alert(world, deliver_after=events.IN_FEED_ONLY)
    trial = alert(world, kind=events.TRIAL_SAFETY_ALERT)
    phone = Phone(token)
    push.deliver(send=phone)
    assert not {item.notification_id for item in phone.alerts} & {note, done, later, old, grouped, trial}
    with tenant_tx(world.tenant_id) as session:
        session.get(Notification, later).deliver_after = utcnow() - timedelta(minutes=1)
    push.deliver(send=phone)
    assert [item.notification_id for item in phone.alerts] == [later]


def test_an_alert_for_a_role_reaches_the_owner_only_after_its_deadline(world):
    operator_id, operator = make_user()
    add_member(world.tenant_id, operator_id, "operator")
    _, theirs = device(operator)
    _, owners = device(world.email)
    note = alert(world, recipient_role="operator", escalate_after=utcnow() + timedelta(minutes=30))
    phone = Phone(theirs, owners)
    push.deliver(send=phone)
    assert [item.token for item in phone.alerts] == [theirs]
    with tenant_tx(world.tenant_id) as session:
        session.get(Notification, note).escalate_after = utcnow() - timedelta(seconds=1)
    push.deliver(send=phone)
    assert [item.token for item in phone.alerts] == [theirs, owners]


def test_a_failed_send_is_tried_again_and_does_not_repeat_the_ones_that_worked(world):
    _, good = device(world.email)
    _, bad = device(world.email)
    alert(world)
    seen: list[str] = []

    def flaky(item: push.Alert) -> None:
        if item.token == bad and bad not in seen:
            seen.append(bad)
            raise httpx.ConnectError("no route")
        if item.token in (good, bad):
            seen.append(item.token)

    with pytest.raises(httpx.ConnectError):
        push.deliver(send=flaky)
    push.deliver(send=flaky)
    push.deliver(send=flaky)
    assert sorted(seen) == sorted([good, bad, bad])


# --- What goes to Apple, against a provider double ---------------------------------------------------

@pytest.fixture
def apple(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    for name, value in {"PUSH_TRANSPORT": "apns", "APPLE_TEAM_ID": "TEAM123456", "APPLE_BUNDLE_ID": "app.example.gluons",
                        "APNS_KEY_ID": "KEY1234567", "APNS_PRIVATE_KEY": pem.replace("\n", "\\n")}.items():
        monkeypatch.setenv(f"GLUONS_{name}", value)
    get_settings.cache_clear()
    monkeypatch.setattr(push, "_provider_token", None)
    calls: list[httpx.Request] = []
    answer = {"status": 200, "body": {}}

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(answer["status"], json=answer["body"])

    real, options = httpx.Client, {}

    def client(**kwargs):
        options.update(kwargs)
        return real(transport=httpx.MockTransport(handle), timeout=kwargs["timeout"])

    monkeypatch.setattr(push.httpx, "Client", client)
    return calls, answer, key.public_key(), options


def drain(token: str, calls: list[httpx.Request]) -> list[httpx.Request]:
    try:
        push.deliver()
    except push.PushRefused:
        pass
    return [call for call in calls if call.url.path.endswith(token)]


def test_the_request_apple_receives(world, apple):
    calls, _, public_key, options = apple
    _, token = device(world.email, environment="sandbox")
    note = alert(world)
    [call] = drain(token, calls)
    assert options["http2"] is True
    assert str(call.url) == f"https://api.sandbox.push.apple.com/3/device/{token}"
    assert call.headers["apns-topic"] == "app.example.gluons" and call.headers["apns-push-type"] == "alert"
    assert call.headers["apns-collapse-id"] == note
    signed = call.headers["authorization"].removeprefix("bearer ")
    assert jwt.get_unverified_header(signed)["kid"] == "KEY1234567"
    assert jwt.decode(signed, public_key, algorithms=["ES256"])["iss"] == "TEAM123456"
    assert len(call.content) < 4096


@pytest.mark.parametrize(("status", "reason", "kept"), [
    (410, "Unregistered", False), (400, "BadDeviceToken", False),
    # Gluons' own mistake. Removing every device over it would silence everyone.
    (403, "InvalidProviderToken", True), (400, "DeviceTokenNotForTopic", True), (429, "TooManyRequests", True), (503, "Shutdown", True)])
def test_only_a_device_apple_calls_gone_is_removed(world, apple, status, reason, kept):
    calls, answer, _, _ = apple
    view, token = device(world.email)
    alert(world)
    answer.update(status=status, body={"reason": reason})
    assert len(drain(token, calls)) == 1
    with user_tx(world.user_id) as session:
        assert (session.scalar(select(AppDevice.id).where(AppDevice.session_id == view.session_id)) is not None) is kept
    answer.update(status=200, body={})
    assert len(drain(token, calls)) == (2 if kept else 1)


def test_the_apple_key_is_signed_with_once_per_batch_and_never_logged(world, apple, caplog):
    calls, answer, _, _ = apple
    _, token = device(world.email)
    alert(world)
    alert(world)
    answer.update(status=503, body={"reason": "Shutdown"})
    requests = drain(token, calls)
    assert len(requests) == 2 and len({call.headers["authorization"] for call in requests}) == 1
    assert token not in caplog.text and "PRIVATE KEY" not in caplog.text


def test_a_refusal_is_logged_with_apples_code_and_a_network_error_without_the_address(world, apple, caplog):
    calls, answer, _, _ = apple
    _, token = device(world.email)
    alert(world)
    answer.update(status=403, body={"reason": "InvalidProviderToken"})
    drain(token, calls)

    def unreachable(waiting: push.Alert) -> None:
        raise httpx.ConnectError(f"no route to /3/device/{waiting.token}")

    with pytest.raises(httpx.ConnectError):
        push.deliver(send=unreachable)
    reasons = [record.reason for record in caplog.records if record.getMessage() == "alerts not pushed"]
    assert reasons == ["Apple refused an alert: 403 InvalidProviderToken", "ConnectError"]


# --- The routes and the table ------------------------------------------------------------------------

BODY = {"token": "cd" * 32, "platform": "macos", "environment": "production", "app_version": "1.0 (7)"}


def signed_in_client(email: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(app)
    return client, {"X-CSRF-Token": client.post("/v1/auth/login", json={"email": email, "password": PASSWORD}).json()["csrf_token"]}


def test_a_device_is_registered_refreshed_and_removed_through_the_api(world):
    client, headers = signed_in_client(world.email)
    assert client.get("/v1/auth/device").json() == {"available": True, "registered": False}
    assert client.put("/v1/auth/device", json=BODY).status_code == 403  # No CSRF header.
    assert client.put("/v1/auth/device", json=BODY, headers=headers).json() == {"available": True, "registered": True}
    assert client.put("/v1/auth/device", json={**BODY, "token": "ef" * 32}, headers=headers).status_code == 200
    with user_tx(world.user_id) as session:
        assert session.scalars(select(AppDevice.push_token)).all() == ["ef" * 32]
    assert client.delete("/v1/auth/device", headers=headers).json()["registered"] is False
    assert TestClient(app).get("/v1/auth/device").status_code == 401


@pytest.mark.parametrize("change", [{"token": "xyz"}, {"token": "ab" * 8}, {"token": "../../3/device/" + "a" * 60}, {"platform": "android"},
                                    {"environment": "local"}, {"app_version": "1\r\nX: y"}, {"user_id": "usr_1"}])
def test_a_malformed_registration_is_refused(world, change):
    client, headers = signed_in_client(world.email)
    assert client.put("/v1/auth/device", json={**BODY, **change}, headers=headers).status_code == 422


def test_a_server_without_push_says_so(world, monkeypatch):
    monkeypatch.setenv("GLUONS_PUSH_TRANSPORT", "off")
    get_settings.cache_clear()
    client, headers = signed_in_client(world.email)
    assert client.get("/v1/auth/device").json()["available"] is False
    assert client.put("/v1/auth/device", json=BODY, headers=headers).json()["error"]["code"] == "PUSH_UNAVAILABLE"
    assert push.deliver() == 0


def test_one_person_cannot_read_or_remove_another_persons_device(world):
    device(world.email)
    other = World.create("Nosy Ltd")
    with user_tx(other.user_id) as session:
        assert session.scalars(select(AppDevice)).all() == []
    with pytest.raises(ProgrammingError), system_tx() as session:
        session.execute(text("update app_devices set push_token = 'x'"))  # The worker can read and remove, never rewrite.


def test_closing_an_account_exports_then_erases_its_devices(world):
    partner_id, partner = make_user()
    add_member(world.tenant_id, partner_id, "viewer")
    view, token = device(partner)
    exported = account.export(view)
    assert [row["platform"] for row in exported["app_devices"]] == ["ios"] and token not in json.dumps(exported)
    account.close(view, confirm_email=partner)
    with system_tx() as session:
        assert session.scalars(select(AppDevice.id).where(AppDevice.user_id == partner_id)).all() == []


def test_a_hosted_server_refuses_half_configured_push():
    hosted = {"env": "production", "kms_key_name": "k", "signing_key_b64": "x", "mail_transport": "smtp",
              "public_api_url": "https://a.example", "public_web_url": "https://b.example"}
    validate_for_environment(Settings(**hosted, push_transport="off"))
    with pytest.raises(RuntimeError, match="GLUONS_PUSH_TRANSPORT"):
        validate_for_environment(Settings(**hosted, push_transport="file"))
    with pytest.raises(RuntimeError, match="GLUONS_APNS_KEY_ID"):
        validate_for_environment(Settings(**hosted, push_transport="apns", apple_team_id="T", apple_bundle_id="b"))
    # The other services start without the key, because only the worker is given it.
    validate_for_environment(Settings(**hosted, push_transport="apns", apple_team_id="T", apple_bundle_id="b", apns_key_id="k"))


def test_a_worker_without_the_apple_key_says_so_instead_of_dropping_alerts(monkeypatch):
    for name, value in {"PUSH_TRANSPORT": "apns", "APPLE_TEAM_ID": "TEAM123456", "APPLE_BUNDLE_ID": "app.example.gluons", "APNS_KEY_ID": "KEY1234567"}.items():
        monkeypatch.setenv(f"GLUONS_{name}", value)
    monkeypatch.delenv("GLUONS_APNS_PRIVATE_KEY", raising=False)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="GLUONS_APNS_PRIVATE_KEY"):
        push.deliver()
