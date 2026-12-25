"""Regressions found in the December 10 production-readiness audit."""
from __future__ import annotations

import base64
import secrets
from datetime import timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from gluons import identity
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.core import GluonsError, new_id
from gluons.db.models import IdentitySession, Membership, Organization
from gluons.db.session import public_tx, system_tx, tenant_tx
from helpers import PASSWORD, World, add_member, make_user


@pytest.fixture
def client(database):
    return TestClient(create_app())


def _signed_in(client: TestClient, email: str, tenant_id: str) -> dict[str, str]:
    response = client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    headers = {"X-CSRF-Token": response.json()["csrf_token"]}
    assert client.post(f"/v1/organizations/{tenant_id}/select", headers=headers).status_code == 200
    return headers


def _membership(tenant_id: str, user_id: str) -> Membership:
    with system_tx() as session:
        return session.execute(select(Membership).where(Membership.tenant_id == tenant_id,
                                                        Membership.user_id == user_id)).scalar_one()


def test_every_database_session_reads_timestamps_in_utc(world):
    """The server's local zone must not change how the same instant is serialised."""
    for scope in (public_tx(), system_tx(), tenant_tx(world.tenant_id, world.user_id)):
        with scope as session:
            assert session.execute(text("show timezone")).scalar_one() == "UTC"
            assert session.execute(text("select now()")).scalar_one().utcoffset() == timedelta(0)


def test_a_membership_in_another_business_is_not_found_rather_than_a_server_error(world):
    """The memberships policy shows the caller's own rows elsewhere; ids must still be tenant-bound."""
    other = World.create("Elsewhere")
    add_member(other.tenant_id, world.user_id, "viewer")
    foreign = _membership(other.tenant_id, world.user_id)
    with pytest.raises(GluonsError, match="Member not found"):
        identity.change_member_role(world.owner, foreign.id, "owner")
    with pytest.raises(GluonsError, match="Member not found"):
        identity.remove_member(world.owner, foreign.id)
    assert _membership(other.tenant_id, world.user_id).role == "viewer"
    assert _membership(other.tenant_id, world.user_id).removed_at is None


def test_only_an_owner_grants_or_withdraws_approval_authority(world):
    admin_id, _ = make_user()
    admin = add_member(world.tenant_id, admin_id, "admin")
    with pytest.raises(GluonsError, match="approval authority"):
        identity.invite_member(admin, f"{new_id('u')}@example.com", "approver")
    viewer_id, _ = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    viewer = _membership(world.tenant_id, viewer_id)
    with pytest.raises(GluonsError, match="approval authority"):
        identity.change_member_role(admin, viewer.id, "approver")
    with pytest.raises(GluonsError, match="approval authority"):
        identity.change_member_role(admin, _membership(world.tenant_id, admin_id).id, "approver")
    approver_id, _ = make_user()
    add_member(world.tenant_id, approver_id, "approver")
    approver = _membership(world.tenant_id, approver_id)
    with pytest.raises(GluonsError, match="approval authority"):
        identity.change_member_role(admin, approver.id, "viewer")
    with pytest.raises(GluonsError, match="approval authority"):
        identity.remove_member(admin, approver.id)
    # Technical administration stays with the admin.
    identity.change_member_role(admin, viewer.id, "operator")
    identity.invite_member(admin, f"{new_id('u')}@example.com", "viewer")
    # The owner keeps full control.
    identity.change_member_role(world.owner, viewer.id, "approver")
    identity.remove_member(world.owner, approver.id)


def test_unknown_roles_are_validation_errors(client, world):
    headers = _signed_in(client, world.email, world.tenant_id)
    response = client.post("/v1/organizations/current/invitations", headers=headers,
                           json={"email": f"{new_id('u')}@example.com", "role": "superuser"})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"
    member = _membership(world.tenant_id, world.user_id)
    response = client.patch(f"/v1/organizations/current/members/{member.id}", headers=headers, json={"role": "root"})
    assert response.status_code == 422, response.text


