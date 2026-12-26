"""Audit findings: second-factor guessing, unauthenticated OAuth growth, urgent mail delivery."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from gluons import events, identity
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.core import GluonsError, utcnow
from gluons.db.models import IdentitySession, Notification, OAuthAuthorizationRequest, OAuthClient, User
from gluons.db.session import public_tx, system_tx, tenant_tx
from gluons.oauth import service as oauth
from helpers import PASSWORD, World, add_member, make_user
from test_api_foundation import signed_in_org
from test_assistant_oauth import REDIRECT, authorization
from test_core_identity import last_mail, token_in


def enrolled_user() -> tuple[str, str, str]:
    user_id, email = make_user()
    secret = identity.begin_mfa_enrollment(user_id)["secret"]
    identity.confirm_mfa_enrollment(user_id, pyotp.TOTP(secret).now())
    return user_id, email, secret


def sign_in(email: str):
    return identity.login(email, PASSWORD)


def wrong_code(secret: str) -> str:
    return "000000" if pyotp.TOTP(secret).now() != "000000" else "111111"


def test_second_factor_guessing_locks_the_codes_and_ends_the_session():
    user_id, email, secret = enrolled_user()
    issued = sign_in(email)
    for _ in range(identity.MAX_FAILED_LOGINS - 1):
        with pytest.raises(GluonsError, match="not valid"):
            identity.verify_mfa(issued.token, wrong_code(secret))
    with pytest.raises(GluonsError, match="not valid"):
        identity.verify_mfa(issued.token, wrong_code(secret))
    with public_tx() as session:
        assert session.execute(select(IdentitySession.revoked_at).where(IdentitySession.user_id == user_id)).scalar() is not None
    # The password still works, and gets nobody past the locked second step.
    again = sign_in(email)
    assert again.mfa_required
    with pytest.raises(GluonsError) as locked:
        identity.verify_mfa(again.token, pyotp.TOTP(secret).now())
    assert locked.value.code == "ACCOUNT_LOCKED"
    # Neither does a new password, or someone reading the mailbox could go on guessing codes.
    identity.request_password_reset(email)
    identity.reset_password(token_in(last_mail(email)), PASSWORD)
    with pytest.raises(GluonsError) as still:
        identity.verify_mfa(sign_in(email).token, pyotp.TOTP(secret).now())
    assert still.value.code == "ACCOUNT_LOCKED"


def test_password_guesses_do_not_lock_the_codes_of_someone_already_signed_in():
    user_id, email, secret = enrolled_user()
    issued = sign_in(email)
    for _ in range(identity.MAX_FAILED_LOGINS):
        with pytest.raises(GluonsError, match="incorrect"):
            identity.login(email, "not-the-password")
    with pytest.raises(GluonsError) as locked:
        sign_in(email)
    assert locked.value.code == "ACCOUNT_LOCKED"
    with public_tx() as session:
        session.get(User, user_id).mfa_last_step = None  # Enrolling used this time step.
    identity.verify_mfa(issued.token, pyotp.TOTP(secret).now())
    with public_tx() as session:
        assert session.get(User, user_id).locked_until is not None, "a correct code doesn't open the password again"


def test_signing_in_again_does_not_reset_the_second_factor_count():
    user_id, email, secret = enrolled_user()
    for _ in range(identity.MAX_FAILED_LOGINS - 1):
        issued = sign_in(email)
        with pytest.raises(GluonsError, match="not valid"):
            identity.verify_mfa(issued.token, wrong_code(secret))
    with public_tx() as session:
        assert session.get(User, user_id).failed_codes == identity.MAX_FAILED_LOGINS - 1


def test_a_correct_code_clears_the_count(monkeypatch):
    initial = identity.utcnow()
    monkeypatch.setattr(identity, "utcnow", lambda: initial)
    # Enroll with the frozen clock's code. A real-clock code taken just after a 30 second
    # boundary would consume the next step and make the later code look like a replay.
    user_id, email = make_user()
    secret = identity.begin_mfa_enrollment(user_id)["secret"]
    identity.confirm_mfa_enrollment(user_id, pyotp.TOTP(secret).at(initial))
    issued = sign_in(email)
    with pytest.raises(GluonsError):
        identity.verify_mfa(issued.token, wrong_code(secret))
    current = initial + timedelta(seconds=30)
    monkeypatch.setattr(identity, "utcnow", lambda: current)
    identity.verify_mfa(issued.token, pyotp.TOTP(secret).at(current))
    with public_tx() as session:
        assert session.get(User, user_id).failed_codes == 0


def test_abandoned_consent_and_registrations_are_purged_but_a_live_client_stays(world):
    client, pending = authorization(world)
    stale = oauth.register_client({"client_name": "Abandoned", "redirect_uris": [REDIRECT]})
    long_ago = utcnow() - timedelta(days=3)
    with public_tx() as session:
        session.execute(update(OAuthClient).where(OAuthClient.id == stale["client_id"]).values(created_at=long_ago))
        session.execute(update(OAuthAuthorizationRequest).where(OAuthAuthorizationRequest.id == pending["request_id"]).values(expires_at=long_ago))
    oauth.purge_stale()
    with public_tx() as session:
        assert session.get(OAuthClient, stale["client_id"]) is None
        assert session.get(OAuthAuthorizationRequest, pending["request_id"]) is None
        assert session.get(OAuthClient, client["client_id"]) is not None


def test_a_client_cannot_flood_pending_consent(world, monkeypatch):
    monkeypatch.setattr(oauth, "MAX_PENDING_PER_CLIENT", 2)
    client, _ = authorization(world)
    from test_assistant_oauth import CHALLENGE
    start = dict(client_id=client["client_id"], redirect_uri=REDIRECT, code_challenge=CHALLENGE, resource_uri=oauth.resource())
    oauth.begin_authorization(**start)
    with pytest.raises(oauth.OAuthError) as refused:
        oauth.begin_authorization(**start)
    assert refused.value.code == "temporarily_unavailable"


def mail_for(address: str) -> list[dict]:
    folder = Path(get_settings().mail_dir)
    messages = [json.loads(path.read_text(encoding="utf-8")) for path in folder.glob("*.json")]
    return [message for message in messages if message.get("to") == address]


def notify(world, severity: str = "action") -> str:
    with tenant_tx(world.tenant_id) as session:
        events.notify(session, world.tenant_id, kind="safety_escalation", title="Urgent: a person must respond now", severity=severity, link="/runs/run_1")
        session.flush()
    with tenant_tx(world.tenant_id) as session:
        return session.execute(select(Notification.id).order_by(Notification.created_at.desc()).limit(1)).scalar_one()


def owner_email(world) -> str:
    with public_tx() as session:
        return session.get(User, world.user_id).email


def deliver_backlog() -> None:
    """Other tests share this database and leave alerts of their own."""
    while events.deliver_urgent():
        pass


def test_urgent_notifications_reach_the_owner_once_and_info_stays_in_the_app(world):
    deliver_backlog()
    user_id, _ = make_user()
    add_member(world.tenant_id, user_id, "viewer")
    address = owner_email(world)
    notify(world)
    events.deliver_urgent()
    events.deliver_urgent()
    delivered = [m for m in mail_for(address) if "Urgent" in m["subject"]]
    assert len(delivered) == 1 and "/runs/run_1" in delivered[0]["body"]
    with public_tx() as session:
        viewer = session.get(User, user_id).email
    assert [m for m in mail_for(viewer) if "Urgent" in m["subject"]] == []
    other = World.create("Quiet Business")
    notify(other, "info")
    events.deliver_urgent()
    assert [m for m in mail_for(owner_email(other)) if "Urgent" in m["subject"]] == []


def test_alerts_nobody_can_receive_do_not_hold_back_another_business(world):
    deliver_backlog()
    unverified = World.create("Owner never confirmed the address")
    with public_tx() as session:
        session.get(User, unverified.user_id).email_verified_at = None
    for _ in range(3):
        notify(unverified)
    notify(world)
    assert events.deliver_urgent(limit=1) == 1
    assert len([m for m in mail_for(owner_email(world)) if "Urgent" in m["subject"]]) == 1
    with public_tx() as session:
        session.get(User, unverified.user_id).email_verified_at = utcnow()
    assert events.deliver_urgent() == 3  # They wait, and go out once somebody can receive them.


def test_one_business_with_many_alerts_does_not_delay_the_others(world):
    deliver_backlog()
    busy = World.create("Busy Business")
    for _ in range(5):
        notify(busy)
    notify(world)
    assert events.deliver_urgent(limit=2) == 2
    assert len([m for m in mail_for(owner_email(world)) if "Urgent" in m["subject"]]) == 1
    deliver_backlog()


def test_a_failed_send_stays_pending_and_later_rows_are_not_lost(world, monkeypatch):
    deliver_backlog()
    notification_id = notify(world)
    monkeypatch.setattr(events.mail, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("smtp down")))
    with pytest.raises(OSError):
        events.deliver_urgent()
    with system_tx() as session:
        assert session.get(Notification, notification_id).delivered_at is None
    monkeypatch.undo()
    assert events.deliver_urgent() >= 1


def test_pilot_notifications_reach_approved_owners_with_an_excluded_backlog(world, monkeypatch):
    deliver_backlog()
    blocked_id = notify(world)
    pilot = World.create("Staging mail pilot")
    pilot_id = notify(pilot)
    pilot_email = owner_email(pilot)
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", pilot_email)
    assert events.deliver_urgent(limit=1) == 1
    assert [m for m in mail_for(owner_email(world)) if "Urgent" in m["subject"]] == []
    assert len([m for m in mail_for(pilot_email) if "Urgent" in m["subject"]]) == 1
    with system_tx() as session:
        assert session.get(Notification, blocked_id).delivered_at is None
        assert session.get(Notification, pilot_id).delivered_at is not None


def test_message_and_order_lists_are_tenant_scoped_and_label_untrusted_text(world, erp):
    client = TestClient(create_app())
    assert client.get("/v1/messages").status_code == 401
    headers = signed_in_org(client, world)
    response = client.get("/v1/messages", headers=headers)
    assert response.status_code == 200 and response.json()["trust"] == "untrusted_customer_input"
    assert client.get("/v1/orders", headers=headers).json() == {"orders": []}
