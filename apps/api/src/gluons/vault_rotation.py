"""Moves every stored credential to the current encryption key, so an old key version can be retired.

Only the small data key of each secret is unwrapped and wrapped again. The credential itself stays encrypted. A secret
that can't be opened is left exactly as it is and counted, because writing over it would lose it for good. Each secret is
one short transaction, so a stopped run loses nothing and the next one carries on.

Cloud KMS makes a new key version on its own schedule and keeps old ones working. Retiring an old version is a person's
decision, and `status` says when nothing needs it any more.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gluons import vault
from gluons.core import utcnow
from gluons.db.models import ExternalIdentityIntent, Job, ShopifyInstall, User, VaultSecret
from gluons.db.session import public_tx, system_tx
from gluons.runtime import worker

log = logging.getLogger("gluons.vault_rotation")

ROTATE = "vault.rotate"
EVERY_SECONDS = 86400
PER_RUN = 2000


def current_ref() -> str:
    """The key version that new secrets get now."""
    return vault.key_provider().wrap(b"\0" * 32, b"rotation-check")[1]


def _old_secrets(ref: str) -> Any:
    return VaultSecret.destroyed_at.is_(None) & (VaultSecret.kek_ref != ref)


def _old_codes(ref: str) -> Any:
    return User.mfa_secret_ref.is_not(None) & ~User.mfa_secret_ref.contains(f'"k": "{ref}"', autoescape=True)


def _short_lived(session: Session) -> int:
    """Sign-ins and store installs under way. They expire by themselves and are never moved."""
    now = utcnow()
    intents = session.scalar(select(func.count()).select_from(ExternalIdentityIntent).where(
        ExternalIdentityIntent.used_at.is_(None), ExternalIdentityIntent.expires_at > now)) or 0
    installs = session.scalar(select(func.count()).select_from(ShopifyInstall).where(
        ShopifyInstall.credential_sealed.is_not(None), ShopifyInstall.expires_at > now)) or 0
    return intents + installs


def status() -> dict[str, Any]:
    ref = current_ref()
    with system_tx() as session:
        secrets = session.scalar(select(func.count()).select_from(VaultSecret).where(_old_secrets(ref))) or 0
    with public_tx() as session:
        codes = session.scalar(select(func.count()).select_from(User).where(_old_codes(ref))) or 0
        waiting = _short_lived(session)
    return {"current_key": ref, "credentials_on_an_older_key": secrets, "authenticators_on_an_older_key": codes,
            "sign_ins_under_way": waiting, "older_keys_can_be_retired": not (secrets or codes or waiting)}


def _move_secret(ref: str, after: str) -> tuple[str, bool] | None:
    """The next secret on an older key, and whether it moved. None when there is nothing left."""
    with system_tx() as session:
        row = session.scalar(select(VaultSecret).where(_old_secrets(ref), VaultSecret.id > after)
                             .order_by(VaultSecret.id).limit(1).with_for_update(skip_locked=True))
        if row is None:
            return None
        try:
            row.wrapped_dek, row.kek_ref = vault.rewrap(vault.key_provider(), row.wrapped_dek, vault.secret_aad(row.tenant_id, row.id))
        except Exception as exc:
            log.error("stored credential can't be opened, so it was left alone", extra={"secret_id": row.id, "error": type(exc).__name__})
            return row.id, False
        return row.id, True


def _move_code(ref: str, after: str) -> tuple[str, bool] | None:
    with public_tx() as session:
        user = session.scalar(select(User).where(_old_codes(ref), User.id > after)
                              .order_by(User.id).limit(1).with_for_update(skip_locked=True))
        if user is None or user.mfa_secret_ref is None:
            return None
        try:
            user.mfa_secret_ref = vault.rewrap_global(vault.key_provider(), f"mfa:{user.id}", user.mfa_secret_ref)
        except Exception as exc:
            log.error("authenticator secret can't be opened, so it was left alone", extra={"user_id": user.id, "error": type(exc).__name__})
            return user.id, False
        return user.id, True


def rotate(limit: int = PER_RUN) -> dict[str, Any]:
    ref, moved, unreadable = current_ref(), 0, 0
    for step in (_move_secret, _move_code):
        after = ""
        while moved + unreadable < limit and (found := step(ref, after)) is not None:
            after, done = found
            moved, unreadable = moved + done, unreadable + (not done)
    return {**status(), "moved": moved, "unreadable": unreadable}


@worker.handler(ROTATE)
def _rotate(job: Job, worker_id: str) -> None:
    report = rotate()
    if report["moved"] or report["unreadable"]:
        log.info("encryption keys rotated", extra={key: report[key] for key in ("moved", "unreadable", "older_keys_can_be_retired")})


worker.PERIODIC[ROTATE] = EVERY_SECONDS
