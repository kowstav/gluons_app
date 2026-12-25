"""Buying from a supplier, up to the moment money would leave. Gluons never pays.

A purchase draft is what the owner approves: this supplier, these lines, this price. What arrived and
what was invoiced are recorded afterwards by a person, each naming its document. The match compares all
three and says exactly what may be paid and why the rest waits. Paying stays with the owner, because no
payment provider is part of this release.

Kept as launch evidence on the supplier's plan, so nothing here changes an accounting system.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import approvals, audit
from gluons.authz import Principal
from gluons.core import GluonsError, conflict, fingerprint, new_id, not_found
from gluons.db.models import Approval, ApprovalDecision, LaunchEvidence, LaunchPlan, Supplier
from gluons.db.session import tenant_tx

DRAFT, RECEIVED, INVOICED = "purchase_draft", "purchase_received", "purchase_invoice"
APPROVAL_KIND = "purchase_order"
NOTICE = "Gluons compares records you supplied. It has not paid anyone, and it has not contacted the supplier about this purchase."
_REF = r"^[^\r\n]+$"


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")
    quantity: int = Field(strict=True, ge=1, le=1_000_000)


class PricedLine(Line):
    unit_cost_minor: int = Field(strict=True, ge=1, le=99_999_999)


class _Lines(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_ref: str = Field(min_length=1, max_length=300, pattern=_REF, description="The quote, delivery note or invoice this comes from")

    @model_validator(mode="after")
    def distinct(self) -> _Lines:
        skus = [line.sku for line in getattr(self, "lines", [])]
        if len(set(skus)) != len(skus):
            raise ValueError("List each item once.")
        return self


class Purchase(_Lines):
    supplier_id: str = Field(min_length=3, max_length=40)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    lines: list[PricedLine] = Field(min_length=1, max_length=100)
    shipping_minor: int = Field(default=0, strict=True, ge=0, le=99_999_999)

    @property
    def total_minor(self) -> int:
        return sum(line.quantity * line.unit_cost_minor for line in self.lines) + self.shipping_minor


class Delivery(_Lines):
    lines: list[Line] = Field(min_length=1, max_length=100, description="What a person counted, not what the note says")


class Invoice(_Lines):
    number: str = Field(min_length=1, max_length=100, pattern=_REF)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    lines: list[PricedLine] = Field(min_length=1, max_length=100)
    shipping_minor: int = Field(default=0, strict=True, ge=0, le=99_999_999)
    tax_minor: int = Field(default=0, strict=True, ge=0, le=99_999_999)
    total_minor: int = Field(strict=True, ge=1, le=999_999_999)


def _require(principal: Principal) -> None:
    principal.require("launch:write")


def _purchase(session: Session, purchase_id: str, *, lock: bool = False) -> LaunchEvidence:
    row = session.get(LaunchEvidence, purchase_id, with_for_update=lock)
    if row is None or row.kind != DRAFT:
        raise not_found("Purchase")
    return row


def _records(session: Session, row: LaunchEvidence, kind: str) -> list[LaunchEvidence]:
    return list(session.scalars(select(LaunchEvidence).where(
        LaunchEvidence.plan_id == row.plan_id, LaunchEvidence.kind == kind, LaunchEvidence.detail["purchase_id"].as_string() == row.id)
        .order_by(LaunchEvidence.recorded_at, LaunchEvidence.id)))


def _add(session: Session, principal: Principal, row: LaunchEvidence, kind: str, detail: dict[str, Any]) -> LaunchEvidence:
    added = LaunchEvidence(id=new_id("lev"), tenant_id=principal.tenant_id, plan_id=row.plan_id, stage=row.stage, kind=kind, source="owner",
                           is_test=row.is_test, detail={"purchase_id": row.id, "recorded_by": principal.actor_id, **detail})
    session.add(added)
    session.flush()
    audit.record(session, tenant_id=principal.tenant_id, category="business_launch", event_type=f"launch.{kind}", actor=principal,
                 resource_type="launch_plan", resource_id=row.plan_id, data={"purchase_id": row.id, "evidence_id": added.id})
    return added


def draft(principal: Principal, purchase: Purchase) -> dict[str, Any]:
    """Save the draft and ask the owner. The approval covers this exact supplier, these lines and this total."""
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        supplier = session.get(Supplier, purchase.supplier_id)
        plan = session.get(LaunchPlan, supplier.plan_id) if supplier and supplier.plan_id else None
        if supplier is None or plan is None:
            raise not_found("Supplier")
        if plan.branch_status in ("PAUSED", "CANCELLED"):
            raise GluonsError("PLAN_NOT_RUNNABLE", "Resume an uncancelled plan before buying for it.", status=409)
        row = LaunchEvidence(id=new_id("lev"), tenant_id=principal.tenant_id, plan_id=plan.id, stage=plan.stage, kind=DRAFT, source="owner",
                             is_test=False, detail={**purchase.model_dump(), "supplier": supplier.name, "total_minor": purchase.total_minor})
        session.add(row)
        session.flush()
        approval = approvals.request_approval(
            session, tenant_id=principal.tenant_id, kind=APPROVAL_KIND, action="business_launch.purchase_order", risk_tier="R3",
            title=f"Approve buying from {supplier.name}", summary=NOTICE, payload_hash=_hash(row), records_after_preview={"purchase_id": row.id, **row.detail},
            required_role="owner", requested_by=principal.actor_id, amount_minor=purchase.total_minor)
        audit.record(session, tenant_id=principal.tenant_id, category="business_launch", event_type="launch.purchase_draft", actor=principal,
                     resource_type="launch_plan", resource_id=plan.id, data={"purchase_id": row.id, "total_minor": purchase.total_minor})
        return {"purchase_id": row.id, "approval_id": approval.id, **row.detail, "notice": NOTICE}


def _hash(row: LaunchEvidence) -> str:
    return fingerprint({"purchase_id": row.id, **row.detail})


def _approved(session: Session, row: LaunchEvidence) -> bool:
    return session.scalar(select(Approval.id).join(ApprovalDecision, ApprovalDecision.approval_id == Approval.id).where(
        Approval.kind == APPROVAL_KIND, Approval.payload_hash == _hash(row), Approval.status == "approved",
        ApprovalDecision.role == "owner", ApprovalDecision.via == "web", ApprovalDecision.decision == "approve").limit(1)) is not None


def record(principal: Principal, purchase_id: str, kind: Literal["delivery", "invoice"], entry: Delivery | Invoice) -> dict[str, Any]:
    _require(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _purchase(session, purchase_id, lock=True)
        if not _approved(session, row):
            raise conflict("The owner has not approved this purchase.")
        stored = RECEIVED if kind == "delivery" else INVOICED
        if any(old.detail.get("document_ref") == entry.document_ref for old in _records(session, row, stored)):
            raise conflict("This document is already recorded for this purchase.")
        if isinstance(entry, Invoice) and _invoice_used(session, row, entry.number):
            # The same invoice sent twice is the most common way to pay twice.
            raise GluonsError("DUPLICATE_INVOICE", "This supplier's invoice number is already recorded.", status=409)
        _add(session, principal, row, stored, entry.model_dump())
        return _match(session, row)


def _invoice_used(session: Session, row: LaunchEvidence, number: str) -> bool:
    wanted = number.strip().casefold()
    for invoice in session.scalars(select(LaunchEvidence).where(LaunchEvidence.kind == INVOICED)):
        other = session.get(LaunchEvidence, invoice.detail.get("purchase_id"))
        if other is not None and other.detail.get("supplier_id") == row.detail["supplier_id"] and invoice.detail["number"].strip().casefold() == wanted:
            return True
    return False


def match(principal: Principal, purchase_id: str) -> dict[str, Any]:
    principal.require("launch:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return _match(session, _purchase(session, purchase_id))


def _match(session: Session, row: LaunchEvidence) -> dict[str, Any]:
    approved = _approved(session, row)
    received: dict[str, int] = {}
    for delivery in _records(session, row, RECEIVED):
        for line in delivery.detail["lines"]:
            received[line["sku"]] = received.get(line["sku"], 0) + line["quantity"]
    result = compare(row.detail, received, [invoice.detail for invoice in _records(session, row, INVOICED)])
    if not approved:
        result = {**result, "status": "waiting_for_owner", "payable_minor": 0}
    return {"purchase_id": row.id, "supplier": row.detail["supplier"], "currency": row.detail["currency"], "approved": approved,
            "ordered_total_minor": row.detail["total_minor"], "received": received, **result, "paid_by_gluons": False, "notice": NOTICE}


def compare(order: dict[str, Any], received: dict[str, int], invoices: list[dict[str, Any]]) -> dict[str, Any]:
    """Three-way match. Money may leave only for goods that were ordered, arrived and were billed at the agreed price.

    Any difference makes the whole purchase wait for a person: Gluons names it and never splits it quietly."""
    lines = {line["sku"]: line for line in order["lines"]}
    problems: list[str] = []
    billed: dict[str, int] = {}
    shipping = total = 0
    for invoice in invoices:
        name = f"Invoice {invoice['number']}"
        if invoice["currency"] != order["currency"]:
            problems.append(f"{name} is in {invoice['currency']}, not {order['currency']}.")
        goods = 0
        for line in invoice["lines"]:
            goods += line["quantity"] * line["unit_cost_minor"]
            billed[line["sku"]] = billed.get(line["sku"], 0) + line["quantity"]
            agreed = lines.get(line["sku"])
            if agreed is None:
                problems.append(f"{name} bills {line['sku']}, which was not ordered.")
            elif line["unit_cost_minor"] != agreed["unit_cost_minor"]:
                problems.append(f"{name} has a different price for {line['sku']} than the order.")
        if goods + invoice["shipping_minor"] + invoice["tax_minor"] != invoice["total_minor"]:
            problems.append(f"{name} does not add up.")
        if invoice["tax_minor"]:
            problems.append(f"{name} adds tax. Someone who knows your taxes should confirm it.")
        shipping += invoice["shipping_minor"]
        total += invoice["total_minor"]
    if shipping > order["shipping_minor"]:
        problems.append("The shipping charge is higher than agreed.")
    for sku in sorted(set(received) - set(lines)):
        problems.append(f"{sku} arrived but was not ordered.")
    for sku, line in lines.items():
        if received.get(sku, 0) > line["quantity"]:
            problems.append(f"More {sku} arrived than was ordered.")
        if billed.get(sku, 0) > received.get(sku, 0):
            problems.append(f"{sku} is billed for more than arrived.")
    complete = all(received.get(sku, 0) >= line["quantity"] for sku, line in lines.items())
    if problems:
        status = "needs_review"
    elif not invoices:
        status = "waiting_for_invoice" if received else "waiting_for_delivery"
    else:
        status = "matched" if complete and all(billed.get(sku, 0) >= line["quantity"] for sku, line in lines.items()) else "partly_matched"
    return {"status": status, "problems": problems, "payable_minor": 0 if problems else total}
