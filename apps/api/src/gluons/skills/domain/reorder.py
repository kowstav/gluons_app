"""Calculate reviewable reorder drafts from a business's saved rules and its stock position.

The stock position comes either from counts the owner supplies or, when the saved rules name
the connected ERP as the stock source, from a read of ERPNext stock bins through the gateway
(`erp.stock.read`). In live runs that read is confirmed by a second independent read; in replay
and shadow it is a single read and the review says so. Either way the result is a draft: no
purchase order, supplier message or payment is created here.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from gluons.core import validation_failed
from gluons.passport import SENSITIVE_MARKERS
from gluons.runtime.step import StepContext, StepOutcome
from gluons.skills.contract import Node
from gluons.skills.primitives import domain

SKILL_ID = "inventory_reorder"
Sku = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")]
Quantity = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
PositiveQuantity = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
Label = Annotated[str, Field(min_length=1, max_length=100)]


class ReorderRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: Sku
    supplier: Label
    reorder_below: PositiveQuantity
    target: PositiveQuantity
    max_order: PositiveQuantity
    pack_size: PositiveQuantity = 1
    unit_cost_minor: int | None = Field(default=None, strict=True, ge=0, le=1_000_000_000)

    @model_validator(mode="after")
    def check_bounds(self) -> ReorderRule:
        if self.target < self.reorder_below or self.pack_size > self.max_order:
            raise ValueError("Set a target at or above the threshold, with one pack within the order limit.")
        if SENSITIVE_MARKERS.search(self.supplier):
            raise ValueError("Use the supplier's business name without credentials or sensitive details.")
        return self


class ReorderRules(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stock_location: Label
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    # Added in 1.1.0. Rules saved earlier keep supplied counts.
    stock_source: Literal["supplied", "erpnext"] = "supplied"
    items: list[ReorderRule] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def check_items(self) -> ReorderRules:
        if len({item.sku for item in self.items}) != len(self.items):
            raise ValueError("Configure each SKU once for this stock location.")
        if SENSITIVE_MARKERS.search(self.stock_location):
            raise ValueError("Use a stock location name without credentials or sensitive details.")
        return self


class StockCount(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: Sku
    available: Quantity
    on_order: Quantity


class StockSnapshot(BaseModel):
    """A case. With basis `provider_read` it carries no counts: Gluons reads them from the ERP."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stock_location: Label
    observed_at: AwareDatetime
    basis: Literal["synthetic", "owner_supplied", "provider_read"]
    counts: list[StockCount] = Field(default_factory=list, max_length=60)

    @model_validator(mode="after")
    def check_location(self) -> StockSnapshot:
        if SENSITIVE_MARKERS.search(self.stock_location):
            raise ValueError("Use a stock location name without credentials or sensitive details.")
        if self.basis == "provider_read" and self.counts:
            raise ValueError("Leave counts empty when Gluons reads stock from the connected ERP.")
        if self.basis != "provider_read" and not self.counts:
            raise ValueError("Supply at least one stock count.")
        return self