def test_country_codes_are_stored_in_upper_case(client, world):
    headers = _signed_in(client, world.email, world.tenant_id)
    created = client.post("/v1/organizations", headers=headers, json={"name": "Lowercase Traders", "country": "in"})
    assert created.status_code == 201, created.text
    with system_tx() as session:
        assert session.get(Organization, created.json()["id"]).country == "IN"
    assert client.post("/v1/organizations", headers=headers, json={"name": "Bad", "country": "i1"}).status_code == 422


def test_organization_updates_reject_values_the_rest_of_gluons_cannot_use(client, world):
    headers = _signed_in(client, world.email, world.tenant_id)
    for body in ({"timezone": "Mars/Olympus"}, {"timezone": None}, {"business_facts": None}, {"country": "USA"}):
        response = client.patch("/v1/organizations/current", headers=headers, json=body)
        assert response.status_code == 422, (body, response.text)
    response = client.patch("/v1/organizations/current", headers=headers, json={"timezone": "Asia/Kolkata", "country": "us"})
    assert response.status_code == 200, response.text
    current = client.get("/v1/organizations/current", headers=headers).json()
    assert (current["timezone"], current["country"]) == ("Asia/Kolkata", "US")


def test_owner_second_factor_setting_is_enforced_when_on(client, world, monkeypatch):
    """GLUONS_MFA_REQUIRED_FOR_OWNERS was documented in .env.example but nothing read it."""
    monkeypatch.setattr(get_settings(), "mfa_required_for_owners", True)
    headers = _signed_in(client, world.email, world.tenant_id)
    blocked = client.get("/v1/organizations/current", headers=headers)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "SECOND_FACTOR_REQUIRED"
    session = client.get("/v1/auth/session").json()
    assert (session["second_factor"], session["owner_second_factor_required"]) == (False, True)
    # Enrollment is still reachable, and confirming it satisfies the requirement for this session.
    secret = client.post("/v1/auth/mfa/enroll", headers=headers).json()["secret"]
    confirmed = client.post("/v1/auth/mfa/confirm", headers=headers, json={"code": pyotp.TOTP(secret).now()})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/v1/organizations/current", headers=headers).status_code == 200
    assert client.get("/v1/auth/session").json()["second_factor"] is True


def test_owner_second_factor_accepts_a_passkey_session_and_spares_other_roles(client, world, monkeypatch):
    monkeypatch.setattr(get_settings(), "mfa_required_for_owners", True)
    viewer_id, viewer_email = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    viewer = TestClient(create_app())
    assert viewer.get("/v1/organizations/current", headers=_signed_in(viewer, viewer_email, world.tenant_id)).status_code == 200
    headers = _signed_in(client, world.email, world.tenant_id)
    assert client.get("/v1/organizations/current", headers=headers).status_code == 403
    with public_tx() as session:
        session.execute(update(IdentitySession).where(IdentitySession.user_id == world.user_id,
                                                      IdentitySession.revoked_at.is_(None))
                        .values(authentication_method="passkey"))
    assert client.get("/v1/organizations/current", headers=headers).status_code == 200
    monkeypatch.setattr(get_settings(), "mfa_required_for_owners", False)
    other = TestClient(create_app())
    assert other.get("/v1/organizations/current", headers=_signed_in(other, world.email, world.tenant_id)).status_code == 200


