"""Apparel rules: tech packs, size charts, the sample gate before bulk, pre-order reserves and returns.

Bulk production is the irreversible step in apparel, so the sample gate is strict: a bulk order is
blocked until the owner has approved a physical sample made from the current tech pack version.
Return decisions keep every statutory right in place; offering an exchange first never removes a
refund the customer is owed.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from gluons.skills.domain.verdicts import (
    Count,
    Currency,
    Guardrails,
    Label,
    Minor,
    Ref,
    Source,
    Strict,
    Verdict,
    check_source,
    pct,
    rule,
)

Size = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ./-]{0,15}$")]
Cm = Annotated[Decimal, Field(gt=0, le=400)]
SAMPLE_APPROVAL_MAX_AGE = timedelta(days=180)


class Fibre(Strict):
    fibre: Label
    percent: Annotated[Decimal, Field(gt=0, le=100)]


class MeasurementPoint(Strict):
    point: Label
    method: Literal["laid_flat", "circumference", "length"]
    tolerance_cm: Annotated[Decimal, Field(ge=0, le=10)]
    values_cm: dict[Size, Cm] = Field(min_length=1, max_length=20)


class CareLabel(Strict):
    fibre_content_shown: bool
    care_instructions: Label
    country_of_origin: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class TechPack(Strict):
    style_code: Ref
    version: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    garment_type: Label
    sizes: list[Size] = Field(min_length=1, max_length=20)
    composition: list[Fibre] = Field(min_length=1, max_length=10)
    fabric_gsm: Annotated[int, Field(strict=True, ge=20, le=1500)] | None = None
    colourways: list[Label] = Field(min_length=1, max_length=30)
    measurements: list[MeasurementPoint] = Field(min_length=1, max_length=60)
    care_label: CareLabel | None = None
    source: Source

    @model_validator(mode="after")
    def _unique(self) -> TechPack:
        if len(set(self.sizes)) != len(self.sizes) or len({m.point for m in self.measurements}) != len(self.measurements):
            raise ValueError("List each size and each measurement point once.")
        return self


@rule("apparel.validate_tech_pack", TechPack)
def validate_tech_pack(pack: TechPack, guardrails: Guardrails, now: datetime) -> dict:
    """A factory can make exactly what the pack says, in every size, with a lawful label."""
    verdict = Verdict()
    check_source(verdict, pack.source, max_age=timedelta(days=365), now=now)
    verdict.checks += ["composition", "graded_measurements", "care_label"]
    total = sum((f.percent for f in pack.composition), Decimal(0))
    if total != 100:
        verdict.block("composition_not_100", f"Fibre composition adds up to {pct(total)}%, not 100%.")
    for point in pack.measurements:
        missing = [size for size in pack.sizes if size not in point.values_cm]
        if missing:
            verdict.block("measurement_missing_sizes", f"{point.point} has no value for {', '.join(missing)}.", point=point.point)
        if point.tolerance_cm > 2:
            verdict.flag("wide_tolerance", f"{point.point} allows ±{point.tolerance_cm} cm; confirm it with the factory.",
                         point=point.point)
    if pack.care_label is None:
        verdict.block("care_label_missing", "Add the care label: fibre content, care instructions and country of origin.")
    elif not pack.care_label.fibre_content_shown:
        verdict.block("fibre_content_not_on_label", "The care label must show the fibre content.")
    if pack.fabric_gsm is None:
        verdict.flag("fabric_weight_missing", "Add the fabric weight (GSM) so samples and bulk can be compared.")
    return verdict.result(style_code=pack.style_code, version=pack.version, sizes=pack.sizes,
                          measurement_points=len(pack.measurements))


@rule("apparel.generate_laid_flat_size_chart", TechPack)
def generate_laid_flat_size_chart(pack: TechPack, guardrails: Guardrails, now: datetime) -> dict:
    """Customers measure a garment laid flat, so circumferences are halved. Grading must not shrink."""
    verdict = Verdict()
    check_source(verdict, pack.source, max_age=timedelta(days=365), now=now)
    verdict.checks.append("monotonic_grading")
    rows = []
    for point in pack.measurements:
        values = {}
        for size in pack.sizes:
            if size not in point.values_cm:
                verdict.block("measurement_missing_sizes", f"{point.point} has no value for {size}.", point=point.point)
                continue
            cm = point.values_cm[size] / 2 if point.method == "circumference" else point.values_cm[size]
            cm = (cm * 2).quantize(Decimal("1")) / 2  # nearest half centimetre
            values[size] = {"cm": float(cm), "in": float((cm / Decimal("2.54")).quantize(Decimal("0.1")))}
        ordered = [values[s]["cm"] for s in pack.sizes if s in values]
        if any(b < a for a, b in zip(ordered, ordered[1:], strict=False)):
            verdict.flag("grading_not_monotonic", f"{point.point} gets smaller in a larger size; check the grading.",
                         point=point.point)
        label = f"{point.point} (half)" if point.method == "circumference" else point.point
        rows.append({"point": label, "method": "laid_flat" if point.method == "circumference" else point.method,
                     "tolerance_cm": float(point.tolerance_cm), "values": values})
    return verdict.result(style_code=pack.style_code, version=pack.version, sizes=pack.sizes, chart=rows,
                          basis="tech_pack_measurements")


class Sample(Strict):
    status: Literal["none", "requested", "received", "approved", "rejected"]
    tech_pack_version: Annotated[int, Field(strict=True, ge=1, le=10_000)] | None = None
    approved_by_owner: bool = False
    approved_at: AwareDatetime | None = None
    evidence_refs: list[Ref] = Field(default_factory=list, max_length=20)


class BulkOrderCase(Strict):
    style_code: Ref
    current_tech_pack_version: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    order_quantity: Annotated[int, Field(strict=True, ge=1, le=10_000_000)]
    supplier_moq: Annotated[int, Field(strict=True, ge=1, le=10_000_000)]
    sample_quantity_limit: Annotated[int, Field(strict=True, ge=1, le=1000)] = 5
    sample: Sample
    source: Source


@rule("apparel.check_sample_approval_gate", BulkOrderCase)
def check_sample_approval_gate(case: BulkOrderCase, guardrails: Guardrails, now: datetime) -> dict:
    """No bulk order without an owner-approved physical sample of the current tech pack."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=30), now=now)
    verdict.checks.append("sample_gate")
    bulk = case.order_quantity > case.sample_quantity_limit
    required = guardrails.moq_sample_required is not False
    sample = case.sample
    if bulk and required:
        if sample.status != "approved" or not sample.approved_by_owner:
            verdict.block("sample_not_approved", "Approve a physical sample before ordering bulk.", sample_status=sample.status)
        elif sample.tech_pack_version != case.current_tech_pack_version:
            verdict.block("sample_for_old_tech_pack", f"The approved sample was made from tech pack version "
                          f"{sample.tech_pack_version}, not the current version {case.current_tech_pack_version}.")
        elif not sample.evidence_refs:
            verdict.block("sample_evidence_missing", "Attach the sample photos or fit notes that support the approval.")
        elif sample.approved_at is None or now - sample.approved_at > SAMPLE_APPROVAL_MAX_AGE:
            verdict.flag("sample_approval_old", "The sample approval is over 180 days old. Reconfirm fabric and fit.")
    if case.order_quantity < case.supplier_moq:
        verdict.flag("below_supplier_moq", f"{case.order_quantity} units is below the supplier MOQ of {case.supplier_moq}.")
    return verdict.result(style_code=case.style_code, bulk=bulk, order_quantity=case.order_quantity,
                          sample_required=required)


