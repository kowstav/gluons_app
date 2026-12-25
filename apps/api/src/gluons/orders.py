"""The shared order transaction engine. Email, WhatsApp and voice all converge here.

Reading a message is in `order_reader`. Matching is deterministic. Anything unclear becomes a review reason; nothing is guessed,
and arithmetic stays in integer minor units. A model may help read messy text, but its
output goes through these same checks and can never mark a line as resolved by itself.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons.core import fingerprint, not_found
from gluons.db.models import Approval, CatalogItem, Customer, Run
from gluons.order_reader import RequestedLine


@dataclass
class ResolvedLine:
    raw: str
    quantity: float
    unit: str | None
    item_text: str
    sku: str | None = None
    name: str | None = None
    unit_price_minor: int | None = None
    line_total_minor: int | None = None
    match: str = "unresolved"  # sku | customer_alias | catalog_alias | name | unresolved
    candidates: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def find_customer(session: Session, *, email: str | None = None, phone: str | None = None) -> Customer | None:
    """Exact identity match only. A similar name is not an authorized account."""
    if not email and not phone:
        return None
    query = select(Customer)
    if email:
        query = query.where(Customer.emails.any(email.strip().lower()))
    else:
        query = query.where(Customer.phones.any(phone.strip()))
    matches = session.execute(query).scalars().all()
    return matches[0] if len(matches) == 1 else None


def resolve_lines(
    session: Session, lines: list[RequestedLine], customer: Customer | None
) -> tuple[list[ResolvedLine], list[str]]:
    catalog = session.execute(select(CatalogItem)).scalars().all()
    by_sku = {c.sku.lower(): c for c in catalog}
    by_alias: dict[str, list[CatalogItem]] = {}
    for item in catalog:
        for alias in [item.name, *item.aliases]:
            by_alias.setdefault(normalize(alias), []).append(item)
    customer_aliases = {normalize(k): v for k, v in (customer.alias_map if customer else {}).items()}

    resolved: list[ResolvedLine] = []
    reasons: list[str] = []
    for line in lines:
        result = ResolvedLine(line.raw, line.quantity, line.unit, line.item_text)
        key = normalize(line.item_text)
        item: CatalogItem | None = None
        named = by_alias.get(normalize(line.whole or ""), [])
        if len(named) == 1:  # "2 roll cakes" is a product here, not a cake sold by the roll.
            line = RequestedLine(line.raw, line.quantity, None, line.whole or "")
            result.unit, result.item_text, key = None, line.item_text, normalize(line.item_text)
        if line.item_text.lower() in by_sku:
            item, result.match = by_sku[line.item_text.lower()], "sku"
        elif key in customer_aliases and customer_aliases[key].lower() in by_sku:
            item, result.match = by_sku[customer_aliases[key].lower()], "customer_alias"
        elif key in by_alias:
            options = by_alias[key]
            if len(options) == 1:
                item, result.match = options[0], "catalog_alias"
            else:
                result.candidates = [o.sku for o in options]
                result.problems.append("ambiguous_sku")
        if item is None:
            if not result.problems:
                result.problems.append("unknown_item")
            reasons.append(f"Could not match '{line.item_text}' to one catalog item.")
        else:
            result.sku, result.name = item.sku, item.name
            result.unit_price_minor = item.unit_price_minor
            if line.unit is not None and line.unit != item.unit:
                result.problems.append("invalid_unit")
                reasons.append(f"'{line.raw}' is in {line.unit}, but {item.sku} sells by {item.unit}.")
            else:
                result.unit = item.unit
            if line.quantity <= 0 or line.quantity != int(line.quantity):
                result.problems.append("invalid_quantity")
                reasons.append(f"'{line.raw}' does not have a whole, positive quantity.")
            if item.in_stock is not None and float(item.in_stock) < line.quantity:
                result.problems.append("unavailable")
                reasons.append(f"{item.sku} has {item.in_stock} available, and {line.quantity:g} were requested.")
            if not result.problems:
                result.line_total_minor = int(line.quantity) * item.unit_price_minor
        if result.sku is not None and any(earlier.sku == result.sku for earlier in resolved):
            result.problems.append("repeated_item")
            reasons.append(f"{result.sku} is on more than one line. Check whether the customer wants both.")
        resolved.append(result)
    return resolved, reasons


def units_sold(session: Session) -> list[str]:
    return list(session.scalars(select(CatalogItem.unit).distinct()))


def order_business_key(customer_id: str | None, lines: list[ResolvedLine], delivery: str | None) -> str:
    """Same customer, items and delivery day means the same order, on whichever channel."""
    items = sorted((line.sku or line.item_text, line.quantity) for line in lines)
    return fingerprint({"customer": customer_id, "items": items, "delivery": delivery})


def as_dicts(lines: list[ResolvedLine]) -> list[dict[str, Any]]:
    return [asdict(line) for line in lines]


def total_minor(lines: list[ResolvedLine]) -> int:
    return sum(line.line_total_minor or 0 for line in lines)


def erp_payload(
    customer_name: str, lines: list[ResolvedLine], *, reference: str, delivery_date: str | None, currency: str
) -> dict[str, Any]:
    return {
        "customer": customer_name,
        "reference": reference,
        "delivery_date": delivery_date,
        "currency": currency,
        "items": [
            {"sku": line.sku, "quantity": int(line.quantity), "unit_price_minor": line.unit_price_minor}
            for line in lines
        ],
    }


def under_review(session: Session, approval_id: str) -> dict[str, Any]:
    approval = session.get(Approval, approval_id)
    run = session.get(Run, approval.run_id) if approval is not None and approval.kind == "review" and approval.run_id else None
    if run is None or not isinstance(run.state.get("lines"), list):
        raise not_found("Order under review")
    items = session.execute(select(CatalogItem.sku, CatalogItem.name, CatalogItem.unit).order_by(CatalogItem.name).limit(2000)).all()
    return {
        "approval_id": approval.id, "trust": "untrusted_customer_input", "message": str(run.input.get("text") or "")[:20_000],
        "subject": run.input.get("subject"), "customer": (run.state.get("customer") or {}).get("name"),
        "delivery_date": run.state.get("delivery_date"), "reasons": run.state.get("review_reasons", []),
        "duplicate": bool(run.state.get("duplicate_of")),
        "lines": [{key: line.get(key) for key in ("raw", "quantity", "unit", "item_text", "sku", "name", "problems", "candidates")}
                  for line in run.state["lines"]],
        "items": [{"sku": sku, "name": name, "unit": unit} for sku, name, unit in items],
    }
