"""People who asked this business not to contact them, checked before anything is sent.

One list per business, kept on the customer record. Every connector that sends a message to a person
calls this first, whatever the owner approved: an approval is about the message, not about a person's
right to be left alone. A newsletter tool keeps its own audience, so before a post is emailed Gluons
checks that nobody on this list is still in that audience.

An opt-out is taken on anyone's word. Lifting one needs the owner, signed in to Gluons Web, and a note of
how the person gave permission.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gluons import audit
from gluons.actions import ProviderError
from gluons.authz import Principal
from gluons.core import GluonsError, new_id, sha256_hex, validation_failed
from gluons.db.models import Customer
from gluons.db.session import tenant_tx

MAX_AUDIENCE_CHECKS = 200
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_PHONE = re.compile(r"\+[1-9][0-9]{6,14}")


def _address(value: str) -> tuple[str, str]:
    value = value.strip()
    if _EMAIL.fullmatch(value):
        return "email", value.lower()
    compact = re.sub(r"[ ().-]", "", value)
    if _PHONE.fullmatch(compact):
        return "phone", compact
    raise validation_failed("Give one email address, or a phone number with its country code.", field="address")


def _matching(session: Session, kind: str, address: str) -> list[Customer]:
    column = func.unnest(Customer.emails if kind == "email" else Customer.phones).label("address")
    owned = select(Customer.id, column).subquery()
    return list(session.scalars(select(Customer).where(Customer.id.in_(
        select(owned.c.id).where(func.lower(owned.c.address) == address))).with_for_update()))


def assert_may_contact(tenant_id: str, address: str) -> None:
    """Called by a connector right before it sends to one person."""
    kind, value = _address(address)
    with tenant_tx(tenant_id) as session:
        if any(row.suppressed for row in _matching(session, kind, value)):
            raise ProviderError("permanent", "This person asked not to be contacted, so nothing was sent.")


def assert_audience_clear(tenant_id: str, still_listed: Callable[[str], bool]) -> dict[str, Any]:
    """Called before a post is emailed to an audience another tool keeps."""
    with tenant_tx(tenant_id) as session:
        emails = {email.lower() for row in session.scalars(select(Customer.emails).where(Customer.suppressed.is_(True))) for email in row}
    if len(emails) > MAX_AUDIENCE_CHECKS:
        raise ProviderError("permanent", "Too many people opted out to check one by one. Compare the two lists in the newsletter tool first.")
    remaining = sum(still_listed(email) for email in sorted(emails))
    if remaining:
        raise ProviderError("permanent", f"{remaining} people who asked not to be contacted are still in this audience. Remove them there first.")
    return {"opt_outs_checked": len(emails)}


def opt_out(principal: Principal, address: str, *, reason: str) -> dict[str, Any]:
    principal.require("automations:write")
    kind, value = _address(address)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = _matching(session, kind, value)
        if not rows:
            # Kept without a name, so a later import of the same address still finds the wish.
            rows = [Customer(id=new_id("cus"), tenant_id=principal.tenant_id, name="Opted-out contact", source="opt_out",
                             emails=[value] if kind == "email" else [], phones=[value] if kind == "phone" else [])]
            session.add(rows[0])
        for row in rows:
            row.suppressed, row.opted_in_channels = True, []
        session.flush()
        _audit(session, principal, "contact.opted_out", rows, value, reason)
        return {"opted_out": True, "records": len(rows)}


def lift_opt_out(principal: Principal, address: str, *, permission_note: str) -> dict[str, Any]:
    if principal.kind != "user" or principal.role is None or principal.role.value != "owner":
        raise GluonsError("OWNER_WEB_REQUIRED", "Only the owner can lift this, in Gluons Web.", status=403)
    kind, value = _address(address)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = [row for row in _matching(session, kind, value) if row.suppressed]
        for row in rows:
            row.suppressed = False  # Channels stay off until the person opts in again.
        _audit(session, principal, "contact.opt_out_lifted", rows, value, permission_note)
        return {"opted_out": False, "records": len(rows)}


def _audit(session: Session, principal: Principal, event: str, rows: list[Customer], value: str, note: str) -> None:
    for row in rows:
        audit.record(session, tenant_id=principal.tenant_id, category="data", event_type=event, actor=principal, resource_type="customer",
                     resource_id=row.id, data={"address_hash": sha256_hex(value)[:16], "note": note})
