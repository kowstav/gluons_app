"""Change, renew or recover the authenticator on an account without ever locking its owner out.

Three ways back in, from quickest to slowest:

1. A recovery code. It works like an authenticator code, once.
2. The owner's passkey. Signing in with it already proves a device and a fingerprint, face or PIN.
3. The mailbox alone, after a waiting period. Every message about it carries a link that stops it, and
   using the authenticator stops it too, so someone who only got into the mailbox has to stay unnoticed
   for three days.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

import pyotp
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from gluons import mail, vault
from gluons.authz import Role
from gluons.config import get_settings
from gluons.core import GluonsError, auth_required, conflict, new_id, new_secret_token, token_hash, utcnow
from gluons.db.models import IdentitySession, Membership, OwnerPasskey, User, UserToken
from gluons.db.session import public_tx, user_tx
from gluons.identity import (
    RECENT_SIGN_IN,
    RECOVERY_KIND,
    SessionView,
    _accept_code,
    _consume_totp,
    _new_recovery_codes,
)

logger = logging.getLogger(__name__)

RECOVERY_WAIT = timedelta(hours=72)
# How long a finished wait can still be used before the request lapses.
RECOVERY_WINDOW = timedelta(days=7)
REPLACEMENT_TTL = timedelta(minutes=10)


def _invalid_code() -> GluonsError:
    return GluonsError("AUTH_FAILED", "That code is not valid, or it was already used. Wait for the next one.", status=401)


def _tell(user_email: str, subject: str, body: str) -> None:
    """Notices never undo the change they describe, so a mail outage is logged and the change stands."""
    try:
        mail.send(user_email, subject, body)
    except (OSError, RuntimeError, ValueError, GluonsError):
        logger.warning("account security notice was not delivered", extra={"subject": subject})


def _locked(session: Session, view: SessionView) -> tuple[User, IdentitySession]:
    # User before session, the same order as sign-in and passkey recovery.
    user = session.get(User, view.user_id, with_for_update=True)
    current = session.get(IdentitySession, view.session_id, with_for_update=True)
    now = utcnow()
    if (user is None or user.disabled_at is not None or current is None or current.user_id != view.user_id
            or current.revoked_at is not None or current.expires_at <= now):
        raise auth_required()
    return user, current


def _pending(user: User, current: IdentitySession) -> bool:
    return user.mfa_enabled_at is not None and (
        current.mfa_verified_at is None or current.mfa_verified_at < user.mfa_enabled_at)


def _recent(current: IdentitySession, method: str) -> bool:
    return current.authentication_method == method and timedelta(0) <= utcnow() - current.created_at <= RECENT_SIGN_IN


def _open_request(session: Session, user_id: str) -> UserToken | None:
    return session.scalar(select(UserToken).where(
        UserToken.user_id == user_id, UserToken.kind == RECOVERY_KIND, UserToken.used_at.is_(None),
        UserToken.expires_at > utcnow()).order_by(UserToken.created_at.desc()).limit(1).with_for_update())


def _ready_at(request: UserToken) -> datetime:
    return request.expires_at - RECOVERY_WINDOW


def status(view: SessionView) -> dict[str, Any]:
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        pending = _pending(user, current)
        request = _open_request(session, user.id)
        enrolled = user.mfa_enabled_at is not None
        return {
            "enabled": enrolled,
            "enabled_at": user.mfa_enabled_at.isoformat() if enrolled else None,
            "recovery_codes_left": len(user.mfa_recovery_hashes) if enrolled and not pending else None,
            "passkey_can_reset": enrolled and _recent(current, "passkey"),
            "has_passkey": session.get(OwnerPasskey, user.id) is not None,
            "mailbox_proved": _recent(current, "email_code"),
            "recovery": None if request is None else {
                "ready_at": _ready_at(request).isoformat(), "expires_at": request.expires_at.isoformat(),
                "ready": _ready_at(request) <= utcnow()},
        }


def _authorize_change(user: User, current: IdentitySession, code: str | None) -> bool:
    """A fresh code, or a passkey sign-in from the last few minutes. False means a wrong code was counted."""
    if user.mfa_enabled_at is None:
        raise conflict("Two-step verification is not on.")
    if code:
        # A password alone must not be able to try codes here: the sign-in page has its own limits.
        if _pending(user, current):
            raise auth_required("Enter your verification code to finish signing in first.")
        return _accept_code(user, code, utcnow())
    if _recent(current, "passkey"):
        return True
    raise GluonsError("PROOF_REQUIRED", "Enter a code, or sign in again with your passkey.", status=403)


def _remove(session: Session, user: User, current: IdentitySession) -> None:
    now = utcnow()
    user.mfa_secret_ref = user.mfa_enabled_at = user.mfa_last_step = None
    user.mfa_recovery_hashes = []
    user.failed_logins, user.locked_until = 0, None
    current.mfa_verified_at = None
    session.execute(update(UserToken).where(UserToken.user_id == user.id, UserToken.kind == RECOVERY_KIND,
                                            UserToken.used_at.is_(None)).values(used_at=now))
    session.execute(update(IdentitySession).where(IdentitySession.user_id == user.id, IdentitySession.id != current.id,
                                                  IdentitySession.revoked_at.is_(None)).values(revoked_at=now))


def tell_turned_on(address: str) -> None:
    _tell(address, "Your Gluons authenticator is on", "Two-step verification with an authenticator now protects your Gluons "
          "account. Keep the recovery codes somewhere safe. If this was not you, sign in with an email code and start "
          "account recovery.")


def renew_recovery_codes(view: SessionView, code: str) -> list[str]:
    """Replaces every earlier recovery code."""
    codes: list[str] = []
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        if accepted := _authorize_change(user, current, code):
            codes = _new_recovery_codes(user)
            address = user.email
    if not accepted:
        raise _invalid_code()
    _tell(address, "New Gluons recovery codes", "New recovery codes were created for your Gluons account, and the old ones "
          "stopped working. If this was not you, sign in, end your other sessions and change your authenticator.")
    return codes


def _owner_needs_factor(session: Session, user_id: str) -> bool:
    return get_settings().mfa_required_for_owners and session.scalar(select(Membership.id).where(
        Membership.user_id == user_id, Membership.role == Role.OWNER.value, Membership.removed_at.is_(None)).limit(1)) is not None


def turn_off(view: SessionView, code: str | None) -> None:
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        # With a passkey the owner still has a second factor. Without one they would lose access to the business.
        if code and _owner_needs_factor(session, user.id) and session.get(OwnerPasskey, user.id) is None:
            raise conflict("Owners need a second sign-in step here. Change the authenticator, or add a passkey first.")
        accepted = _authorize_change(user, current, code)
        address = user.email
        if accepted:
            _remove(session, user, current)
    if not accepted:
        raise _invalid_code()
    _tell(address, "Your Gluons authenticator was turned off",
          "Two-step verification with an authenticator is now off for your Gluons account, and your other sessions were "
          "signed out. If this was not you, sign in with an email code, end other sessions and set it up again.")


def begin_replacement(view: SessionView, code: str | None) -> dict[str, str]:
    """The old authenticator keeps working until a code from the new one arrives."""
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        accepted = _authorize_change(user, current, code)
        address, enabled = user.email, user.mfa_enabled_at
    if not accepted or enabled is None:
        raise _invalid_code()
    secret = pyotp.random_base32()
    ticket = vault.seal_global(f"mfa-replacement:{view.user_id}:{view.session_id}", json.dumps(
        {"secret": secret, "replaces": enabled.isoformat(), "until": (utcnow() + REPLACEMENT_TTL).isoformat()}))
    return {"secret": secret, "otpauth_uri": pyotp.TOTP(secret).provisioning_uri(name=address, issuer_name="Gluons"),
            "ticket": ticket}


def confirm_replacement(view: SessionView, ticket: str, code: str) -> list[str]:
    stale = GluonsError("REPLACEMENT_EXPIRED", "This change has expired. Start it again.", status=409)
    try:
        opened = json.loads(vault.open_global(f"mfa-replacement:{view.user_id}:{view.session_id}", ticket))
        secret, replaces, until = opened["secret"], opened["replaces"], datetime.fromisoformat(opened["until"])
    except Exception:  # noqa: BLE001 - any unreadable ticket is the same stale answer
        raise stale from None
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        now = utcnow()
        # Once used, the ticket names an authenticator that is no longer the current one.
        if until <= now or user.mfa_enabled_at is None or user.mfa_enabled_at.isoformat() != replaces:
            raise stale
        user.mfa_last_step = None
        if not _consume_totp(user, secret, code, now):
            raise _invalid_code()
        user.mfa_secret_ref = vault.seal_global(f"mfa:{user.id}", secret)
        user.mfa_enabled_at = current.mfa_verified_at = now
        codes = _new_recovery_codes(user)
        address = user.email
    _tell(address, "Your Gluons authenticator was changed",
          "A new authenticator now protects your Gluons account. Other browsers need a code from it. If this was not you, "
          "sign in with an email code and start account recovery.")
    return codes


def request_recovery(view: SessionView) -> dict[str, Any]:
    """Starts the wait. Asking again while one is open neither restarts nor shortens it."""
    raw = None
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        if user.mfa_enabled_at is None:
            raise conflict("Two-step verification is not on.")
        if not _recent(current, "email_code"):
            raise GluonsError("EMAIL_REAUTH_REQUIRED", "Sign in again with an email code to start account recovery.", status=403)
        request = _open_request(session, user.id)
        if request is None:
            raw = new_secret_token()
            now = utcnow()
            request = UserToken(id=new_id("utk"), user_id=user.id, kind=RECOVERY_KIND, token_hash=token_hash(raw),
                                created_at=now, expires_at=now + RECOVERY_WAIT + RECOVERY_WINDOW)
            session.add(request)
        ready, address = _ready_at(request), user.email
    if raw is not None:
        web = get_settings().public_web_url
        try:
            mail.send(address, "Someone asked to remove your Gluons authenticator",
                      "Account recovery was started for your Gluons account because the authenticator is not available. "
                      f"It can be finished with an email code after {ready:%B %d, %Y %H:%M} UTC.\n\n"
                      f"If this was not you, stop it now: {web}/stop-recovery?token={raw}\n\n"
                      "Entering an authenticator code or a recovery code also stops it.")
        except (OSError, RuntimeError, ValueError):
            # The wait only protects the owner if they hear about it, so without the message it never starts.
            with user_tx(view.user_id) as session:
                session.execute(update(UserToken).where(UserToken.token_hash == token_hash(raw)).values(used_at=utcnow()))
            raise GluonsError("EMAIL_DELIVERY_UNAVAILABLE", "Email delivery is unavailable. Try again later.", status=503) from None
    return {"ready_at": ready.isoformat(), "ready": ready <= utcnow()}


def stop_recovery(raw_token: str) -> bool:
    """From the link in the message. It only ever stops a request, so it needs no sign-in.
    False means the request was already closed, which includes a recovery that has finished."""
    with public_tx() as session:
        row = session.scalar(select(UserToken).where(UserToken.token_hash == token_hash(raw_token),
                                                     UserToken.kind == RECOVERY_KIND).with_for_update())
        if row is None or row.expires_at <= utcnow():
            raise GluonsError("INVALID_TOKEN", "This link is invalid or has expired.", status=400)
        open_until_now = row.used_at is None
        row.used_at = row.used_at or utcnow()
    return open_until_now


def stop_own_recovery(view: SessionView) -> None:
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        if _pending(user, current):
            raise auth_required("Finish signing in first.")
        session.execute(update(UserToken).where(UserToken.user_id == user.id, UserToken.kind == RECOVERY_KIND,
                                                UserToken.used_at.is_(None)).values(used_at=utcnow()))


def finish_recovery(view: SessionView) -> None:
    with user_tx(view.user_id) as session:
        user, current = _locked(session, view)
        if not _recent(current, "email_code"):
            raise GluonsError("EMAIL_REAUTH_REQUIRED", "Sign in again with an email code to finish account recovery.", status=403)
        request = _open_request(session, user.id)
        if request is None or user.mfa_enabled_at is None:
            raise conflict("There is no open account recovery.")
        # A request made for an earlier authenticator says nothing about the one in use now.
        if request.created_at < user.mfa_enabled_at:
            raise conflict("There is no open account recovery.")
        if _ready_at(request) > utcnow():
            raise GluonsError("RECOVERY_WAITING", "Account recovery is not ready yet.", status=409,
                              details={"ready_at": _ready_at(request).isoformat()})
        _remove(session, user, current)
        address = user.email
    _tell(address, "Your Gluons account recovery is finished",
          "The lost authenticator was removed from your Gluons account and your other sessions were signed out. "
          "Set up a new authenticator or a passkey next.")
