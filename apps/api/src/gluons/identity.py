"""Accounts, browser sessions, organizations and membership.

The Gluons sign-in is the identity authority. A chat id, an unverified email address or
a URL parameter is never proof of who someone is.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from gluons import audit, mail, vault
from gluons.authz import RISK_ORDER, Principal, Role
from gluons.config import get_settings
from gluons.core import (
    GluonsError,
    auth_required,
    conflict,
    constant_time_equals,
    forbidden,
    hmac_sha256_hex,
    new_id,
    new_secret_token,
    not_found,
    token_hash,
    utcnow,
    validation_failed,
)
from gluons.db.models import (
    IdentitySession,
    Invitation,
    Membership,
    Organization,
    User,
    UserToken,
)
from gluons.db.session import public_tx, system_tx, tenant_tx, user_tx

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("gluons-timing-equalizer")
MAX_FAILED_LOGINS = 8
LOCKOUT = timedelta(minutes=15)
MIN_PASSWORD_LENGTH = 12


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _check_password_strength(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise validation_failed(f"Use at least {MIN_PASSWORD_LENGTH} characters.", field="password")


def _issue_user_token(session: Session, user_id: str, kind: str, ttl: timedelta) -> str:
    raw = new_secret_token()
    session.add(
        UserToken(
            id=new_id("utk"), user_id=user_id, kind=kind, token_hash=token_hash(raw), expires_at=utcnow() + ttl
        )
    )
    return raw


def _consume_user_token(session: Session, raw: str, kind: str) -> UserToken:
    row = session.execute(
        select(UserToken).where(UserToken.token_hash == token_hash(raw), UserToken.kind == kind).with_for_update()
    ).scalar_one_or_none()
    if row is None or row.used_at is not None or row.expires_at <= utcnow():
        raise GluonsError("INVALID_TOKEN", "This link is invalid or has expired.", status=400)
    row.used_at = utcnow()
    return row


def register(email: str, password: str, display_name: str) -> None:
    """Same response whether or not the address exists, so accounts cannot be enumerated."""
    _check_password_strength(password)
    address = _normalize_email(email)
    mail.require_recipient(address)
    web = get_settings().public_web_url
    raw = None
    with public_tx() as session:
        existing = session.execute(select(User).where(User.email == address)).scalar_one_or_none()
        if existing is None:
            user_id = session.scalar(insert(User).values(id=new_id("usr"), email=address,
                password_hash=_hasher.hash(password), display_name=display_name.strip())
                .on_conflict_do_nothing(index_elements=[User.email]).returning(User.id))
            if user_id is not None:
                raw = _issue_user_token(session, user_id, "verify_email", timedelta(hours=24))
    if raw is None:
        # Also the way back for an account whose verification link expired: an email code
        # proves the mailbox and finishes setup, so the person is never stuck.
        mail.send(address, "Your Gluons account",
                  "Someone tried to sign up with this address. You already have an account. "
                  f"Sign in at {web}/login. If you no longer have the password or never finished "
                  "verifying this address, choose to sign in with an email code instead.")
        return
    mail.send(address, "Verify your Gluons email", f"Confirm your address: {web}/verify-email?token={raw}")


def verify_email(raw_token: str) -> None:
    with public_tx() as session:
        token = _consume_user_token(session, raw_token, "verify_email")
        session.execute(update(User).where(User.id == token.user_id).values(email_verified_at=utcnow()))


@dataclass(frozen=True)
class IssuedSession:
    session_id: str
    user_id: str
    token: str
    csrf_token: str
    mfa_required: bool


def _csrf_token(raw: str) -> str:
    settings = get_settings()
    return hmac_sha256_hex(settings.key_bytes(settings.signing_key_b64), f"gluons-csrf-v1:{raw}")


def _create_session(session: Session, user: User, ip: str | None, user_agent: str | None,
                    *, authentication_method: str = "legacy") -> IssuedSession:
    settings = get_settings()
    raw = new_secret_token("gs_")
    csrf = _csrf_token(raw)
    identity = IdentitySession(
        id=new_id("ses"),
        user_id=user.id,
        token_hash=token_hash(raw),
        csrf_token_hash=token_hash(csrf),
        authentication_method=authentication_method,
        ip=ip,
        user_agent=(user_agent or "")[:500],
        expires_at=utcnow() + timedelta(hours=settings.session_ttl_hours),
    )
    session.add(identity)
    session.flush()
    return IssuedSession(identity.id, user.id, raw, csrf, user.mfa_enabled_at is not None)


def login(email: str, password: str, *, ip: str | None = None, user_agent: str | None = None) -> IssuedSession:
    address = _normalize_email(email)
    invalid = GluonsError("AUTH_FAILED", "Email or password is incorrect.", status=401)
    with public_tx() as session:
        user = session.execute(select(User).where(User.email == address).with_for_update()).scalar_one_or_none()
        if user is None or user.password_hash is None:
            try:
                _hasher.verify(_DUMMY_HASH, password)  # equalise timing for unknown accounts
            except VerificationError:
                pass
            raise invalid
        now = utcnow()
        if user.disabled_at is not None or (user.locked_until is not None and user.locked_until > now):
            raise GluonsError("ACCOUNT_LOCKED", "Too many attempts. Try again in a few minutes.", status=429)
        try:
            _hasher.verify(user.password_hash, password)
            matched = True
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            matched = False
        if matched:
            if user.email_verified_at is None:
                raise GluonsError("EMAIL_NOT_VERIFIED", "Verify your email address before signing in.", status=403)
            # This clears the count of wrong passwords only. Wrong codes are counted apart and cleared by a correct
            # code, or anyone holding the password could sign in again between guesses and never reach the limit.
            user.failed_logins, user.locked_until = 0, None
            return _create_session(session, user, ip, user_agent)
        # Returning normally commits the failure count, which raising here would roll back.
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.locked_until = now + LOCKOUT
            user.failed_logins = 0
    raise invalid


def _consume_totp(user: User, secret: str, code: str, now: datetime) -> bool:
    generator = pyotp.TOTP(secret)
    current = generator.timecode(now)
    for step in range(current - 1, current + 2):
        if constant_time_equals(generator.generate_otp(step), code.strip()):
            if user.mfa_last_step is not None and step <= user.mfa_last_step:
                return False
            user.mfa_last_step = step
            return True
    return False


def _accept_code(user: User, code: str, now: datetime) -> bool:
    """Spend one authenticator or recovery code. The caller holds the user row and commits either way,
    so a wrong guess always counts. The limit is its own: a stranger guessing passwords can't stop the owner's codes."""
    if user.mfa_secret_ref is None or user.mfa_enabled_at is None:
        raise conflict("Two-step verification is not enrolled.")
    if user.codes_locked_until is not None and user.codes_locked_until > now:
        raise GluonsError("ACCOUNT_LOCKED", "Too many wrong codes. Try again in a few minutes, or sign in with a passkey.", status=429)
    secret = vault.open_global(f"mfa:{user.id}", user.mfa_secret_ref)
    hashed = token_hash(code.strip().upper())
    if _consume_totp(user, secret, code, now) or hashed in user.mfa_recovery_hashes:
        user.mfa_recovery_hashes = [h for h in user.mfa_recovery_hashes if h != hashed]
        user.failed_codes, user.codes_locked_until = 0, None
        return True
    user.failed_codes += 1
    if user.failed_codes >= MAX_FAILED_LOGINS:
        user.codes_locked_until = now + LOCKOUT
        user.failed_codes = 0
    return False


def _new_recovery_codes(user: User) -> list[str]:
    codes = [base64.b32encode(new_secret_token(nbytes=8).encode()).decode()[:16] for _ in range(8)]
    user.mfa_recovery_hashes = [token_hash(c) for c in codes]
    return codes


# An open request to remove a lost authenticator. See second_factor.py.
RECOVERY_KIND = "second_factor_recovery"


def verify_mfa(session_token: str, code: str) -> None:
    with public_tx() as session:
        identity = _load_session(session, session_token)
        user = session.get(User, identity.user_id, with_for_update=True)
        if user is None or user.disabled_at is not None:
            raise auth_required()
        if user.mfa_secret_ref is None or user.mfa_enabled_at is None:
            raise conflict("Two-step verification is not enrolled.")
        session.refresh(identity, with_for_update=True)
        now = utcnow()
        if identity.revoked_at is not None or identity.expires_at <= now:
            raise auth_required()
        if _accept_code(user, code, now):
            identity.mfa_verified_at = now
            # Whoever can still use the authenticator does not need it removed.
            session.execute(update(UserToken).where(UserToken.user_id == user.id, UserToken.kind == RECOVERY_KIND,
                                                    UserToken.used_at.is_(None)).values(used_at=now))
            return
        # Returning normally commits the failure count, which raising here would roll back.
        if user.codes_locked_until is not None and user.codes_locked_until > now:
            identity.revoked_at = now
    raise GluonsError("AUTH_FAILED", "That code is not valid.", status=401)


RECENT_SIGN_IN = timedelta(minutes=10)


def require_recent_sign_in(session: Session, user_id: str, session_id: str, *, then: str = "change your sign-in protection") -> IdentitySession:
    """A browser left signed in, or a stolen cookie, must not be enough to change how the owner signs in."""
    row = session.get(IdentitySession, session_id, with_for_update=True)
    now = utcnow()
    if row is None or row.user_id != user_id or row.revoked_at is not None or row.expires_at <= now:
        raise auth_required()
    if now - (row.mfa_verified_at or row.created_at) > RECENT_SIGN_IN:
        raise GluonsError("SIGN_IN_AGAIN", f"Sign in again, then {then}.", status=403)
    return row


def begin_mfa_enrollment(user_id: str, *, session_id: str | None = None) -> dict[str, Any]:
    secret = pyotp.random_base32()
    with user_tx(user_id) as session:
        if session_id is not None:
            require_recent_sign_in(session, user_id, session_id)
        user = session.get(User, user_id)
        if user is None:
            raise not_found("User")
        if user.mfa_enabled_at is not None:
            raise conflict("Two-step verification is already on.")
        user.mfa_secret_ref = vault.seal_global(f"mfa:{user_id}", secret)
        uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="Gluons")
    return {"secret": secret, "otpauth_uri": uri}


def confirm_mfa_enrollment(user_id: str, code: str, *, session_id: str | None = None) -> list[str]:
    with user_tx(user_id) as session:
        user = session.get(User, user_id, with_for_update=True)
        if user is None or user.mfa_secret_ref is None:
            raise conflict("Start enrolling first.")
        if user.mfa_enabled_at is not None:
            raise conflict("Two-step verification is already on.")
        now = utcnow()
        if session_id is not None:
            current = session.get(IdentitySession, session_id, with_for_update=True)
            if current is None or current.user_id != user_id or current.revoked_at is not None or current.expires_at <= now:
                raise auth_required()
            current.mfa_verified_at = now
        secret = vault.open_global(f"mfa:{user_id}", user.mfa_secret_ref)
        if not _consume_totp(user, secret, code, now):
            raise GluonsError("AUTH_FAILED", "That code is not valid.", status=401)
        codes = _new_recovery_codes(user)
        user.mfa_enabled_at = now
    return codes


def _load_session(session: Session, raw: str) -> IdentitySession:
    identity = session.execute(
        select(IdentitySession).where(IdentitySession.token_hash == token_hash(raw))
    ).scalar_one_or_none()
    if identity is None or identity.revoked_at is not None or identity.expires_at <= utcnow():
        raise auth_required()
    return identity


@dataclass(frozen=True)
class SessionView:
    session_id: str
    user_id: str
    email: str
    display_name: str
    active_tenant_id: str | None
    csrf_token_hash: str
    mfa_pending: bool
    csrf_token: str | None = None
    # A passkey sign-in or a verified authenticator code, not a password or email code alone.
    second_factor: bool = False


def resolve_session(raw: str) -> SessionView:
    with public_tx() as session:
        identity = _load_session(session, raw)
        user = session.get(User, identity.user_id)
        if user is None or user.disabled_at is not None:
            raise auth_required()
        identity.last_seen_at = utcnow()
        derived = _csrf_token(raw)
        mfa_pending = user.mfa_enabled_at is not None and (
            identity.mfa_verified_at is None or identity.mfa_verified_at < user.mfa_enabled_at)
        return SessionView(
            session_id=identity.id,
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            active_tenant_id=identity.active_tenant_id,
            csrf_token_hash=identity.csrf_token_hash,
            csrf_token=derived if constant_time_equals(token_hash(derived), identity.csrf_token_hash) else None,
            mfa_pending=mfa_pending,
            second_factor=identity.authentication_method == "passkey"
            or (user.mfa_enabled_at is not None and not mfa_pending),
        )


def logout(raw: str) -> None:
    with public_tx() as session:
        identity = session.execute(
            select(IdentitySession).where(IdentitySession.token_hash == token_hash(raw))
        ).scalar_one_or_none()
        if identity is not None:
            identity.revoked_at = utcnow()


def list_sessions(user_id: str) -> list[dict[str, Any]]:
    with user_tx(user_id) as session:
        rows = session.execute(
            select(IdentitySession)
            .where(
                IdentitySession.user_id == user_id,
                IdentitySession.revoked_at.is_(None),
                IdentitySession.expires_at > utcnow(),
            )
            .order_by(IdentitySession.created_at.desc())
        ).scalars()
        return [
            {
                "id": r.id,
                "ip": r.ip,
                "user_agent": r.user_agent,
                "created_at": r.created_at.isoformat(),
                "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
            }
            for r in rows
        ]


def revoke_session(user_id: str, session_id: str) -> None:
    with user_tx(user_id) as session:
        row = session.get(IdentitySession, session_id)
        if row is None or row.user_id != user_id:
            raise not_found("Session")
        row.revoked_at = utcnow()


# Ended sign-ins stay on record long enough to investigate recent access, then go:
# each row keeps a network address and browser string.
ENDED_SIGN_IN_RETENTION = timedelta(days=30)


def purge_ended() -> dict[str, int]:
    """Delete sessions and one-time links that ended more than the retention period ago."""
    cutoff = utcnow() - ENDED_SIGN_IN_RETENTION
    with system_tx() as session:
        sessions = session.execute(delete(IdentitySession).where(
            or_(IdentitySession.expires_at < cutoff, IdentitySession.revoked_at < cutoff))).rowcount
        tokens = session.execute(delete(UserToken).where(
            or_(UserToken.expires_at < cutoff, UserToken.used_at < cutoff))).rowcount
    return {"sessions": sessions, "tokens": tokens}


def request_password_reset(email: str) -> None:
    address = _normalize_email(email)
    if not mail.recipient_allowed(address):
        return
    web = get_settings().public_web_url
    with public_tx() as session:
        user = session.execute(select(User).where(User.email == address)).scalar_one_or_none()
        if user is None:
            return
        raw = _issue_user_token(session, user.id, "password_reset", timedelta(hours=1))
    mail.send(address, "Reset your Gluons password", f"Reset it here within an hour: {web}/reset-password?token={raw}")


def reset_password(raw_token: str, new_password: str) -> None:
    _check_password_strength(new_password)
    with public_tx() as session:
        token = _consume_user_token(session, raw_token, "password_reset")
        user = session.get(User, token.user_id)
        if user is None:
            raise not_found("User")
        user.password_hash = _hasher.hash(new_password)
        user.failed_logins = 0
        user.locked_until = None
        session.execute(
            update(IdentitySession)
            .where(IdentitySession.user_id == user.id, IdentitySession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )


# --- Organizations ---------------------------------------------------------------------


def create_organization(user_id: str, name: str, *, industry: str | None = None, country: str | None = None) -> str:
    org_id = new_id("org")
    with tenant_tx(org_id, user_id) as session:
        session.add(Organization(id=org_id, name=name.strip(), industry=industry, country=country))
        session.flush()
        session.add(Membership(id=new_id("mem"), tenant_id=org_id, user_id=user_id, role=Role.OWNER.value))
        audit.record(
            session,
            tenant_id=org_id,
            category="organization",
            event_type="organization.created",
            actor=user_id,
            resource_type="organization",
            resource_id=org_id,
            data={"name": name},
        )
    return org_id


def list_organizations(user_id: str) -> list[dict[str, Any]]:
    with user_tx(user_id) as session:
        rows = session.execute(
            select(Organization, Membership.role)
            .join(Membership, Membership.tenant_id == Organization.id)
            .where(
                Membership.user_id == user_id,
                Membership.removed_at.is_(None),
                Organization.deleted_at.is_(None),
            )
            .order_by(Organization.created_at)
        ).all()
        return [{"id": o.id, "name": o.name, "industry": o.industry, "country": o.country, "role": r} for o, r in rows]


def principal_for_user(user_id: str, tenant_id: str, session_id: str | None = None) -> Principal:
    """Membership is re-read on every request, so removal takes effect immediately."""
    with tenant_tx(tenant_id, user_id) as session:
        membership = session.execute(
            select(Membership).where(
                Membership.tenant_id == tenant_id,
                Membership.user_id == user_id,
                Membership.removed_at.is_(None),
            )
        ).scalar_one_or_none()
        if membership is None:
            raise forbidden("You are not a member of this organization.")
        return Principal(
            kind="user",
            tenant_id=tenant_id,
            user_id=user_id,
            role=Role(membership.role),
            session_id=session_id,
            approval_tier_limit=membership.approval_tier_limit,
        )


def select_organization(session_id: str, user_id: str, tenant_id: str) -> None:
    principal_for_user(user_id, tenant_id)
    with user_tx(user_id) as session:
        row = session.get(IdentitySession, session_id)
        if row is None or row.user_id != user_id:
            raise not_found("Session")
        row.active_tenant_id = tenant_id


# Roles that carry the owner's legal or spending authority. An admin manages technical
# access within delegated limits, so it may not hand these out or take them away.
OWNER_GRANTED_ROLES = frozenset({Role.OWNER, Role.APPROVER})


def _role(value: str) -> Role:
    try:
        return Role(value)
    except ValueError:
        raise validation_failed("Choose one of the listed roles.", field="role") from None


def _require_grantable(principal: Principal, *roles: Role) -> None:
    if principal.role == Role.OWNER:
        return
    if Role.OWNER in roles:
        raise forbidden("Only an owner can grant or change owner access.")
    if Role.APPROVER in roles:
        raise forbidden("Only an owner can grant or change approval authority.")


def invite_member(principal: Principal, email: str, role: str) -> dict[str, Any]:
    principal.require("members:manage")
    target_role = _role(role)
    _require_grantable(principal, target_role)
    address = _normalize_email(email)
    mail.require_recipient(address)
    raw = new_secret_token()
    settings = get_settings()
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        member = session.scalar(
            select(Membership.id)
            .join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == principal.tenant_id, Membership.removed_at.is_(None), User.email == address)
        )
        if member is not None:
            raise conflict("That person is already on your team. Change their role in the team list instead.")
        # The newest invitation replaces earlier ones, so a mistaken role cannot still be accepted.
        cancel_invitations(session, principal, "replaced", Invitation.email == address)
        invitation = Invitation(
            id=new_id("inv"),
            tenant_id=principal.tenant_id,
            email=address,
            role=target_role.value,
            token_hash=token_hash(raw),
            invited_by=principal.actor_id,
            expires_at=utcnow() + timedelta(days=7),
        )
        session.add(invitation)
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="membership",
            event_type="member.invited",
            actor=principal,
            resource_type="invitation",
            resource_id=invitation.id,
            # The address stays on the invitation, which can be erased. This record cannot.
            data={"role": target_role.value},
        )
        org = session.get(Organization, principal.tenant_id)
        org_name = org.name if org else "a business"
    mail.send(
        address,
        f"Join {org_name} on Gluons",
        f"You were invited as {target_role.value}: {settings.public_web_url}/invite?org={principal.tenant_id}&token={raw}",
    )
    return {"id": invitation.id, "email": address, "role": target_role.value, "expires_at": invitation.expires_at.isoformat()}


def list_invitations(principal: Principal) -> list[dict[str, Any]]:
    """Invitations that can still be accepted, so a mistaken one can be found and cancelled."""
    principal.require("members:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(
            select(Invitation)
            .where(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None), Invitation.expires_at > utcnow())
            .order_by(Invitation.created_at.desc())
            .limit(200)
        ).scalars()
        return [
            {"id": r.id, "email": r.email, "role": r.role, "invited_by": r.invited_by,
             "created_at": r.created_at.isoformat(), "expires_at": r.expires_at.isoformat()}
            for r in rows
        ]


def cancel_invitations(session: Session, principal: Principal, reason: str, *conditions: Any,
                        roles: frozenset[Role] | None = None) -> None:
    """Cancel pending invitations that match, leaving any the caller has no authority over."""
    rows = session.scalars(select(Invitation).where(
        Invitation.tenant_id == principal.tenant_id, Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None),
        *conditions).with_for_update()).all()
    for row in rows:
        invited_role = Role(row.role)
        if (roles is not None and invited_role not in roles) or (
                principal.role != Role.OWNER and invited_role in OWNER_GRANTED_ROLES):
            continue
        row.revoked_at = utcnow()
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="membership",
            event_type="member.invitation_revoked",
            actor=principal,
            resource_type="invitation",
            resource_id=row.id,
            data={"role": row.role, "reason": reason},
        )


def _grantable_roles(role: Role) -> frozenset[Role]:
    """The roles a member with this role may hand out."""
    if role == Role.OWNER:
        return frozenset(Role)
    return frozenset(Role) - OWNER_GRANTED_ROLES if role == Role.ADMIN else frozenset()


def revoke_invitation(principal: Principal, invitation_id: str) -> None:
    principal.require("members:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        invitation = session.get(Invitation, invitation_id, with_for_update=True)
        if invitation is None or invitation.accepted_at is not None or invitation.revoked_at is not None:
            raise not_found("Invitation")
        _require_grantable(principal, _role(invitation.role))
        invitation.revoked_at = utcnow()
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="membership",
            event_type="member.invitation_revoked",
            actor=principal,
            resource_type="invitation",
            resource_id=invitation_id,
            data={"role": invitation.role},
        )


def accept_invitation(user_id: str, tenant_id: str, raw_token: str) -> None:
    with user_tx(user_id) as session:
        user = session.get(User, user_id)
        if user is None or user.email_verified_at is None:
            raise GluonsError("EMAIL_NOT_VERIFIED", "Verify your email address first.", status=403)
        email = user.email
    with tenant_tx(tenant_id, user_id) as session:
        invitation = session.execute(
            select(Invitation).where(Invitation.token_hash == token_hash(raw_token)).with_for_update()
        ).scalar_one_or_none()
        now = utcnow()
        if (
            invitation is None
            or invitation.accepted_at is not None
            or invitation.revoked_at is not None
            or invitation.expires_at <= now
            or not constant_time_equals(invitation.email, email)
        ):
            raise GluonsError("INVALID_TOKEN", "This invitation is invalid or has expired.", status=400)
        invitation.accepted_at = now
        existing = session.execute(
            select(Membership).where(Membership.tenant_id == tenant_id, Membership.user_id == user_id)
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                Membership(
                    id=new_id("mem"),
                    tenant_id=tenant_id,
                    user_id=user_id,
                    role=invitation.role,
                    invited_by=invitation.invited_by,
                )
            )
        elif existing.removed_at is not None:
            existing.role = invitation.role
            existing.removed_at = None
        # An active member keeps their role: an older invitation must not demote the last
        # owner or bypass the checks on role changes.
        role = existing.role if existing is not None else invitation.role
        audit.record(
            session,
            tenant_id=tenant_id,
            category="membership",
            event_type="member.joined",
            actor=user_id,
            resource_type="user",
            resource_id=user_id,
            data={"role": role, "invited_role": invitation.role},
        )


def list_members(principal: Principal) -> list[dict[str, Any]]:
    principal.require("org:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(
            select(Membership, User.email, User.display_name)
            .join(User, User.id == Membership.user_id)
            # The memberships policy also exposes the caller's rows in other tenants.
            .where(Membership.tenant_id == principal.tenant_id, Membership.removed_at.is_(None))
            .order_by(Membership.created_at)
        ).all()
        return [
            {
                "id": m.id,
                "user_id": m.user_id,
                "email": email,
                "display_name": name,
                "role": m.role,
                "approval_tier_limit": m.approval_tier_limit,
            }
            for m, email, name in rows
        ]


def active_owners(session: Session, tenant_id: str) -> int:
    return session.execute(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.role == Role.OWNER.value,
            Membership.removed_at.is_(None),
        )
    ).scalar_one()


def _tenant_member(session: Session, principal: Principal, member_id: str) -> Membership:
    """The memberships policy also shows the caller's own rows in other businesses."""
    member = session.get(Membership, member_id, with_for_update=True)
    if member is None or member.removed_at is not None or member.tenant_id != principal.tenant_id:
        raise not_found("Member")
    return member


