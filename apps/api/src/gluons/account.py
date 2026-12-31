"""A person's own account: a copy of what Gluons holds about them, and closing it.

A business's records belong to the business and are exported and deleted by its owner
(`data_export`, `deletion`). This module covers the person: profile, ways to sign in, sessions,
and which businesses they belong to. Closing the account ends every membership, revokes every way
in and clears the personal details at once. Signed decisions stay with each business under an id
that no longer leads to a name or an address.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from gluons import audit, identity, second_factor
from gluons.authz import Principal, Role
from gluons.core import GluonsError, auth_required, utcnow, validation_failed
from gluons.db.models import (
    AgentBinding,
    AppDevice,
    ExternalIdentityLink,
    IdentitySession,
    Invitation,
    Membership,
    OAuthToken,
    Organization,
    OwnerPasskey,
    PasskeyChallenge,
    User,
    UserToken,
)
from gluons.db.session import user_tx
from gluons.identity import SessionView

ERASED = "[erased]"
NOT_INCLUDED = [
    "Business records. Each business owner downloads those under Your data.",
    "Decisions you approved or refused. They are part of each business's signed record, under your account id.",
    "Passwords, authenticator secrets, recovery codes, passkey keys and session cookies, because each of them could sign someone in.",
    "The address Apple gives each device for alerts. It means nothing outside Apple's service.",
]


def _enter(session: Session, tenant_id: str, user_id: str) -> None:
    """Point row level security at one business. Pending writes belong to the previous one, so they go first."""
    session.flush()
    session.execute(text("select set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"),
                    {"t": tenant_id, "u": user_id})


def _signed_in(session: Session, view: SessionView) -> tuple[User, IdentitySession]:
    user, current = second_factor.locked(session, view)
    if second_factor.needs_code(user, current):
        raise auth_required("Enter your verification code to finish signing in first.")
    return user, current


def _memberships(session: Session, user_id: str, *, current: bool) -> list[Membership]:
    query = select(Membership).where(Membership.user_id == user_id).order_by(Membership.tenant_id)
    return list(session.scalars(query.where(Membership.removed_at.is_(None)) if current else query))


def _depends_on(session: Session, memberships: list[Membership], user_id: str, *, lock: bool = False) -> list[dict[str, str]]:
    """Businesses that would be left with nobody in charge."""
    found = []
    for member in memberships:
        if member.role != Role.OWNER.value:
            continue
        _enter(session, member.tenant_id, user_id)
        organization = session.get(Organization, member.tenant_id, with_for_update=lock)
        if organization is not None and organization.deleted_at is None and identity.active_owners(session, member.tenant_id) <= 1:
            found.append({"id": organization.id, "name": organization.name})
    return found


def status(view: SessionView) -> dict[str, Any]:
    with user_tx(view.user_id) as session:
        _signed_in(session, view)
        memberships = _memberships(session, view.user_id, current=True)
        return {"businesses": len(memberships), "only_owner_of": _depends_on(session, memberships, view.user_id)}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def export(view: SessionView) -> dict[str, Any]:
    with user_tx(view.user_id) as session:
        user, _ = _signed_in(session, view)
        passkey = session.get(OwnerPasskey, user.id)
        links = session.scalars(select(ExternalIdentityLink).where(ExternalIdentityLink.user_id == user.id)
                                .order_by(ExternalIdentityLink.linked_at)).all()
        sessions = session.scalars(select(IdentitySession).where(IdentitySession.user_id == user.id)
                                   .order_by(IdentitySession.created_at.desc())).all()
        devices = session.scalars(select(AppDevice).where(AppDevice.user_id == user.id).order_by(AppDevice.created_at)).all()
        one_time = session.scalars(select(UserToken).where(UserToken.user_id == user.id).order_by(UserToken.created_at)).all()
        result: dict[str, Any] = {
            "format": "gluons.account-export.v1", "exported_at": utcnow().isoformat(),
            "profile": {"id": user.id, "email": user.email, "display_name": user.display_name,
                        "email_verified_at": _iso(user.email_verified_at), "created_at": _iso(user.created_at)},
            "sign_in_methods": {
                "email_code": user.email_verified_at is not None,
                "password": user.password_hash is not None,
                "authenticator": {"on_since": _iso(user.mfa_enabled_at), "recovery_codes_left": len(user.mfa_recovery_hashes)}
                if user.mfa_enabled_at else None,
                "passkey": {"added_at": _iso(passkey.created_at), "last_used_at": _iso(passkey.last_used_at)} if passkey else None,
                "linked_accounts": [{"provider": link.issuer, "account_id": link.subject, "linked_at": _iso(link.linked_at),
                                     "last_used_at": _iso(link.last_authenticated_at), "removed_at": _iso(link.revoked_at)} for link in links],
            },
            "sessions": [{"id": row.id, "method": row.authentication_method, "network_address": row.ip, "browser": row.user_agent,
                          "created_at": _iso(row.created_at), "last_seen_at": _iso(row.last_seen_at),
                          "expires_at": _iso(row.expires_at), "ended_at": _iso(row.revoked_at)} for row in sessions],
            "app_devices": [{"platform": row.platform, "app_version": row.app_version, "session_id": row.session_id,
                             "alerts_on_since": _iso(row.created_at), "last_opened_at": _iso(row.registered_at)} for row in devices],
            "one_time_links": [{"kind": row.kind, "created_at": _iso(row.created_at), "expires_at": _iso(row.expires_at),
                                "used_at": _iso(row.used_at)} for row in one_time],
            "businesses": [], "not_included": NOT_INCLUDED,
        }
        for member in _memberships(session, user.id, current=False):
            _enter(session, member.tenant_id, user.id)
            organization = session.get(Organization, member.tenant_id)
            assistants = session.scalars(select(AgentBinding).where(AgentBinding.user_id == user.id).order_by(AgentBinding.created_at)).all()
            result["businesses"].append({
                "id": member.tenant_id, "name": organization.name if organization else None, "role": member.role,
                "joined_at": _iso(member.created_at), "left_at": _iso(member.removed_at),
                "assistants": [{"name": row.display_name, "app": row.host_kind, "status": row.status, "connected_at": _iso(row.created_at),
                                "last_used_at": _iso(row.last_used_at), "revoked_at": _iso(row.revoked_at)} for row in assistants]})
        return result


def _leave(session: Session, member: Membership, user: User) -> None:
    now = utcnow()
    _enter(session, member.tenant_id, user.id)
    principal = Principal(kind="user", tenant_id=member.tenant_id, user_id=user.id, role=Role(member.role))
    member.removed_at = now
    identity.cancel_invitations(session, principal, "inviter_closed_account", Invitation.invited_by == user.id)
    bindings = session.scalars(select(AgentBinding).where(AgentBinding.user_id == user.id, AgentBinding.status != "revoked")
                               .with_for_update()).all()
    for row in bindings:
        row.status, row.revoked_at, row.revoked_by = "revoked", now, principal.actor_id
    session.execute(update(OAuthToken).where(OAuthToken.revoked_at.is_(None), OAuthToken.binding_id.in_([row.id for row in bindings]))
                    .values(revoked_at=now))
    session.execute(update(Invitation).where(Invitation.email == user.email).values(email=ERASED))
    audit.record(session, tenant_id=member.tenant_id, category="membership", event_type="member.left", actor=principal,
                 resource_type="membership", resource_id=member.id, data={"reason": "account_closed", "assistants_revoked": len(bindings)})


def close(view: SessionView, *, confirm_email: str) -> dict[str, Any]:
    """One transaction: either every membership and way in ends, or nothing changes."""
    with user_tx(view.user_id) as session:
        user, _ = _signed_in(session, view)
        identity.require_recent_sign_in(session, user.id, view.session_id, then="close your account")
        if confirm_email.strip().lower() != user.email:
            raise validation_failed("Type your email address exactly to confirm.")
        memberships = _memberships(session, user.id, current=True)
        if blocking := _depends_on(session, memberships, user.id, lock=True):
            names = ", ".join(row["name"] for row in blocking)
            raise GluonsError("ONLY_OWNER", f"You are the only owner of {names}. Make someone else an owner, or close the business first.",
                              status=409, details={"businesses": blocking})
        for member in memberships:
            _leave(session, member, user)
        session.flush()

        now, address = utcnow(), user.email
        session.execute(delete(OwnerPasskey).where(OwnerPasskey.user_id == user.id))
        session.execute(delete(PasskeyChallenge).where(PasskeyChallenge.user_id == user.id))
        session.execute(delete(AppDevice).where(AppDevice.user_id == user.id))
        session.execute(update(UserToken).where(UserToken.user_id == user.id, UserToken.used_at.is_(None)).values(used_at=now))
        for link in session.scalars(select(ExternalIdentityLink).where(ExternalIdentityLink.user_id == user.id).with_for_update()):
            link.subject, link.revoked_at = f"erased:{link.id}", link.revoked_at or now
        session.execute(update(IdentitySession).where(IdentitySession.user_id == user.id).values(ip=None, user_agent=None, active_tenant_id=None))
        session.execute(update(IdentitySession).where(IdentitySession.user_id == user.id, IdentitySession.revoked_at.is_(None))
                        .values(revoked_at=now))
        user.email, user.display_name = f"closed-{user.id}@account.invalid", "Closed account"
        user.password_hash = user.mfa_secret_ref = user.mfa_enabled_at = user.mfa_last_step = user.locked_until = user.codes_locked_until = None
        user.mfa_recovery_hashes, user.failed_logins, user.failed_codes, user.email_verified_at, user.disabled_at = [], 0, 0, None, now
    second_factor.tell(address, "Your Gluons account is closed",
                       "Your account is closed and your personal details are erased. Businesses you belonged to keep their signed records. "
                       "If this was not you, secure your mailbox first, then ask an owner of a business you belonged to for a new invitation.")
    return {"status": "closed", "businesses_left": len(memberships)}
