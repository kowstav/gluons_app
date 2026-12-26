"""Meta's data deletion callback: a person removed the Gluons app from their Facebook account and asked for deletion.

Gluons keeps no Facebook user ID, name or profile, so nothing is stored under the ID that Meta sends. A WhatsApp number
belongs to a business, and only that business can remove it. The answer says both, and the ID itself is never saved.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from gluons.config import get_settings
from gluons.core import GluonsError, new_id, not_found, utcnow
from gluons.db.models import WebhookInbox
from gluons.db.session import system_tx

PROVIDER = "meta_data_deletion"
MAX_BYTES = 8192


def _decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _person(signed_request: str) -> str:
    secret = get_settings().meta_app_secret
    if not secret:
        raise GluonsError("CONFIGURATION_REQUIRED", "Meta is not configured here.", status=503)
    invalid = GluonsError("WEBHOOK_SIGNATURE_INVALID", "The signed request is invalid.", status=403)
    signature, _, payload = signed_request.partition(".")
    if len(signed_request) > MAX_BYTES or not signature or not payload:
        raise invalid
    try:
        if not hmac.compare_digest(_decode(signature), hmac.digest(secret.encode(), payload.encode(), hashlib.sha256)):
            raise invalid
        body = json.loads(_decode(payload))
    except (binascii.Error, ValueError):
        raise invalid from None
    if not isinstance(body, dict) or str(body.get("algorithm", "")).upper() != "HMAC-SHA256" or not re.fullmatch(r"[0-9]{1,40}", str(body.get("user_id", ""))):
        raise invalid
    return str(body["user_id"])


def receive(signed_request: str) -> dict[str, str]:
    person = _person(signed_request)
    # The same person gets the same code, and the code can't be turned back into their ID without the app secret.
    code = hmac.new((get_settings().meta_app_secret or "").encode(), f"data-deletion:{person}".encode(), hashlib.sha256).hexdigest()[:24]
    with system_tx() as session:
        session.execute(insert(WebhookInbox).values(
            id=new_id("whk"), provider=PROVIDER, event_id=code, event_type="data_deletion", payload_hash=hashlib.sha256(code.encode()).hexdigest(),
            payload={}, status="processed", processed_at=utcnow()).on_conflict_do_nothing(constraint="uq_webhook_provider_event"))
    return {"url": f"{get_settings().public_web_url.rstrip('/')}/data-deletion/{code}", "confirmation_code": code}


def status(code: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{24}", code):
        raise not_found("Request")
    with system_tx() as session:
        row = session.scalar(select(WebhookInbox).where(WebhookInbox.provider == PROVIDER, WebhookInbox.event_id == code))
        if row is None:
            raise not_found("Request")
        return {"confirmation_code": code, "status": "completed", "received_at": row.received_at.isoformat()}
