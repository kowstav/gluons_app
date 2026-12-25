"""Changing, renewing and recovering an authenticator through the real API and PostgreSQL."""
from __future__ import annotations

import json
import re
from datetime import timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from gluons import identity, mail, second_factor
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.core import utcnow
from gluons.db.models import IdentitySession, User, UserToken
from gluons.db.session import public_tx
from helpers import PASSWORD
from test_core_identity import last_mail

ROOT = "/v1/auth/mfa"


class Browser:
    """One browser with a session, its CSRF token and the owner's authenticator app."""

    def __init__(self, email: str, method: str = "email_code") -> None:
        self.client, self.email = TestClient(create_app()), email
        issued = identity.login(email, PASSWORD)
        with public_tx() as session:
            session.get(IdentitySession, issued.session_id).authentication_method = method
        self.session_id = issued.session_id
        self.client.cookies.set(get_settings().session_cookie_name, issued.token)
        self.headers = {"X-CSRF-Token": issued.csrf_token}

    def post(self, path: str, **body):
        return self.client.post(f"{ROOT}{path}", headers=self.headers, json=body)

    def status(self) -> dict:
        return self.client.get(ROOT).json()

    def pending(self) -> bool:
        return self.client.get("/v1/auth/session").json()["mfa_pending"]

    def age(self, **delta) -> None:
        with public_tx() as session:
            row = session.get(IdentitySession, self.session_id)
            row.created_at = utcnow() - timedelta(**delta)
            row.mfa_verified_at = row.created_at if row.mfa_verified_at else None


@pytest.fixture
def clock(monkeypatch):
    """Authenticator codes are single use per 30 seconds, so tests step the clock forward for each one."""
    class Clock:
        now = utcnow()

        def code(self, secret: str) -> str:
            Clock.now += timedelta(seconds=30)
            return pyotp.TOTP(secret).at(Clock.now)

    clock = Clock()
    monkeypatch.setattr(identity, "utcnow", lambda: Clock.now)
    monkeypatch.setattr(second_factor, "utcnow", lambda: Clock.now)
    return clock


def enroll(world, clock) -> tuple[Browser, str, list[str]]:
    browser = Browser(world.email)
    secret = browser.post("/enroll").json()["secret"]
    confirmed = browser.post("/confirm", code=clock.code(secret))
    assert confirmed.status_code == 200, confirmed.text
    return browser, secret, confirmed.json()["recovery_codes"]


def error(response) -> str:
    return response.json()["error"]["code"]


def recovery_link(email: str) -> str:
    return re.search(r"token=([\w-]+)", last_mail(email)["body"]).group(1)


def finish_wait(world) -> None:
    with public_tx() as session:
        session.execute(update(UserToken).where(UserToken.user_id == world.user_id, UserToken.kind == identity.RECOVERY_KIND)
                        .values(expires_at=UserToken.expires_at - second_factor.RECOVERY_WAIT))


def test_an_old_session_cannot_start_enrollment(world):
    browser = Browser(world.email)
    browser.age(hours=2)
    assert error(browser.post("/enroll")) == "SIGN_IN_AGAIN"
    with public_tx() as session:
        assert session.get(User, world.user_id).mfa_secret_ref is None


def test_recovery_codes_are_renewed_only_with_a_code_and_old_ones_stop(world, clock):
    browser, secret, old = enroll(world, clock)
    assert "is on" in last_mail(world.email)["subject"]
    assert browser.status()["recovery_codes_left"] == 8
    assert error(browser.post("/recovery-codes", code="000000")) == "AUTH_FAILED"
    fresh = browser.post("/recovery-codes", code=clock.code(secret)).json()["recovery_codes"]
    assert len(fresh) == 8 and not set(fresh) & set(old)
    second = Browser(world.email)
    assert error(second.post("/verify", code=old[0])) == "AUTH_FAILED"
    assert second.post("/verify", code=fresh[0].lower()).status_code == 200
    assert second.status()["recovery_codes_left"] == 7