def test_owner_sets_an_approval_limit_that_decisions_then_enforce(client, world):
    from test_core_runtime import _review_approval, approve

    approver_id, _ = make_user()
    add_member(world.tenant_id, approver_id, "approver")
    member = _membership(world.tenant_id, approver_id)
    headers = _signed_in(client, world.email, world.tenant_id)
    for body in ({}, {"approval_tier_limit": "R9"}, {"role": None}):
        assert client.patch(f"/v1/organizations/current/members/{member.id}", headers=headers, json=body).status_code == 422
    response = client.patch(f"/v1/organizations/current/members/{member.id}", headers=headers, json={"approval_tier_limit": "R1"})
    assert response.status_code == 200, response.text
    listed = next(m for m in client.get("/v1/organizations/current/members", headers=headers).json()["members"]
                  if m["id"] == member.id)
    assert (listed["role"], listed["approval_tier_limit"]) == ("approver", "R1")
    principal = identity.principal_for_user(approver_id, world.tenant_id)
    with pytest.raises(GluonsError, match="approval limit"):
        approve(world, _review_approval(world, tier="R2"), principal)
    assert client.patch(f"/v1/organizations/current/members/{member.id}", headers=headers,
                        json={"approval_tier_limit": None}).status_code == 200
    assert approve(world, _review_approval(world, tier="R2"), identity.principal_for_user(approver_id, world.tenant_id)).status == "approved"


def test_only_an_owner_changes_approval_limits(world):
    admin_id, _ = make_user()
    admin = add_member(world.tenant_id, admin_id, "admin")
    approver_id, _ = make_user()
    add_member(world.tenant_id, approver_id, "approver")
    with pytest.raises(GluonsError, match="Only an owner"):
        identity.set_approval_limit(admin, _membership(world.tenant_id, approver_id).id, "R4")


def test_sign_in_sessions_record_the_forwarded_client_address(client, world, monkeypatch):
    """Behind Cloud Run the socket peer is the proxy; the session list must show the person's address."""
    monkeypatch.setattr(get_settings(), "trusted_proxy_hops", 1)
    response = client.post("/v1/auth/login", json={"email": world.email, "password": PASSWORD},
                           headers={"X-Forwarded-For": "198.51.100.7, 203.0.113.9"})
    assert response.status_code == 200, response.text
    sessions = client.get("/v1/auth/sessions").json()
    current = next(s for s in sessions["sessions"] if s["id"] == sessions["current"])
    assert current["ip"] == "203.0.113.9"


def test_ended_sign_ins_and_spent_links_are_purged_after_retention(world):
    from gluons.core import utcnow
    from gluons.db.models import UserToken

    live = identity.login(world.email, PASSWORD)
    recently_revoked = identity.login(world.email, PASSWORD)
    identity.logout(recently_revoked.token)
    old_revoked = identity.login(world.email, PASSWORD)
    old_expired = identity.login(world.email, PASSWORD)
    long_ago = utcnow() - identity.ENDED_SIGN_IN_RETENTION - timedelta(days=1)
    identity.request_password_reset(world.email)
    with system_tx() as session:
        session.execute(update(IdentitySession).where(IdentitySession.id == old_revoked.session_id).values(revoked_at=long_ago))
        session.execute(update(IdentitySession).where(IdentitySession.id == old_expired.session_id).values(expires_at=long_ago))
        fresh_link = session.execute(select(UserToken.id).where(UserToken.user_id == world.user_id,
                                                                UserToken.kind == "password_reset")).scalar_one()
        spent_link = session.execute(select(UserToken.id).where(UserToken.user_id == world.user_id,
                                                                UserToken.kind == "verify_email")).scalar_one()
        session.execute(update(UserToken).where(UserToken.id == spent_link).values(used_at=long_ago))
    purged = identity.purge_ended()
    assert purged["sessions"] >= 2 and purged["tokens"] >= 1
    with system_tx() as session:
        remaining = set(session.execute(select(IdentitySession.id).where(IdentitySession.user_id == world.user_id)).scalars())
        links = set(session.execute(select(UserToken.id).where(UserToken.user_id == world.user_id)).scalars())
    assert {live.session_id, recently_revoked.session_id} <= remaining
    assert not {old_revoked.session_id, old_expired.session_id} & remaining
    assert fresh_link in links and spent_link not in links
    assert identity.resolve_session(live.token).user_id == world.user_id


