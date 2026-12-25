"""What the simulated owner can do in Gluons about stopped work, and what is left to do by hand.

Uses only functions the product offers. Where the product offers none, that is recorded, never worked around.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from gluons.db.models import Incident
from gluons.pilot.scenario import Message

if TYPE_CHECKING:
    from gluons.pilot.people import Owner


def handle(owner: Owner, incident: Incident, message: Message | None, run_status: str | None, now: Callable[[], datetime]) -> None:
    if incident.kind == "run_failed" and message is not None and owner.first_time(f"hand:{incident.run_id}"):
        owner.note(now(), "enter_an_order_by_hand", message.id, incident.diagnosis.get("error", "")[:200])


def replace_erp_key(owner: Owner, connection_id: str, credentials: dict[str, str], now: Callable[[], datetime]) -> str:
    return "Gluons offers no way to give this account a new key."