def test_wrong_codes_count_towards_the_lockout_everywhere(world, clock):
    browser, secret, _ = enroll(world, clock)
    for path in ("/recovery-codes", "/turn-off", "/replace") * 3:
        browser.post(path, code="000000")
    assert error(browser.post("/turn-off", code=clock.code(secret))) == "ACCOUNT_LOCKED"


def test_replacing_keeps_the_old_authenticator_until_the_new_one_answers(world, clock):
    browser, old_secret, _ = enroll(world, clock)
    other = Browser(world.email)
    assert other.post("/verify", code=clock.code(old_secret)).status_code == 200
    started = browser.post("/replace", code=clock.code(old_secret)).json()
    assert started["secret"] != old_secret
    # Walking away here changes nothing.
    third = Browser(world.email)
    assert third.post("/verify", code=clock.code(old_secret)).status_code == 200
    assert error(browser.post("/replace/confirm", ticket=started["ticket"], code="000000")) == "AUTH_FAILED"
    done = browser.post("/replace/confirm", ticket=started["ticket"], code=clock.code(started["secret"]))
    assert done.status_code == 200 and len(done.json()["recovery_codes"]) == 8
    assert browser.pending() is False and other.pending() is True
    assert error(other.post("/verify", code=clock.code(old_secret))) == "AUTH_FAILED"
    assert other.post("/verify", code=clock.code(started["secret"])).status_code == 200
    # The ticket is spent, and it never worked in another session.
    again = {"ticket": started["ticket"], "code": clock.code(started["secret"])}
    assert error(browser.post("/replace/confirm", **again)) == "REPLACEMENT_EXPIRED"
    assert error(other.post("/replace/confirm", **again)) == "REPLACEMENT_EXPIRED"


def test_turning_off_needs_proof_and_signs_other_browsers_out(world, clock):
    browser, secret, _ = enroll(world, clock)
    other = Browser(world.email)
    assert error(browser.post("/turn-off")) == "PROOF_REQUIRED"
    # Someone holding only the password is still at the second step.
    assert error(other.post("/turn-off", code=clock.code(secret))) == "AUTH_REQUIRED"
    assert browser.post("/turn-off", code=clock.code(secret)).json() == {"enabled": False}
    assert browser.pending() is False and browser.status()["enabled"] is False
    assert other.client.get("/v1/auth/session").status_code == 401
    assert "turned off" in last_mail(world.email)["subject"]


def test_an_owner_who_must_have_a_factor_cannot_turn_off_the_only_one(world, clock, monkeypatch):
    browser, secret, _ = enroll(world, clock)
    monkeypatch.setattr(get_settings(), "mfa_required_for_owners", True)
    refused = browser.post("/turn-off", code=clock.code(secret))
    assert refused.status_code == 409 and "passkey first" in refused.json()["error"]["message"]
    assert browser.status()["enabled"] is True


def test_a_recent_passkey_sign_in_replaces_a_lost_authenticator(world, clock):
    enroll(world, clock)
    passkey = Browser(world.email, method="passkey")
    assert passkey.pending() is True and passkey.status()["passkey_can_reset"] is True
    assert passkey.post("/turn-off").status_code == 200
    assert passkey.pending() is False
    enroll(world, clock)
    stale = Browser(world.email, method="passkey")
    stale.age(minutes=11)
    assert stale.status()["passkey_can_reset"] is False
    assert error(stale.post("/turn-off")) == "PROOF_REQUIRED"


def test_mailbox_recovery_waits_warns_and_then_lets_the_owner_in(world, clock):
    enroll(world, clock)
    assert error(Browser(world.email, method="legacy").post("/recovery")) == "EMAIL_REAUTH_REQUIRED"
    browser = Browser(world.email)
    started = browser.post("/recovery")
    assert started.status_code == 202 and started.json()["ready"] is False
    message = last_mail(world.email)
    assert "stop-recovery?token=" in message["body"]
    # Asking again neither restarts the wait nor sends a second link.
    assert browser.post("/recovery").json()["ready_at"] == started.json()["ready_at"]
    assert last_mail(world.email) == message
    assert error(browser.post("/recovery/finish")) == "RECOVERY_WAITING"
    assert browser.pending() is True

    finish_wait(world)
    late = Browser(world.email, method="legacy")
    assert error(late.post("/recovery/finish")) == "EMAIL_REAUTH_REQUIRED"
    fresh = Browser(world.email)
    assert fresh.status()["recovery"]["ready"] is True
    assert fresh.post("/recovery/finish").status_code == 200
    assert fresh.pending() is False and browser.client.get("/v1/auth/session").status_code == 401
    assert "finished" in last_mail(world.email)["subject"]
    assert error(fresh.post("/recovery/finish")) == "CONFLICT"


