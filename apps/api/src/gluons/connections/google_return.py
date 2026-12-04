"""Carry the Gmail OAuth return across Gluons hosts with a short-lived sealed ticket."""
from __future__ import annotations

import base64
import hmac
import json
from secrets import token_bytes
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gluons.config import get_settings
from gluons.core import GluonsError, utcnow

PURPOSE = b"gluons:gmail-browser-return:v1"
TICKET_TTL_SECONDS = 120


def browser_proxy_enabled() -> bool:
    # The hosted web build enables its /api rewrite for direct Cloud Run origins.
    host = urlsplit(get_settings().public_web_url).hostname or ""
    return host.endswith(".run.app")


def _cipher() -> AESGCM:
    settings = get_settings()
    key = hmac.digest(settings.key_bytes(settings.signing_key_b64), PURPOSE, "sha256")
    return AESGCM(key)


def _invalid() -> GluonsError:
    return GluonsError("OAUTH_STATE_INVALID", "This authorization return is invalid or expired. Start again.", status=400)


def seal(state: str, code: str | None, error: str | None) -> str:
    if any(value is not None and (not value.isascii() or not value.isprintable()) for value in (state, code, error)):
        raise _invalid()
    data = json.dumps([int(utcnow().timestamp()) + TICKET_TTL_SECONDS, state, code, error], separators=(",", ":")).encode()
    nonce = token_bytes(12)
    return base64.urlsafe_b64encode(nonce + _cipher().encrypt(nonce, data, PURPOSE)).decode()


def unseal(ticket: str) -> tuple[str, str | None, str | None]:
    try:
        raw = base64.b64decode(ticket, altchars=b"-_", validate=True)
        expires, state, code, error = json.loads(_cipher().decrypt(raw[:12], raw[12:], PURPOSE))
    except (ValueError, InvalidTag):
        raise _invalid() from None
    if utcnow().timestamp() >= expires:
        raise _invalid()
    return state, code, error
