"""Alerts to the Gluons app on a person's own iPhone, iPad or Mac, through Apple's push service.

Push is a second way to hear about the alerts that `events.deliver_urgent` already emails. It follows
the same routing, quiet hours, escalation and storm limits, and it never replaces the email: Apple
does not promise delivery. An alert carries its title and where to open it. The body, which may quote
a customer, stays in Gluons.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import all_, and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from gluons import events, mail
from gluons.authz import Role
from gluons.config import Settings, get_settings
from gluons.core import GluonsError, auth_required, new_id, utcnow
from gluons.db.models import AppDevice, IdentitySession, Membership, Notification, Organization, User
from gluons.db.session import system_tx, user_tx
from gluons.identity import SessionView

logger = logging.getLogger("gluons.push")

HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
# Apple refuses a provider token older than an hour and complains about one replaced within 20 minutes.
PROVIDER_TOKEN_SECONDS = 45 * 60
# Apple says the device is gone. Any other refusal is about Gluons' own setup, so the device is kept.
GONE = frozenset({"BadDeviceToken", "Unregistered", "ExpiredToken"})
SIGNED_OUT_TEXT = "Something needs you. Sign in to see it."
_provider_token: tuple[str, float, str] | None = None


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^(?:[0-9a-f]{2}){32,100}$")
    platform: Literal["ios", "macos"]
    # Builds run from Xcode use Apple's sandbox. TestFlight, App Store and notarized builds use production.
    environment: Literal["sandbox", "production"]
    app_version: str = Field(min_length=1, max_length=40, pattern=r"^[0-9A-Za-z .()+-]+$")


def available() -> bool:
    return get_settings().push_transport != "off"


def _require_signed_in(view: SessionView) -> None:
    if view.mfa_pending:
        raise auth_required("Enter your verification code to finish signing in first.")


def status(view: SessionView) -> dict[str, bool]:
    _require_signed_in(view)
    with user_tx(view.user_id) as session:
        found = session.scalar(select(AppDevice.id).where(AppDevice.session_id == view.session_id))
        return {"available": available(), "registered": found is not None}


def register(view: SessionView, body: Registration) -> dict[str, bool]:
    """One device for each sign-in. Opening the app again refreshes the token Apple gave it."""
    _require_signed_in(view)
    if not available():
        raise GluonsError("PUSH_UNAVAILABLE", "This Gluons server doesn't send alerts to devices yet. You still get them by email.",
                          status=503)
    values = {"push_token": body.token, "platform": body.platform, "environment": body.environment,
              "app_version": body.app_version, "registered_at": utcnow()}
    with user_tx(view.user_id) as session:
        session.execute(insert(AppDevice).values(id=new_id("dev"), user_id=view.user_id, session_id=view.session_id, **values)
                        .on_conflict_do_update(index_elements=[AppDevice.session_id], set_=values))
    return {"available": True, "registered": True}


def unregister(view: SessionView) -> dict[str, bool]:
    with user_tx(view.user_id) as session:
        session.execute(delete(AppDevice).where(AppDevice.session_id == view.session_id))
    return {"available": available(), "registered": False}


# --- Delivery ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Alert:
    notification_id: str
    device_id: str
    token: str
    environment: str
    payload: dict[str, Any]


class DeviceGone(Exception):
    """Apple says this app install no longer exists."""


class PushRefused(Exception):
    """Apple refused the request for a reason that is not about the device."""


def _newer():  # type: ignore[no-untyped-def]
    """The same device registered again later, by this person or by whoever signed in after them."""
    later = aliased(AppDevice)
    return select(later.id).where(later.push_token == AppDevice.push_token, later.id != AppDevice.id,
                                  or_(later.registered_at > AppDevice.registered_at,
                                      and_(later.registered_at == AppDevice.registered_at, later.id > AppDevice.id))).exists()


def _due(now: datetime):  # type: ignore[no-untyped-def]
    """Every alert and device that belong together and have not met yet. Matches `events.deliver_urgent`."""
    allowed = mail.allowed_recipients()
    query = (
        select(Notification.id.label("notification_id"), AppDevice.id.label("device_id"), AppDevice.push_token, AppDevice.environment,
               Notification.tenant_id, Notification.title, Notification.link, Organization.name.label("business"),
               (IdentitySession.expires_at > now).label("signed_in"))
        .join(Organization, Organization.id == Notification.tenant_id)
        .join(Membership, Membership.tenant_id == Notification.tenant_id)
        .join(User, User.id == Membership.user_id)
        .join(AppDevice, AppDevice.user_id == User.id)
        .join(IdentitySession, IdentitySession.id == AppDevice.session_id)
        .where(
            Notification.severity == "action",
            Notification.kind != events.TRIAL_SAFETY_ALERT,
            Notification.acknowledged_at.is_(None),
            func.coalesce(Notification.deliver_after, Notification.created_at) <= now,
            func.coalesce(Notification.escalate_after, Notification.deliver_after, Notification.created_at) > now - events.URGENT_WINDOW,
            Organization.deleted_at.is_(None),
            Membership.removed_at.is_(None),
            User.disabled_at.is_(None),
            or_(Membership.role == func.coalesce(Notification.recipient_role, Role.OWNER),
                and_(Membership.role == Role.OWNER, Notification.escalate_after <= now)),
            # Ending a sign-in ends its alerts at once. One that only timed out still says something is waiting.
            IdentitySession.revoked_at.is_(None),
            # A device added today should not ring for what happened yesterday.
            AppDevice.created_at <= Notification.created_at,
            AppDevice.id != all_(Notification.pushed_device_ids),
            ~_newer(),
        )
    )
    return query if allowed is None else query.where(User.email.in_(allowed))


def _payload(row: Any) -> dict[str, Any]:
    link = row.link if row.link and row.link.startswith("/") and not row.link.startswith("//") and len(row.link) <= 500 else "/"
    # Someone whose sign-in ran out sees that something waits, and nothing about what.
    alert = {"title": row.business, "body": row.title} if row.signed_in else {"title": "Gluons", "body": SIGNED_OUT_TEXT}
    return {"aps": {"alert": alert, "sound": "default", "thread-id": row.tenant_id},
            "gluons": {"organization_id": row.tenant_id, "notification_id": row.notification_id, "link": link}}


def deliver(*, limit: int = 200, send: Callable[[Alert], None] | None = None) -> int:
    """Send each waiting alert to each device once. A definite failure is tried again on the next pass."""
    if not available():
        return 0
    if send is not None:
        return _deliver(send, limit)
    settings = get_settings()
    if settings.push_transport == "file":
        return _deliver(_write_file, limit)
    if not settings.apns_private_key:
        raise RuntimeError("GLUONS_APNS_PRIVATE_KEY is required on the worker when GLUONS_PUSH_TRANSPORT=apns")
    # Apple accepts HTTP/2 only, and asks senders to keep one connection open for a whole batch.
    with httpx.Client(http2=True, timeout=httpx.Timeout(15, connect=10)) as client:
        return _deliver(lambda alert: _send_to_apple(client, settings, alert), limit)


def _deliver(send: Callable[[Alert], None], limit: int) -> int:
    now = utcnow()
    due = _due(now).subquery()
    # One business's backlog must not hold up another's.
    turn = func.row_number().over(partition_by=due.c.tenant_id, order_by=(due.c.notification_id, due.c.device_id))
    with system_tx() as session:
        waiting = session.execute(select(due.c.notification_id, due.c.device_id).order_by(turn).limit(limit)).all()
    sent, failures = 0, []
    for notification_id, device_id in waiting:
        with system_tx() as session:
            notification = session.scalar(select(Notification).where(Notification.id == notification_id).with_for_update(skip_locked=True))
            if notification is None:
                continue
            # Read again under the lock: another worker may have sent it, or the person may have signed out.
            row = session.execute(_due(now).where(Notification.id == notification_id, AppDevice.id == device_id)).one_or_none()
            if row is None:
                continue
            try:
                send(Alert(notification_id, device_id, row.push_token, row.environment, _payload(row)))
            except DeviceGone:
                session.execute(delete(AppDevice).where(AppDevice.id == device_id))
                continue
            except (httpx.HTTPError, OSError, PushRefused) as exc:
                failures.append(exc)
                continue
            notification.pushed_device_ids = [*notification.pushed_device_ids, device_id]
            sent += 1
    if failures:
        # Apple's own code, such as InvalidProviderToken, says what to fix. A network error's text can hold a device's address.
        first = failures[0]
        logger.warning("alerts not pushed", extra={"count": len(failures), "reason": str(first) if isinstance(first, PushRefused) else type(first).__name__})
        raise failures[0]
    return sent


def _write_file(alert: Alert) -> None:
    """Local work only. `xcrun simctl push booted <bundle id> <file>` shows one on a simulator."""
    folder = Path(get_settings().push_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{alert.notification_id}-{alert.device_id}.apns").write_text(
        json.dumps({**alert.payload, "Simulator Target Bundle": get_settings().apple_bundle_id or ""}), encoding="utf-8")


def _authorization(settings: Settings) -> str:
    global _provider_token
    now = time.time()
    if _provider_token is None or _provider_token[0] != settings.apns_key_id or now - _provider_token[1] > PROVIDER_TOKEN_SECONDS:
        signed = jwt.encode({"iss": settings.apple_team_id, "iat": int(now)}, str(settings.apns_private_key).replace("\\n", "\n"),
                            algorithm="ES256", headers={"kid": settings.apns_key_id})
        _provider_token = (settings.apns_key_id or "", now, signed)
    return f"bearer {_provider_token[2]}"


def _send_to_apple(client: httpx.Client, settings: Settings, alert: Alert) -> None:
    # The same alert always has the same id, so a repeat after a crash replaces the first instead of adding a second.
    message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"gluons:{alert.notification_id}:{alert.device_id}"))
    response = client.post(f"{HOSTS[alert.environment]}/3/device/{alert.token}", json=alert.payload, headers={
        "authorization": _authorization(settings), "apns-topic": settings.apple_bundle_id or "", "apns-push-type": "alert",
        "apns-priority": "10", "apns-expiration": str(int((utcnow() + timedelta(days=1)).timestamp())),
        "apns-id": message_id, "apns-collapse-id": alert.notification_id})
    if response.status_code == 200:
        return
    try:
        reason = str(response.json().get("reason", ""))[:60]
    except (ValueError, AttributeError):
        reason = ""
    if response.status_code == 410 or reason in GONE:
        raise DeviceGone(reason)
    raise PushRefused(f"Apple refused an alert: {response.status_code} {reason}".strip())


def purge_replaced() -> int:
    """Drop a device's older registrations. The rest go when their sign-in is purged."""
    with system_tx() as session:
        return session.execute(delete(AppDevice).where(_newer()).execution_options(synchronize_session=False)).rowcount