_UNSET: Any = object()


def update_member(principal: Principal, member_id: str, *, role: Any = _UNSET, approval_tier_limit: Any = _UNSET) -> None:
    """Apply a role change, an approval-limit change, or both, as one decision.

    Every check runs before anything is written, and both changes commit in one transaction, so a
    refused part (an admin touching an approval limit, a last-owner demotion) never leaves the
    other part applied.
    """
    principal.require("members:manage")
    if role is _UNSET and approval_tier_limit is _UNSET:
        raise validation_failed("Send a role or an approval limit.")
    new_role = None
    if role is not _UNSET:
        if role is None:
            raise validation_failed("Choose one of the listed roles.", field="role")
        new_role = _role(role)
    if approval_tier_limit is not _UNSET:
        if principal.role != Role.OWNER:
            raise forbidden("Only an owner can change approval limits.")
        if approval_tier_limit is not None and approval_tier_limit not in RISK_ORDER:
            raise validation_failed("Choose a risk tier from R0 to R4.", field="approval_tier_limit")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        if new_role is not None:
            # Serialise role changes for the business so two owners cannot demote each other at once.
            session.get(Organization, principal.tenant_id, with_for_update=True)
        member = _tenant_member(session, principal, member_id)
        if new_role is not None:
            _require_grantable(principal, new_role, Role(member.role))
            if member.role == Role.OWNER.value and new_role != Role.OWNER and active_owners(session, principal.tenant_id) <= 1:
                raise conflict("A business needs at least one owner.")
        if new_role is not None and member.role != new_role.value:
            before = member.role
            member.role = new_role.value
            # Invitations they sent do not outlive the authority that sent them.
            cancel_invitations(session, principal, "inviter_lost_authority", Invitation.invited_by == member.user_id,
                                roles=frozenset(Role) - _grantable_roles(new_role))
            audit.record(
                session,
                tenant_id=principal.tenant_id,
                category="membership",
                event_type="member.role_changed",
                actor=principal,
                resource_type="membership",
                resource_id=member_id,
                data={"before": before, "after": new_role.value},
            )
        if approval_tier_limit is not _UNSET and member.approval_tier_limit != approval_tier_limit:
            before_limit = member.approval_tier_limit
            member.approval_tier_limit = approval_tier_limit
            audit.record(
                session,
                tenant_id=principal.tenant_id,
                category="membership",
                event_type="member.approval_limit_changed",
                actor=principal,
                resource_type="membership",
                resource_id=member_id,
                data={"before": before_limit, "after": approval_tier_limit},
            )


def change_member_role(principal: Principal, member_id: str, role: str) -> None:
    update_member(principal, member_id, role=role)


def set_approval_limit(principal: Principal, member_id: str, limit: str | None) -> None:
    """Cap the highest risk tier a member may approve. `None` removes the cap."""
    update_member(principal, member_id, approval_tier_limit=limit)


def remove_member(principal: Principal, member_id: str) -> None:
    principal.require("members:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        session.get(Organization, principal.tenant_id, with_for_update=True)
        member = _tenant_member(session, principal, member_id)
        _require_grantable(principal, Role(member.role))
        if member.role == Role.OWNER.value and active_owners(session, principal.tenant_id) <= 1:
            raise conflict("A business needs at least one owner.")
        member.removed_at = utcnow()
        cancel_invitations(session, principal, "inviter_removed", Invitation.invited_by == member.user_id)
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            category="membership",
            event_type="member.removed",
            actor=principal,
            resource_type="membership",
            resource_id=member_id,
        )