class PreorderCase(Strict):
    currency: Currency
    preorders: Count
    collected_minor: Minor
    cash_reserved_minor: Minor
    promised_ship_date: AwareDatetime
    production_start: AwareDatetime
    production_days: Annotated[int, Field(strict=True, ge=1, le=365)]
    transit_days: Annotated[int, Field(strict=True, ge=0, le=120)]
    source: Source


@rule("apparel.evaluate_preorder_reserve_risk", PreorderCase)
def evaluate_preorder_reserve_risk(case: PreorderCase, guardrails: Guardrails, now: datetime) -> dict:
    """Pre-order cash is owed back if the goods never ship, so a share of it stays in reserve."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=2), now=now)
    verdict.checks += ["reserve_buffer", "ship_date"]
    reserve_pct = Decimal(str(guardrails.reserve_buffer_pct if guardrails.reserve_buffer_pct is not None else 30))
    required = int((Decimal(case.collected_minor) * reserve_pct / 100).to_integral_value())
    if case.cash_reserved_minor < required:
        verdict.block("reserve_shortfall", f"Keep {required} {case.currency} minor units in reserve; "
                      f"{case.cash_reserved_minor} is held.", shortfall_minor=required - case.cash_reserved_minor)
    expected = case.production_start + timedelta(days=case.production_days + case.transit_days)
    late_days = (expected - case.promised_ship_date).days
    if late_days > 0:
        verdict.flag("ship_date_at_risk", f"Expected arrival is {late_days} days after the promised date. Tell customers "
                     "and offer refunds before the date passes.", late_days=late_days)
    return verdict.result(currency=case.currency, preorders=case.preorders, required_reserve_minor=required,
                          reserve_buffer_pct=pct(reserve_pct), expected_arrival=expected.isoformat(),
                          basis="owner_supplied_plan", measured=False)


class ReturnCase(Strict):
    order_ref: Ref
    region: Literal["EU", "UK", "US", "IN", "OTHER"]
    reason: Literal["wrong_size", "changed_mind", "defective", "not_as_described"]
    personalised: bool = False
    delivered_at: AwareDatetime
    requested_at: AwareDatetime
    item_unworn_with_tags: bool
    exchange_size_in_stock: bool
    refund_minor: Minor
    currency: Currency
    store_return_window_days: Annotated[int, Field(strict=True, ge=0, le=365)] = 30


@rule("apparel.evaluate_exchange_first_return", ReturnCase)
def evaluate_exchange_first_return(case: ReturnCase, guardrails: Guardrails, now: datetime) -> dict:
    """Offer an exchange first where it helps the customer, never in place of a refund they are owed."""
    verdict = Verdict()
    verdict.checks += ["statutory_rights", "refund_threshold"]
    days = (case.requested_at - case.delivered_at).days
    faulty = case.reason in ("defective", "not_as_described")
    statutory_refund = faulty or (case.region in ("EU", "UK") and not case.personalised and days <= 14)
    within_store_window = days <= case.store_return_window_days
    options: list[str] = []
    if case.reason == "wrong_size" and case.exchange_size_in_stock and case.item_unworn_with_tags:
        options.append("exchange")
    if faulty:
        options += ["repair_or_replace", "refund"]
    elif statutory_refund or (within_store_window and case.item_unworn_with_tags):
        options.append("refund")
    if not options:
        verdict.flag("outside_return_terms", "Outside the return window or not resaleable. Decide this case yourself.")
    if faulty:
        verdict.flag("faulty_goods", "Faulty or misdescribed goods: the customer chooses the remedy. Check the evidence first.")
    threshold = guardrails.refund_approval_threshold_usd
    if "refund" in options and threshold is not None:
        if case.currency != "USD":
            verdict.flag("refund_threshold_currency", f"The refund approval limit is set in USD; approve this {case.currency} "
                         "refund yourself.")
        elif case.refund_minor > threshold * 100:
            verdict.flag("refund_above_threshold", f"Refunds above {threshold} USD need your approval.")
    return verdict.result(order_ref=case.order_ref, options=options, exchange_offered_first=options[:1] == ["exchange"],
                          refund_cannot_be_withheld=statutory_refund, days_since_delivery=days)