def pin_case(config: dict[str, Any], payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        rules = ReorderRules.model_validate(config.get("inventory_rules"))
        snapshot = StockSnapshot.model_validate(payload)
    except ValidationError:
        raise validation_failed("Save the reorder rules and supply valid stock counts before submitting a case.") from None
    if (rules.stock_source == "erpnext") != (snapshot.basis == "provider_read"):
        raise validation_failed("These rules read stock from the connected ERP, so submit a case with basis provider_read."
                                if rules.stock_source == "erpnext" else
                                "These rules use supplied counts. Name the ERP as the stock source before asking Gluons to read it.")
    return {"inventory_rules": rules.model_dump(mode="json")}, snapshot.model_dump(mode="json")


def counts_from_read(rules: ReorderRules, read: Any) -> tuple[list[StockCount], dict[str, str]]:
    """Turn an ERP stock read into counts. SKUs the read cannot support get a review reason.

    Available stock is what is on hand less what open sales orders already reserve; stock on
    order is what open purchase orders will bring in.
    """
    stock = read.get("stock") if isinstance(read, dict) else None
    if not isinstance(stock, dict) or read.get("warehouse") != rules.stock_location:
        return [], {item.sku: "stock_read_unavailable" for item in rules.items}
    counts: list[StockCount] = []
    reasons: dict[str, str] = {}
    for item in rules.items:
        row = stock.get(item.sku)
        if not isinstance(row, dict):
            reasons[item.sku] = "missing_stock_record"
            continue
        actual, ordered, reserved = row.get("actual_qty"), row.get("ordered_qty"), row.get("reserved_qty")
        if not all(isinstance(value, int) for value in (actual, ordered, reserved)):
            reasons[item.sku] = "unreadable_stock_quantity"
            continue
        if actual < 0:
            reasons[item.sku] = "negative_stock"
            continue
        try:
            counts.append(StockCount(sku=item.sku, available=max(actual - reserved, 0), on_order=ordered))
        except ValidationError:
            reasons[item.sku] = "unreadable_stock_quantity"
    return counts, reasons


def evaluate(rules: ReorderRules, snapshot: StockSnapshot, read: Any = None, *, read_verified: bool = False) -> dict[str, Any]:
    counts, preset = (counts_from_read(rules, read) if snapshot.basis == "provider_read" else (snapshot.counts, {}))
    by_sku: dict[str, list[StockCount]] = defaultdict(list)
    for count in counts:
        by_sku[count.sku].append(count)
    rows = []
    for rule in rules.items:
        found = by_sku.get(rule.sku, [])
        row: dict[str, Any] = {"sku": rule.sku, "supplier": rule.supplier}
        if snapshot.stock_location != rules.stock_location:
            reason = "stock_location_mismatch"
        elif rule.sku in preset:
            reason = preset[rule.sku]
        elif len(found) != 1:
            reason = "duplicate_stock_count" if found else "missing_stock_count"
        else:
            position = found[0].available + found[0].on_order
            row["stock_position"] = position
            if position >= rule.reorder_below:
                rows.append({**row, "status": "stock_sufficient"})
                continue
            shortfall = rule.target - position
            packs = (shortfall + rule.pack_size - 1) // rule.pack_size
            quantity = packs * rule.pack_size
            if quantity > rule.max_order:
                reason = "quantity_limit_exceeded"
            elif rule.unit_cost_minor is None:
                reason = "missing_price"
            else:
                rows.append({**row, "status": "draft", "quantity": quantity,
                             "estimated_cost_minor": quantity * rule.unit_cost_minor})
                continue
            row["suggested_quantity"] = quantity
        rows.append({**row, "status": "needs_review", "reason": reason})
    basis: str = snapshot.basis
    observed_at = snapshot.observed_at.isoformat()
    if snapshot.basis == "provider_read":
        basis = "provider_read_verified" if read_verified else "provider_read_unverified"
        if isinstance(read, dict) and isinstance(read.get("read_at"), str):
            observed_at = read["read_at"]
    return {"rows": rows, "currency": rules.currency, "stock_location": rules.stock_location,
            "observed_at": observed_at, "basis": basis, "stock_source": rules.stock_source,
            "ignored_skus": sorted(by_sku.keys() - {rule.sku for rule in rules.items})}


@domain("reorder.choose_source")
def choose_source_step(ctx: StepContext, node: Node) -> StepOutcome:
    """Ask the gateway to read the ERP only when the pinned rules name it as the stock source."""
    try:
        rules = ReorderRules.model_validate(ctx.state.get("inventory_rules"))
        snapshot = StockSnapshot.model_validate(ctx.input)
    except ValidationError:
        return StepOutcome(kind="fail", error="Configure valid reorder rules and supply a structured stock snapshot.")
    if snapshot.basis != "provider_read":
        return StepOutcome(output={"stock_source": "supplied"}, branch="supplied")
    query = {"warehouse": rules.stock_location, "skus": sorted(item.sku for item in rules.items)}
    return StepOutcome(output={"stock_source": rules.stock_source, "skus": len(query["skus"])}, state={"stock_query": query},
                       branch="read")


@domain("reorder.evaluate")
def evaluate_step(ctx: StepContext, node: Node) -> StepOutcome:
    try:
        rules = ReorderRules.model_validate(ctx.state.get("inventory_rules"))
        snapshot = StockSnapshot.model_validate(ctx.input)
    except ValidationError:
        return StepOutcome(kind="fail", error="Configure valid reorder rules and supply a structured stock snapshot.")
    read = ctx.state.get("stock_read") or {}
    result = evaluate(rules, snapshot, read.get("data"), read_verified=read.get("verified") is True)
    return StepOutcome(output={"items_assessed": len(result["rows"]), "basis": result["basis"]},
                       state={"inventory_assessment": result}, model_identifier="deterministic:inventory-reorder-v1")


@domain("reorder.group_drafts")
def group_drafts_step(ctx: StepContext, node: Node) -> StepOutcome:
    assessment = ctx.state["inventory_assessment"]
    suppliers: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in assessment["rows"]:
        if row["status"] == "draft":
            suppliers[row["supplier"]].append(row)
    drafts = [{"supplier": supplier, "lines": items,
               "estimated_total_minor": sum(row["estimated_cost_minor"] for row in items)}
              for supplier, items in sorted(suppliers.items())]
    review_count = sum(row["status"] == "needs_review" for row in assessment["rows"])
    result = {**assessment, "drafts": drafts, "cost_basis": "configured_unit_estimates",
              "items_needing_review": review_count, "external_actions_performed": 0}
    return StepOutcome(output={"supplier_drafts": len(drafts)}, state={"reorder_review": result})
