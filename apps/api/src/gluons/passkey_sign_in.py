"""Start and verify a browser-bound WebAuthn sign-in ceremony."""
from __future__ import annotations

import json
import re
import secrets
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.orm import Session
from webauthn import base64url_to_bytes, generate_authentication_options, options_to_json, verify_authentication_response
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import UserVerificationRequirement

from gluons import identity, passkeys
from gluons.core import new_id, token_hash, utcnow
from gluons.db.models import OwnerPasskey, PasskeySignInChallenge, User
from gluons.db.session import public_tx

BROWSER_COOKIE = "gluons_passkey_sign_in"
CHALLENGE_SECONDS = int(passkeys.CHALLENGE_TTL.total_seconds())
_USER_ID = re.compile(r"usr_[a-f0-9]{24}")


def _bind(session: Session, challenge_id: str, browser: str) -> str:
    digest = token_hash(browser)
    session.execute(text("SELECT set_config('app.passkey_sign_in_challenge', :challenge, true), "
                         "set_config('app.passkey_sign_in_browser', :browser, true)"),
                    {"challenge": challenge_id, "browser": digest})
    return digest


def begin(browser: str) -> dict[str, Any]:
    _, rp_id = passkeys._relying_party()
    challenge_id = new_id("wac")
    challenge = secrets.token_bytes(32)
    with public_tx() as session:
        digest = _bind(session, challenge_id, browser)
        session.add(PasskeySignInChallenge(id=challenge_id, browser_hash=digest, challenge=challenge,
                                           expires_at=utcnow() + passkeys.CHALLENGE_TTL))
    options = generate_authentication_options(rp_id=rp_id, challenge=challenge,
                                               user_verification=UserVerificationRequirement.REQUIRED)
    return {"challenge_id": challenge_id, "options": json.loads(options_to_json(options))}


def finish(browser: str, proof: passkeys.Proof, *, ip: str | None, user_agent: str | None) -> identity.IssuedSession:
    origin, rp_id = passkeys._relying_party()
    if not browser or len(browser) != 43:
        raise passkeys._invalid()
    try:
        passkeys._check_browser_data(proof.credential)
        handle = proof.credential["response"]["userHandle"]
        if not isinstance(handle, str) or not 1 <= len(handle) <= 90:
            raise passkeys._invalid()
        user_id = base64url_to_bytes(handle).decode("ascii")
        if _USER_ID.fullmatch(user_id) is None:
            raise passkeys._invalid()
    except (KeyError, TypeError, ValueError):
        raise passkeys._invalid() from None
    with public_tx() as session:
        _bind(session, proof.challenge_id, browser)
        row = session.get(PasskeySignInChallenge, proof.challenge_id, with_for_update=True)
        now = utcnow()
        if row is None or row.used_at is not None or row.expires_at <= now:
            raise passkeys._invalid()
        # The handle only selects a candidate credential. It grants no session or business authority.
        session.execute(text("SELECT set_config('app.user_id', :user, true)"), {"user": user_id})
        user = session.get(User, user_id, with_for_update=True)
        key = session.get(OwnerPasskey, user_id, with_for_update=True)
        # Not the password lockout: a passkey cannot be guessed, and strangers can trigger that one.
        if key is None or user is None or user.disabled_at or not user.email_verified_at:
            raise passkeys._invalid()
        try:
            verified = verify_authentication_response(
                credential=proof.credential, expected_challenge=row.challenge, expected_origin=origin,
                expected_rp_id=rp_id, credential_public_key=key.public_key,
                credential_current_sign_count=key.sign_count, require_user_verification=True,
            )
        except (WebAuthnException, KeyError, TypeError, ValueError):
            raise passkeys._invalid() from None
        if verified.credential_id != key.credential_id:
            raise passkeys._invalid()
        row.used_at = key.last_used_at = now
        key.sign_count = verified.new_sign_count
        return identity._create_session(session, user, ip, user_agent, authentication_method="passkey")


def purge_expired() -> int:
    with public_tx() as session:
        session.execute(text("SELECT set_config('app.passkey_sign_in_cleanup', '1', true)"))
        return session.execute(delete(PasskeySignInChallenge).where(PasskeySignInChallenge.expires_at <= utcnow())).rowcount
