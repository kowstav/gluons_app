"""Business-owned email routing rules for supported operational alerts."""
from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from gluons import audit
from gluons.authz import Principal, Role
from gluons.core import not_found
from gluons.db.models import Organization
from gluons.db.session import tenant_tx
from gluons.runtime.state import check_version

AlertKind = Literal["gmail_attachment_review", "anomaly_spend_spike", "anomaly_failed_events"]
EVENTS = {
    "gmail_attachment_review": "Order email attachment needs review",
    "anomaly_spend_spike": "Recorded spending rose unexpectedly",
    "anomaly_failed_events": "Multiple workflow runs failed",
}


class QuietHours(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    end: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    timezone: str = Field(min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def zone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use a recognized timezone name.") from exc
        return value

    @model_validator(mode="after")
    def distinct_times(self):
        if self.start == self.end:
            raise ValueError("Choose different start and end times.")
        return self

    def next_delivery(self, now: datetime) -> datetime:
        zone = ZoneInfo(self.timezone)
        local = now.astimezone(zone)
        begin, end = time.fromisoformat(self.start), time.fromisoformat(self.end)
        clock = local.time()
        overnight = begin > end
        inside = (clock >= begin or clock < end) if overnight else begin <= clock < end
        if not inside:
            return now
        day = local.date() + timedelta(days=int(overnight and clock >= begin))
        finish = datetime.combine(day, end, zone)
        # Prefer the later valid time if daylight saving repeats the end of quiet hours.
        later = finish.replace(fold=1).astimezone(UTC)
        due = finish.astimezone(UTC)
        if later.astimezone(zone).replace(tzinfo=None) == finish.replace(tzinfo=None):
            due = max(due, later)
        return max(due, now)


class AlertRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient_role: Literal[Role.OWNER, Role.ADMIN, Role.OPERATOR, Role.APPROVER]
    acknowledge_within_minutes: int = Field(default=30, ge=5, le=240, strict=True)
    quiet_hours: QuietHours | None = None


def _view(org: Organization) -> dict:
    return {"version": org.version, "events": EVENTS, "rules": org.alert_rules,
            "scope": "New operational alerts use verified business-member email addresses."}


def current(principal: Principal) -> dict:
    principal.require("alerts:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as db:
        org = db.get(Organization, principal.tenant_id)
        if org is None:
            raise not_found("Business")
        return _view(org)


def configure(principal: Principal, kind: AlertKind, rule: AlertRule | None, expected_version: int) -> dict:
    from gluons.assist import require_active

    principal.require("alerts:manage")
    require_active(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as db:
        org = db.get(Organization, principal.tenant_id, with_for_update=True)
        if org is None or org.deleted_at is not None or kind not in EVENTS:
            raise not_found("Business alert")
        rules = dict(org.alert_rules)
        updated = rule.model_dump(mode="json") if rule else None
        if rules.get(kind) == updated:
            return _view(org)
        check_version(org.version, expected_version)
        if updated is None:
            rules.pop(kind)
        else:
            rules[kind] = updated
        org.alert_rules = rules
        org.version += 1
        audit.record(db, tenant_id=principal.tenant_id, category="organization",
                     event_type="organization.alert_routing_changed", actor=principal,
                     resource_type="organization", resource_id=org.id, data={"kind": kind, "rule": updated})
        return _view(org)


def resolve(session: Session, tenant_id: str, kind: str, now: datetime) -> tuple[Role, datetime, datetime | None] | None:
    if kind not in EVENTS:
        return None
    org = session.get(Organization, tenant_id)
    raw = org.alert_rules.get(kind) if org and not org.deleted_at else None
    if raw is None:
        return None
    rule = AlertRule.model_validate(raw)
    due = rule.quiet_hours.next_delivery(now) if rule.quiet_hours else now
    deadline = due + timedelta(minutes=rule.acknowledge_within_minutes) if rule.recipient_role != Role.OWNER else None
    return rule.recipient_role, due, deadline
