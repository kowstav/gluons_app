"""Transactional outbox and owner notifications."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from gluons import alert_routing, mail
from gluons.authz import Role
from gluons.config import get_settings
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Membership, Notification, Organization, OutboxEvent, User
from gluons.db.session import system_tx

URGENT_WINDOW = timedelta(days=1)
TRIAL_SAFETY_ALERT = "trial_safety_escalation"
# After this many emails about one kind of thing in an hour, the rest wait in the feed. Safety alerts are never held back.
STORM_LIMIT, STORM_WINDOW, GROUPED = 5, timedelta(hours=1), "alerts_grouped"
IN_FEED_ONLY = datetime(9999, 1, 1, tzinfo=UTC)
NEVER_GROUPED = frozenset({TRIAL_SAFETY_ALERT, "safety_escalation", GROUPED})


class SetPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    launch_plan_id: str
    product: str
    amount: str


class Choice(BaseModel):
    """One answer a post offers. `done` is what the post says after the owner picks it."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=40)
    done: str = Field(min_length=1, max_length=200)
    sets_price: SetPrice | None = None


class Facts(BaseModel):
    """What a post says, as data: the money an order brought in, and the choices it offers."""

    model_config = ConfigDict(extra="forbid")
    sample: bool = False
    amount: str | None = Field(default=None, pattern=r"^\d{1,9}(\.\d{2})?$")
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    orders: int | None = Field(default=None, ge=1)
    designs: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]] = Field(default_factory=list, max_length=3)  # Pictures to show.
    choices: list[Choice] = Field(default_factory=list, max_length=3)


def emit(session: Session, tenant_id: str | None, topic: str, payload: dict[str, Any]) -> None:
    """Must share the transaction of the state change, so neither happens without the other."""
    session.add(OutboxEvent(id=new_id("evt"), tenant_id=tenant_id, topic=topic, payload=payload))


def notify(
    session: Session,
    tenant_id: str,
    *,
    kind: str,
    title: str,
    body: str = "",
    severity: str = "info",
    link: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    recipient_role: Role | None = None,
    deliver_after: datetime | None = None,
    escalate_after: datetime | None = None,
    facts: Facts | None = None,
) -> None:
    custom_route = alert_routing.resolve(session, tenant_id, kind, utcnow()) if severity == "action" else None
    if custom_route is not None:
        recipient_role, deliver_after, escalate_after = custom_route
    if escalate_after is not None and (
        severity != "action" or recipient_role in (None, Role.OWNER)
        or (deliver_after is not None and escalate_after <= deliver_after)
    ):
        raise ValueError("Escalation requires a non-owner action alert and a deadline after scheduled delivery")
    if severity == "action" and escalate_after is None and kind not in NEVER_GROUPED and _too_many(session, tenant_id, kind):
        deliver_after = IN_FEED_ONLY
    session.add(
        Notification(
            id=new_id("ntf"),
            tenant_id=tenant_id,
            kind=kind,
            title=title,
            body=body,
            severity=severity,
            link=link,
            resource_type=resource_type,
            resource_id=resource_id,
            recipient_role=recipient_role,
            deliver_after=deliver_after,
            escalate_after=escalate_after,
            facts=facts.model_dump(mode="json", exclude_none=True) if facts is not None else {},
        )
    )


def notify_once(session: Session, tenant_id: str, *, kind: str, resource_id: str, every: timedelta, **details: Any) -> bool:
    """For a condition that lasts: says it once, and again only when `every` has passed."""
    seen = session.scalar(select(Notification.id).where(Notification.tenant_id == tenant_id, Notification.kind == kind,
                                                        Notification.resource_id == resource_id, Notification.created_at > utcnow() - every).limit(1))
    if seen is None:
        notify(session, tenant_id, kind=kind, resource_id=resource_id, severity="action", **details)
        session.flush()
    return seen is None


def _too_many(session: Session, tenant_id: str, kind: str) -> bool:
    """An outage can stop a hundred tasks at once. The owner needs to know that, not a hundred emails."""
    since = utcnow() - STORM_WINDOW
    recent = session.scalar(select(func.count()).select_from(Notification).where(
        Notification.tenant_id == tenant_id, Notification.kind == kind, Notification.severity == "action", Notification.created_at > since))
    if recent < STORM_LIMIT:
        return False
    told = session.scalar(select(Notification.id).where(Notification.tenant_id == tenant_id, Notification.kind == GROUPED,
                                                        Notification.resource_id == kind, Notification.created_at > since).limit(1))
    if told is None:
        notify(session, tenant_id, kind=GROUPED, title=f"Several alerts at once: {kind.replace('_', ' ').replace('.', ' ')}", severity="action", link="/",
               body=f"More than {STORM_LIMIT} came in within an hour. The rest are in your feed, without an email each.",
               resource_type="alert_kind", resource_id=kind)
        session.flush()
    return True


