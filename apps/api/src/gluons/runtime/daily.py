"""Runs at a time of day in the business's own time zone, so "7:30" stays 7:30 when the clocks change."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from gluons.core import validation_failed

CATCH_UP = timedelta(hours=6)  # After an outage, a morning run still happens. A run from last night doesn't.


def check(trigger: dict[str, Any]) -> None:
    if set(trigger) - {"kind", "at", "weekdays"} or not isinstance(trigger.get("at"), str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", trigger["at"]):
        raise validation_failed("A daily trigger needs a time such as 07:30.")
    days = trigger.get("weekdays")
    if days is not None and (not isinstance(days, list) or not 1 <= len(days) <= 7 or any(type(day) is not int or not 0 <= day <= 6 for day in days)):
        raise validation_failed("Choose weekdays from 0 for Monday to 6 for Sunday.")


def due(trigger: dict[str, Any], timezone: str | None, now: datetime, since: datetime) -> str | None:
    """The local date and time of the run that is due now, or None. Asking again on the same day gives the same answer."""
    zone = ZoneInfo(timezone or "UTC")
    hour, minute = map(int, trigger["at"].split(":"))
    today = now.astimezone(zone).date()
    for day in (today, today - timedelta(days=1)):  # Yesterday matters for a run late in the evening.
        if trigger.get("weekdays") and day.weekday() not in trigger["weekdays"]:
            continue
        moment = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).astimezone(UTC)
        if since <= moment <= now < moment + CATCH_UP:
            return f"{day.isoformat()}T{trigger['at']}"
    return None