def test_hosted_environments_refuse_file_mail():
    from gluons.config import Settings, validate_for_environment

    hosted = {"env": "production", "kms_key_name": "k", "public_api_url": "https://api.x", "public_web_url": "https://x",
              "signing_key_b64": base64.b64encode(secrets.token_bytes(32)).decode()}
    with pytest.raises(RuntimeError, match="GLUONS_MAIL_TRANSPORT must be smtp"):
        validate_for_environment(Settings(_env_file=None, mail_transport="file", **hosted))
    validate_for_environment(Settings(_env_file=None, mail_transport="smtp", **hosted))


class _SmtpDouble:
    """Provider double: records the calls a real SMTP client would make. Proves no delivery."""

    calls: list[tuple] = []

    def __init__(self, host, port, timeout=None, context=None):
        type(self).calls.append(("connect", type(self).__name__, host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        type(self).calls.append(("starttls",))

    def login(self, user, password):
        type(self).calls.append(("login", user))

    def send_message(self, message):
        type(self).calls.append(("send", message["To"]))


@pytest.mark.parametrize("url,client,port,upgraded", [
    ("smtps://user%40x:pw@mail.example:465", "SMTP_SSL", 465, False),
    ("smtps://user%40x:pw@mail.example", "SMTP_SSL", 465, False),
    ("smtp://user%40x:pw@mail.example:587", "SMTP", 587, True),
])
def test_smtp_url_scheme_selects_implicit_tls_or_starttls(monkeypatch, url, client, port, upgraded):
    import smtplib

    from gluons import mail

    _SmtpDouble.calls = []
    monkeypatch.setattr(smtplib, "SMTP_SSL", type("SMTP_SSL", (_SmtpDouble,), {}))
    monkeypatch.setattr(smtplib, "SMTP", type("SMTP", (_SmtpDouble,), {}))
    monkeypatch.setattr(get_settings(), "mail_transport", "smtp")
    monkeypatch.setattr(get_settings(), "smtp_url", url)
    mail.send("owner@example.com", "Subject", "Body")
    assert _SmtpDouble.calls[0] == ("connect", client, "mail.example", port)
    assert (("starttls",) in _SmtpDouble.calls) is upgraded
    assert ("login", "user@x") in _SmtpDouble.calls and ("send", "owner@example.com") in _SmtpDouble.calls


def test_an_old_invitation_cannot_demote_an_active_member_or_leave_no_owner(world):
    from test_core_identity import last_mail, token_in

    successor_id, successor_email = make_user()
    # Sent by an admin who stays: removing the sender would cancel the invitation itself.
    sender = add_member(world.tenant_id, make_user()[0], "admin")
    identity.invite_member(sender, successor_email, "viewer")
    stale_token = token_in(last_mail(successor_email))
    add_member(world.tenant_id, successor_id, "owner")
    identity.remove_member(identity.principal_for_user(successor_id, world.tenant_id),
                           _membership(world.tenant_id, world.user_id).id)
    identity.accept_invitation(successor_id, world.tenant_id, stale_token)
    assert identity.principal_for_user(successor_id, world.tenant_id).role == "owner"


def test_a_removed_member_rejoins_with_the_invited_role(world):
    from test_core_identity import last_mail, token_in

    member_id, member_email = make_user()
    add_member(world.tenant_id, member_id, "operator")
    identity.remove_member(world.owner, _membership(world.tenant_id, member_id).id)
    identity.invite_member(world.owner, member_email, "viewer")
    identity.accept_invitation(member_id, world.tenant_id, token_in(last_mail(member_email)))
    assert identity.principal_for_user(member_id, world.tenant_id).role == "viewer"


def test_an_account_with_an_expired_verification_link_has_a_way_back(database):
    from test_core_identity import last_mail
    from test_email_sign_in import ROOT, new_challenge

    email = f"{new_id('u')}@example.com"
    identity.register(email, PASSWORD, "Late Verifier")
    with pytest.raises(GluonsError, match="Verify your email"):
        identity.login(email, PASSWORD)
    identity.register(email, PASSWORD, "Late Verifier")
    reminder = last_mail(email)["body"]
    assert "already have an account" in reminder and "/login" in reminder and "email code" in reminder
    with TestClient(create_app()) as browser:
        response = browser.post(f"{ROOT}/verify", json=new_challenge(browser, email))
        assert response.json()["status"] == "signed_in"
        assert browser.get("/v1/auth/session").json()["user"]["email"] == email


def test_pending_invitations_can_be_listed_and_revoked(client, world):
    from test_core_identity import last_mail, token_in

    invitee_id, invitee_email = make_user()
    headers = _signed_in(client, world.email, world.tenant_id)
    sent = client.post("/v1/organizations/current/invitations", headers=headers, json={"email": invitee_email, "role": "operator"})
    assert sent.status_code == 201, sent.text
    token = token_in(last_mail(invitee_email))
    pending = client.get("/v1/organizations/current/invitations", headers=headers).json()["invitations"]
    assert [(i["id"], i["email"], i["role"]) for i in pending] == [(sent.json()["id"], invitee_email, "operator")]
    assert "token" not in str(pending[0]) and "hash" not in str(pending[0])
    assert client.delete(f"/v1/organizations/current/invitations/{sent.json()['id']}", headers=headers).status_code == 200
    assert client.get("/v1/organizations/current/invitations", headers=headers).json()["invitations"] == []
    assert client.delete(f"/v1/organizations/current/invitations/{sent.json()['id']}", headers=headers).status_code == 404
    with pytest.raises(GluonsError, match="invalid or has expired"):
        identity.accept_invitation(invitee_id, world.tenant_id, token)
    # Another business cannot see or revoke this one's invitations.
    other = World.create("Other Invites")
    identity.invite_member(other.owner, f"{new_id('u')}@example.com", "viewer")
    foreign = identity.list_invitations(other.owner)[0]["id"]
    assert client.delete(f"/v1/organizations/current/invitations/{foreign}", headers=headers).status_code == 404


def test_an_admin_cannot_revoke_an_approver_invitation(world):
    admin_id, _ = make_user()
    admin = add_member(world.tenant_id, admin_id, "admin")
    identity.invite_member(world.owner, f"{new_id('u')}@example.com", "approver")
    invitation = identity.list_invitations(admin)[0]
    with pytest.raises(GluonsError, match="approval authority"):
        identity.revoke_invitation(admin, invitation["id"])
    identity.revoke_invitation(world.owner, invitation["id"])


def _member_state(tenant_id: str, user_id: str) -> tuple[str, str | None, int]:
    from gluons.db.models import AuditEvent
    member = _membership(tenant_id, user_id)
    with system_tx() as session:
        audits = session.execute(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id, AuditEvent.resource_id == member.id)).scalar_one()
    return member.role, member.approval_tier_limit, audits


def test_a_refused_combined_member_update_changes_nothing(client, world):
    """The role and the approval limit are one decision: a refused part must not leave the other applied."""
    admin_id, admin_email = make_user()
    admin = add_member(world.tenant_id, admin_id, "admin")
    viewer_id, _ = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    viewer = _membership(world.tenant_id, viewer_id)
    before = _member_state(world.tenant_id, viewer_id)
    with pytest.raises(GluonsError, match="Only an owner"):
        identity.update_member(admin, viewer.id, role="operator", approval_tier_limit="R1")
    assert _member_state(world.tenant_id, viewer_id) == before
    headers = _signed_in(client, admin_email, world.tenant_id)
    response = client.patch(f"/v1/organizations/current/members/{viewer.id}", headers=headers,
                            json={"role": "operator", "approval_tier_limit": "R1"})
    assert response.status_code == 403, response.text
    assert _member_state(world.tenant_id, viewer_id) == before
    # The admin's role change alone is still allowed.
    assert client.patch(f"/v1/organizations/current/members/{viewer.id}", headers=headers,
                        json={"role": "operator"}).status_code == 200
    assert _member_state(world.tenant_id, viewer_id)[:2] == ("operator", None)


def test_a_last_owner_demotion_with_a_limit_changes_nothing(world):
    owner_member = _membership(world.tenant_id, world.user_id)
    before = _member_state(world.tenant_id, world.user_id)
    with pytest.raises(GluonsError, match="at least one owner"):
        identity.update_member(world.owner, owner_member.id, role="approver", approval_tier_limit="R1")
    assert _member_state(world.tenant_id, world.user_id) == before


def test_an_owner_applies_role_and_limit_together(client, world):
    viewer_id, _ = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    viewer = _membership(world.tenant_id, viewer_id)
    headers = _signed_in(client, world.email, world.tenant_id)
    response = client.patch(f"/v1/organizations/current/members/{viewer.id}", headers=headers,
                            json={"role": "approver", "approval_tier_limit": "R2"})
    assert response.status_code == 200, response.text
    role, limit, audits = _member_state(world.tenant_id, viewer_id)
    assert (role, limit) == ("approver", "R2")
    # Repeating the same values records no further change.
    assert client.patch(f"/v1/organizations/current/members/{viewer.id}", headers=headers,
                        json={"role": "approver", "approval_tier_limit": "R2"}).status_code == 200
    assert _member_state(world.tenant_id, viewer_id) == (role, limit, audits)


def test_two_owners_cannot_demote_each_other_at_once(world, monkeypatch):
    """Role changes are serialised per business, so concurrent demotions cannot leave it ownerless.

    Each demotion pauses after counting owners until the other has counted too. Without the
    business lock both would count two owners and both succeed; with it the second waits, the
    pause times out, and it then counts one owner and is refused.
    """
    import threading

    second_id, _ = make_user()
    second = add_member(world.tenant_id, second_id, "owner")
    first_member = _membership(world.tenant_id, world.user_id)
    second_member = _membership(world.tenant_id, second_id)
    start = threading.Barrier(2)
    counted = threading.Barrier(2)
    count_owners = identity._active_owners

    def paused_count(session, tenant_id):
        owners = count_owners(session, tenant_id)
        try:
            counted.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass
        return owners

    monkeypatch.setattr(identity, "_active_owners", paused_count)
    outcomes: list[str] = []

    def demote(actor, member_id):
        start.wait()
        try:
            identity.change_member_role(actor, member_id, "viewer")
            outcomes.append("demoted")
        except GluonsError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=demote, args=(world.owner, second_member.id)),
               threading.Thread(target=demote, args=(second, first_member.id))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["CONFLICT", "demoted"]
    with system_tx() as session:
        owners = session.execute(select(func.count()).select_from(Membership).where(
            Membership.tenant_id == world.tenant_id, Membership.role == "owner", Membership.removed_at.is_(None))).scalar_one()
    assert owners == 1


def test_an_owner_elsewhere_cannot_change_members_of_this_business(world):
    """The memberships policy shows a caller's own rows in other businesses; changes still stay in one business."""
    other = World.create("Elsewhere Owner")
    add_member(world.tenant_id, other.user_id, "viewer")
    viewer_id, _ = make_user()
    add_member(world.tenant_id, viewer_id, "viewer")
    own_row = _membership(world.tenant_id, other.user_id)
    target = _membership(world.tenant_id, viewer_id)
    before = (_member_state(world.tenant_id, other.user_id), _member_state(world.tenant_id, viewer_id))
    for member_id in (own_row.id, target.id):
        with pytest.raises(GluonsError) as caught:
            identity.update_member(other.owner, member_id, role="owner", approval_tier_limit="R4")
        assert caught.value.status == 404
        with pytest.raises(GluonsError):
            identity.remove_member(other.owner, member_id)
    assert (_member_state(world.tenant_id, other.user_id), _member_state(world.tenant_id, viewer_id)) == before