def email_state(row: Notification) -> str | None:
    """What became of an alert's email, so a missing one is visible where the owner looks."""
    if row.severity != "action" or row.kind == TRIAL_SAFETY_ALERT:
        return None
    if row.delivered_at is not None or row.escalated_at is not None:
        return "sent"
    if row.deliver_after == IN_FEED_ONLY:
        return "grouped"
    now = utcnow()
    due = row.deliver_after or row.created_at
    if due > now:
        return "scheduled"
    if row.acknowledged_at is not None:
        return None
    return "sending" if now - due < timedelta(minutes=15) else "not_sent"


def deliver_urgent(*, limit: int = 50) -> int:
    """Emails eligible staff about urgent work and falls back to eligible owners.

    Record successful sends per recipient so a definite failure for another recipient
    does not replay them. SMTP acceptance and acknowledgement are separate states.
    """
    settings = get_settings()
    allowed = mail.allowed_recipients()
    now = utcnow()
    recipients = select(User.id, User.email).join(Membership, Membership.user_id == User.id).where(
        Membership.removed_at.is_(None), User.disabled_at.is_(None), User.email_verified_at.is_not(None),
    )
    pending = (
        Notification.severity == "action",
        Notification.kind != TRIAL_SAFETY_ALERT,
        func.coalesce(Notification.escalate_after, Notification.deliver_after, Notification.created_at) > now - URGENT_WINDOW,
        Notification.acknowledged_at.is_(None),
        Notification.escalated_at.is_(None),
        or_(Notification.deliver_after.is_(None), Notification.deliver_after <= now),
        or_(Notification.delivered_at.is_(None), Notification.escalate_after <= now),
    )
    if allowed is not None:
        recipients = recipients.where(User.email.in_(allowed))
    # An alert nobody can receive yet must not hold a place in the batch, and neither may one business's backlog.
    reachable = recipients.where(
        Membership.tenant_id == Notification.tenant_id,
        or_(
            Membership.role == func.coalesce(Notification.recipient_role, Role.OWNER),
            and_(Membership.role == Role.OWNER, Notification.escalate_after.is_not(None)),
        ),
    ).exists()
    turn = func.row_number().over(partition_by=Notification.tenant_id, order_by=(Notification.created_at, Notification.id))
    pending_query = (
        select(Notification.id)
        .join(Organization, Organization.id == Notification.tenant_id)
        .where(Organization.deleted_at.is_(None), reachable, *pending)
        .order_by(turn, Notification.created_at)
    )
    with system_tx() as session:
        notification_ids = session.scalars(pending_query.limit(limit)).all()
    sent = 0
    failures: list[Exception] = []
    for notification_id in notification_ids:
        with system_tx() as session:
            row = session.scalar(select(Notification).where(Notification.id == notification_id, *pending)
                                 .with_for_update(skip_locked=True))
            if row is None:
                continue
            business_recipients = recipients.where(Membership.tenant_id == row.tenant_id).order_by(User.id)
            link = f"{settings.public_web_url.rstrip('/')}{row.link or '/'}"
            body = f"{row.title}\n\n{row.body}\n\nOpen Gluons: {link}\n"
            deadline_reached = row.escalate_after is not None and now >= row.escalate_after
            primary_unavailable = False
            if row.delivered_at is None and not deadline_reached:
                primary = session.execute(business_recipients.where(Membership.role == (row.recipient_role or Role.OWNER))).all()
                if _send_alert(row, primary, body, failures):
                    row.delivered_at = now
                    sent += 1
                else:
                    primary_unavailable = not any(user_id in row.emailed_user_ids for user_id, _ in primary)
            if row.escalate_after is not None and (deadline_reached or primary_unavailable):
                fallback = session.execute(business_recipients.where(Membership.role == Role.OWNER)).all()
                if _send_alert(row, fallback, body, failures):
                    row.escalated_at = now
                    row.delivered_at = row.delivered_at or now
                    sent += 1
    if failures:
        raise failures[0]
    return sent


def _send_alert(row: Notification, recipients, body: str, failures: list[Exception]) -> bool:
    """Return whether all current recipients have a confirmed send."""
    emailed = set(row.emailed_user_ids)
    for user_id, address in recipients:
        if user_id in emailed:
            continue
        try:
            safe_subject = " ".join(f"Gluons: {row.title}".replace("\r", " ").replace("\n", " ").split())
            mail.send(address, safe_subject, body)
        except (OSError, ValueError, GluonsError) as exc:
            failures.append(exc)
        else:
            emailed.add(user_id)
    row.emailed_user_ids = sorted(emailed)
    return bool(recipients) and all(user_id in emailed for user_id, _ in recipients)
