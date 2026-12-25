"""Loads the invented business, its mail and the results written down before any run."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

DATA = Path(__file__).with_name("data")
FILES = ("business.yaml", "messages.yaml", "schedule.yaml")
OUTCOMES = ("draft", "review", "held", "nothing")
UNSTATED = "unstated"


@dataclass(frozen=True)
class Expected:
    """What a careful person would do with one email. Never derived from what Gluons does."""

    outcome: str
    lines: tuple[tuple[str, int], ...] = ()
    delivery: str | None = None  # ISO date, or `unstated` when the email names no day
    owner: str | None = None  # correct | reject, for a review
    problem: tuple[str, ...] = ()


@dataclass(frozen=True)
class Message:
    id: str
    sent: datetime
    arrives: datetime
    sender: str
    customer: str | None
    subject: str
    body: str
    labels: tuple[str, ...]
    expected: Expected
    attachment: dict[str, Any] | None = None
    redelivery_of: str | None = None
    why: str = ""
    by: datetime | None = None  # The email's own time limit. The first week had one window for all instead.


@dataclass(frozen=True)
class Scenario:
    business: dict[str, Any]
    messages: tuple[Message, ...]
    schedule: dict[str, Any]
    zone: ZoneInfo
    digest: str
    prices: dict[str, int] = field(default_factory=dict)

    def at(self, local: str) -> datetime:
        return _local(local, self.zone)

    def outage(self, message: Message) -> str | None:
        """The planned outage an email falls into, decided from the schedule alone and never from a result."""
        plan = self.schedule.get("outages") or {"windows": []}
        for window in plan["windows"]:
            if self.at(window["from"]) - timedelta(minutes=plan["reach_minutes"]) <= message.arrives < self.at(window["to"]):
                return window["what"]
        return None


def _local(value: Any, zone: ZoneInfo) -> datetime:
    return datetime.strptime(str(value), "%Y-%m-%d %H:%M").replace(tzinfo=zone)


def _line(value: str) -> tuple[str, int]:
    match = re.fullmatch(r"([A-Z0-9-]+)\*([1-9]\d*)", value)
    if match is None:
        raise ValueError(f"{value!r} is not SKU*quantity")
    return match.group(1), int(match.group(2))


def digest(folder: Path = DATA) -> str:
    """Ties a result to the exact expectations it was scored against. Line endings do not count."""
    total = hashlib.sha256()
    for name in FILES:
        total.update(name.encode() + b"\0" + (folder / name).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return total.hexdigest()


def _message(row: dict[str, Any], business: dict[str, Any], zone: ZoneInfo) -> Message:
    customer = row["from"] if row["from"] in business["customers"] else None
    sent = _local(row["sent"], zone)
    delivery = row.get("date")
    expected = Expected(
        outcome=row["expect"],
        lines=tuple(_line(value) for value in row.get("lines", [])),
        delivery=delivery.isoformat() if isinstance(delivery, date) else delivery,
        owner=row.get("owner"),
        problem=tuple(str(word) for word in row.get("problem", [])),
    )
    return Message(
        id=row["id"], sent=sent, arrives=_local(row["arrives"], zone) if "arrives" in row else sent,
        sender=business["customers"][customer]["email"] if customer else row["from"], customer=customer,
        subject=row.get("subject", "Order"), body=row.get("body", ""),
        labels=tuple(row.get("labels", [business["order_label"]])), expected=expected,
        attachment=row.get("attach"), redelivery_of=row.get("redelivery_of"), why=row.get("why", ""), by=_local(row["by"], zone) if "by" in row else None,
    )


@lru_cache
def load(folder: Path = DATA) -> Scenario:
    business, mail, schedule = (yaml.safe_load((folder / name).read_text(encoding="utf-8")) for name in FILES)
    zone = ZoneInfo(business["timezone"])
    return Scenario(
        business=business, messages=tuple(_message(row, business, zone) for row in mail["messages"]), schedule=schedule,
        zone=zone, digest=digest(folder), prices={item["sku"]: item["price"] for item in business["catalog"]},
    )
