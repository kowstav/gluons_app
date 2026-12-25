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
    """A run that ended without a record leaves its order to the owner, whatever the product called the ending."""
    if message is not None and incident.run_id is not None and message.expected.lines and message.expected.owner != "reject":
        diagnosis = incident.diagnosis
        owner.by_hand(now(), message.id, str(diagnosis.get("error") or diagnosis.get("reasons") or incident.kind)[:200])


def replace_erp_key(owner: Owner, connection_id: str, credentials: dict[str, str], now: Callable[[], datetime]) -> str:
    return "Gluons offers no way to give this account a new key."