def test_the_message_link_stops_recovery_without_signing_in(world, clock):
    enroll(world, clock)
    browser = Browser(world.email)
    browser.post("/recovery")
    token = recovery_link(world.email)
    outside = TestClient(create_app())
    assert outside.post(f"{ROOT}/recovery/stop", json={"token": token}).json() == {"status": "stopped"}
    assert outside.post(f"{ROOT}/recovery/stop", json={"token": token}).json() == {"status": "already_closed"}
    assert outside.post(f"{ROOT}/recovery/stop", json={"token": "x" * 43}).status_code == 400
    finish_wait(world)
    assert error(Browser(world.email).post("/recovery/finish")) == "CONFLICT"
    # The link is not a sign-in or reset link of any other kind.
    assert outside.post("/v1/auth/password-reset/confirm", json={"token": token, "new_password": PASSWORD}).status_code == 400


def test_using_the_authenticator_stops_recovery(world, clock):
    signed_in, secret, _ = enroll(world, clock)
    Browser(world.email).post("/recovery")
    assert signed_in.status()["recovery"] is not None
    assert signed_in.client.delete(f"{ROOT}/recovery", headers=signed_in.headers).status_code == 200
    assert signed_in.status()["recovery"] is None
    waiting = Browser(world.email)
    waiting.post("/recovery")
    assert error(waiting.client.delete(f"{ROOT}/recovery", headers=waiting.headers)) == "AUTH_REQUIRED"
    assert waiting.post("/verify", code=clock.code(secret)).status_code == 200
    assert waiting.status()["recovery"] is None


def test_recovery_never_starts_when_the_warning_cannot_be_sent(world, clock, monkeypatch):
    enroll(world, clock)
    browser = Browser(world.email)

    def down(*_args):
        raise OSError("mail is down")

    monkeypatch.setattr(mail, "send", down)
    assert error(browser.post("/recovery")) == "EMAIL_DELIVERY_UNAVAILABLE"
    assert browser.status()["recovery"] is None


def test_a_request_for_an_earlier_authenticator_does_not_remove_a_new_one(world, clock):
    enroll(world, clock)
    browser = Browser(world.email)
    browser.post("/recovery")
    finish_wait(world)
    with public_tx() as session:
        session.get(User, world.user_id).mfa_enabled_at = utcnow() + timedelta(minutes=5)
    assert error(browser.post("/recovery/finish")) == "CONFLICT"


def test_password_guesses_by_a_stranger_do_not_keep_the_owner_out(world):
    from test_email_sign_in import ROOT as CODES
    from test_email_sign_in import new_challenge

    for _ in range(identity.MAX_FAILED_LOGINS):
        with pytest.raises(identity.GluonsError):
            identity.login(world.email, "not-the-password")
    with pytest.raises(identity.GluonsError) as locked:
        identity.login(world.email, PASSWORD)
    assert locked.value.code == "ACCOUNT_LOCKED"
    client = TestClient(create_app())
    assert client.post(f"{CODES}/verify", json=new_challenge(client, world.email)).json()["status"] == "signed_in"


def test_the_secret_never_appears_in_status_or_in_the_ticket(world, clock):
    browser, secret, _ = enroll(world, clock)
    started = browser.post("/replace", code=clock.code(secret)).json()
    assert secret not in json.dumps(browser.status()) and started["secret"] not in started["ticket"]
    with public_tx() as session:
        stored = session.scalar(select(User).where(User.id == world.user_id)).mfa_secret_ref
    assert started["secret"] not in stored
