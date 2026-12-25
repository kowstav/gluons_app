"""Growth and retention rules: agency intake, SaaS activation and dunning, retainer health, catering and box BOMs.

Each rule turns owner-supplied or provider-read facts into one reviewable decision. Money that moves
(deposits, refunds) and access that changes (dunning restrictions) are proposed, never performed, and
an access change passes only on a provider readback. Allergen and food-safety requests always reach
a person. ROI and health scores are estimates and say so.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from gluons.skills.domain.verdicts import (
    Count,
    Currency,
    Guardrails,
    Label,
    Minor,
    Ref,
    Sku,
    Source,
    Strict,
    Verdict,
    check_source,
    pct,
    rule,
)


class Service(Strict):
    name: Label
    price_minor: Annotated[int, Field(strict=True, ge=1, le=10**12)]
    deposit_pct: Annotated[int, Field(strict=True, ge=0, le=100)]
    booking_event_ref: Ref
    checkout_price_ref: Ref


class IntakeCase(Strict):
    currency: Currency
    services: list[Service] = Field(min_length=1, max_length=10)
    cancellation_policy_ref: Ref | None = None
    scope_template_ref: Ref | None = None
    lead_response_minutes: Annotated[int, Field(strict=True, ge=1, le=10_080)]


@rule("growth.build_single_link_agency_intake", IntakeCase)
def build_single_link_agency_intake(case: IntakeCase, guardrails: Guardrails, now: datetime) -> dict:
    """One link: book a call, pay the deposit, confirm scope. Deposits stay inside the owner's range."""
    verdict = Verdict()
    verdict.checks += ["deposit_range", "intake_completeness", "speed_to_lead"]
    low, high = guardrails.deposit_pct_min, guardrails.deposit_pct_max
    steps = []
    for service in case.services:
        if (low is not None and service.deposit_pct < low) or (high is not None and service.deposit_pct > high):
            verdict.block("deposit_out_of_range", f"{service.name}: a {service.deposit_pct}% deposit is outside the "
                          f"{low or 0}–{high or 100}% range.", service=service.name)
        deposit = service.price_minor * service.deposit_pct // 100
        steps.append({"service": service.name, "flow": ["book", "pay_deposit", "confirm_scope"],
                      "booking_event_ref": service.booking_event_ref, "checkout_price_ref": service.checkout_price_ref,
                      "deposit_minor": deposit, "balance_minor": service.price_minor - deposit, "currency": case.currency})
    if case.cancellation_policy_ref is None:
        verdict.flag("cancellation_policy_missing", "Link a cancellation and refund policy before taking deposits.")
    if case.scope_template_ref is None:
        verdict.flag("scope_template_missing", "Add a scope template so each booking ends in a written scope.")
    target = guardrails.speed_to_lead_minutes
    if target is not None and case.lead_response_minutes > target:
        verdict.flag("slow_lead_response", f"Leads wait {case.lead_response_minutes} minutes; the target is {target}.")
    return verdict.result(intake=steps, payments_taken=0)


class SaasAccount(Strict):
    account_ref: Ref
    signed_up_at: AwareDatetime
    first_value_at: AwareDatetime | None = None
    subscription_status: Literal["trialing", "active", "past_due", "unpaid", "canceled"]
    payment_failed_at: AwareDatetime | None = None
    access: Literal["full", "restricted", "none"]
    subscription_source: Source
    access_source: Source


@rule("growth.check_saas_ttv_and_dunning_state", SaasAccount)
def check_saas_ttv_and_dunning_state(case: SaasAccount, guardrails: Guardrails, now: datetime) -> dict:
    """Activation against the time-to-value target, and access that matches billing after the grace period."""
    verdict = Verdict()
    check_source(verdict, case.subscription_source, max_age=timedelta(hours=1), now=now, readback=True)
    check_source(verdict, case.access_source, max_age=timedelta(hours=1), now=now, readback=True)
    verdict.checks += ["time_to_value", "dunning", "access_matches_billing"]
    target = timedelta(minutes=guardrails.ttv_target_minutes or 60)
    if case.first_value_at is not None:
        ttv = case.first_value_at - case.signed_up_at
        activation = "on_target" if ttv <= target else "late"
    else:
        ttv = None
        activation = "not_yet" if now - case.signed_up_at <= target else "stalled"
    if activation == "stalled":
        verdict.flag("activation_stalled", "This account has not reached first value. Reach out with setup help.")
    grace = timedelta(days=guardrails.dunning_grace_days if guardrails.dunning_grace_days is not None else 7)
    action = "none"
    if case.subscription_status in ("past_due", "unpaid"):
        failed = case.payment_failed_at
        if failed is None:
            verdict.flag("failure_date_missing", "The subscription is past due but the failed payment date is unknown.")
        elif now - failed <= grace:
            action = "remind"
        elif case.access == "full":
            action = "propose_restriction"
            verdict.flag("grace_period_over", "The grace period is over and access is unchanged. Approve the restriction.")
    elif case.subscription_status in ("active", "trialing") and case.access != "full":
        action = "restore_access"
        verdict.block("paid_without_access", "This customer is paying but cannot use the product. Restore access now.")
    elif case.subscription_status == "canceled" and case.access == "full":
        action = "propose_restriction"
        verdict.flag("canceled_with_access", "The subscription is canceled but access is still full.")
    return verdict.result(account_ref=case.account_ref, activation=activation,
                          time_to_value_minutes=None if ttv is None else int(ttv.total_seconds() // 60),
                          dunning_action=action, access=case.access)


class RetainerCase(Strict):
    client_ref: Ref
    currency: Currency
    monthly_fee_minor: Annotated[int, Field(strict=True, ge=1, le=10**12)]
    hours_budget: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    hours_used: Count
    deliverables_planned: Annotated[int, Field(strict=True, ge=1, le=1000)]
    deliverables_done: Count
    median_response_hours: Annotated[Decimal, Field(ge=0, le=720)]
    attributed_value_minor: Minor | None = None
    attribution_basis: Literal["client_confirmed", "owner_estimate", "none"] = "none"
    source: Source


@rule("growth.score_retainer_health_and_roi", RetainerCase)
def score_retainer_health_and_roi(case: RetainerCase, guardrails: Guardrails, now: datetime) -> dict:
    """A published, deterministic health score and an ROI estimate labelled by how its value was attributed."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=35), now=now)
    verdict.checks += ["health_score", "roi_basis"]
    delivery = min(Decimal(case.deliverables_done) / case.deliverables_planned, Decimal(1))
    burn = Decimal(case.hours_used) / case.hours_budget
    hours = Decimal(1) if burn <= 1 else max(Decimal(0), 2 - burn)
    response = max(Decimal(0), 1 - case.median_response_hours / 48)
    score = int((delivery * 50 + hours * 30 + response * 20).to_integral_value())
    if burn > 1:
        verdict.flag("over_hours", f"{case.hours_used} of {case.hours_budget} retained hours used. Discuss scope or price.")
    if score < 60:
        verdict.flag("at_risk", f"Health score {score}/100. Review this client before renewal.")
    roi = None
    if case.attributed_value_minor is not None and case.attribution_basis != "none":
        roi = {"multiple": float((Decimal(case.attributed_value_minor) / case.monthly_fee_minor).quantize(Decimal("0.01"))),
               "basis": case.attribution_basis, "measured": case.attribution_basis == "client_confirmed"}
        if case.attribution_basis == "owner_estimate":
            verdict.flag("roi_estimated", "ROI uses your own estimate of value. Confirm it with the client before quoting it.")
    return verdict.result(client_ref=case.client_ref, health_score=score,
                          weights={"delivery": 50, "hours_within_budget": 30, "response_time": 20},
                          components={"delivery": pct(delivery * 100), "hours_burn": pct(burn * 100)}, roi=roi)


_ALLERGEN = re.compile(r"\b(allerg\w*|anaphyla\w*|intoleran\w*|coeliac|celiac|epi-?pen|nut[- ]free|gluten[- ]free|dairy[- ]free)\b",
                       re.I)
_SAFETY = re.compile(r"\b(food poisoning|sick after|vomit\w*|raw|undercooked|pregnan\w*|immunocompromised)\b", re.I)


class CateringRequest(Strict):
    request_ref: Ref
    requested_at: AwareDatetime
    event_at: AwareDatetime
    guests: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    remaining_capacity_guests: Count | None = None
    dietary_notes: Annotated[str, Field(max_length=2000)] = ""
    deposit_paid: bool = False


@rule("growth.triage_food_or_catering_intent", CateringRequest)
def triage_food_or_catering_intent(case: CateringRequest, guardrails: Guardrails, now: datetime) -> dict:
    """Lead time and capacity first; allergens and food-safety mentions always go to a person."""
    verdict = Verdict()
    verdict.checks += ["advance_cutoff", "capacity", "allergens"]
    lead = case.event_at - case.requested_at
    cutoff = timedelta(hours=guardrails.advance_cutoff_hours if guardrails.advance_cutoff_hours is not None else 48)
    if case.event_at <= case.requested_at:
        verdict.block("event_in_past", "The event time is before the request.")
    elif lead < cutoff:
        verdict.block("inside_cutoff", f"Requests need {int(cutoff.total_seconds() // 3600)} hours' notice; this one gives "
                      f"{int(lead.total_seconds() // 3600)}.")
    if case.remaining_capacity_guests is None:
        if guardrails.daily_capacity_required:
            verdict.flag("capacity_unknown", "No capacity figure for that day. Check the kitchen calendar.")
    elif case.guests > case.remaining_capacity_guests:
        verdict.block("over_capacity", f"{case.guests} guests exceed the {case.remaining_capacity_guests} places left that day.")
    if _ALLERGEN.search(case.dietary_notes):
        verdict.flag("allergen_mentioned", "Allergens are mentioned. A person must confirm what the kitchen can safely do.")
    if _SAFETY.search(case.dietary_notes):
        verdict.flag("food_safety_mentioned", "A food-safety concern is mentioned. A person must handle this request.")
    return verdict.result(request_ref=case.request_ref, lead_hours=int(lead.total_seconds() // 3600), guests=case.guests,
                          deposit_paid=case.deposit_paid)


class Variant(Strict):
    variant: Label
    components: dict[Sku, Annotated[int, Field(strict=True, ge=1, le=100)]] = Field(min_length=1, max_length=40)


class Subscriber(Strict):
    subscriber_ref: Ref
    variant: Label
    state: Literal["active", "skipped", "paused", "canceled"]
    swap_to: Label | None = None


class BoxCycleCase(Strict):
    cycle_ref: Ref
    cutoff_at: AwareDatetime
    variants: list[Variant] = Field(min_length=1, max_length=20)
    subscribers: list[Subscriber] = Field(min_length=1, max_length=50_000)
    component_stock: dict[Sku, Count] = Field(min_length=1, max_length=500)
    retail_skus: list[Sku] = Field(default_factory=list, max_length=500)
    stock_source: Source

    @model_validator(mode="after")
    def _known(self) -> BoxCycleCase:
        names = {v.variant for v in self.variants}
        if len(names) != len(self.variants):
            raise ValueError("Name each box variant once.")
        if any(s.variant not in names or (s.swap_to and s.swap_to not in names) for s in self.subscribers):
            raise ValueError("Every subscriber must be on, or swap to, a listed variant.")
        return self


@rule("growth.allocate_box_bom_stock", BoxCycleCase)
def allocate_box_bom_stock(case: BoxCycleCase, guardrails: Guardrails, now: datetime) -> dict:
    """Components needed for every box that ships this cycle, from box stock only, with conservation checked."""
    verdict = Verdict()
    check_source(verdict, case.stock_source, max_age=timedelta(hours=24), now=now, readback=True)
    verdict.checks += ["cycle_cutoff", "bom_separation", "component_conservation"]
    if now > case.cutoff_at:
        verdict.flag("after_cutoff", "The cycle cutoff has passed. Skips, pauses and swaps after it need your decision.")
    overlap = sorted(set(case.retail_skus) & set(case.component_stock))
    if overlap and guardrails.separate_bom_required is not False:
        verdict.block("bom_not_separated", "Box components and retail stock share SKUs: "
                      f"{', '.join(overlap[:5])}. Separate them so retail sales cannot consume box stock.")
    bom = {v.variant: v.components for v in case.variants}
    boxes: dict[str, int] = {}
    for sub in case.subscribers:
        if sub.state == "active":
            variant = sub.swap_to or sub.variant
            boxes[variant] = boxes.get(variant, 0) + 1
    required: dict[str, int] = {}
    for variant, count in boxes.items():
        for sku, qty in bom[variant].items():
            required[sku] = required.get(sku, 0) + qty * count
    shortages = {sku: need - case.component_stock.get(sku, 0) for sku, need in sorted(required.items())
                 if need > case.component_stock.get(sku, 0)}
    for sku, short in shortages.items():
        verdict.block("component_short", f"{sku} is {short} short for this cycle.", sku=sku, short=short)
    allocated = {sku: min(need, case.component_stock.get(sku, 0)) for sku, need in required.items()}
    conserved = sum(allocated.values()) + sum(shortages.values()) == sum(required.values())
    if not conserved:  # pragma: no cover - arithmetic invariant
        verdict.block("conservation_failed", "Allocated and short components do not add up to the requirement.")
    skipped = sum(s.state in ("skipped", "paused") for s in case.subscribers)
    return verdict.result(cycle_ref=case.cycle_ref, boxes=boxes, components_required=required, allocated=allocated,
                          shortages=shortages, skipped_or_paused=skipped, conserved=conserved)


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _deposit_range(verdict: Verdict, guardrails: Guardrails, deposit_pct: int, label: str) -> None:
    low, high = guardrails.deposit_pct_min, guardrails.deposit_pct_max
    if (low is not None and deposit_pct < low) or (high is not None and deposit_pct > high):
        verdict.block("deposit_out_of_range", f"{label}: a {deposit_pct}% deposit is outside the {low or 0}–{high or 100}% range.")


class BookingReadback(Strict):
    booking_ref: Ref
    status: Literal["pending", "accepted", "cancelled", "rescheduled", "no_show"]
    event_ref: Ref
    start_at: AwareDatetime
    source: Source


class DepositReadback(Strict):
    payment_ref: Ref
    status: Literal["open", "paid", "expired", "failed", "refunded"]
    amount_minor: Minor
    currency: Currency
    booking_ref: Ref | None = None
    source: Source


class BookingCase(Strict):
    service: Label
    currency: Currency
    price_minor: Annotated[int, Field(strict=True, ge=1, le=10**12)]
    deposit_pct: Annotated[int, Field(strict=True, ge=0, le=100)]
    booking: BookingReadback
    deposit: DepositReadback | None = None
    scope_ref: Ref | None = None
    scope_accepted: bool = False


@rule("growth.reconcile_booking_deposit", BookingCase)
def reconcile_booking_deposit(case: BookingCase, guardrails: Guardrails, now: datetime) -> dict:
    """A booking counts as confirmed only when its own deposit is paid in full and read back from the provider."""
    verdict = Verdict()
    check_source(verdict, case.booking.source, max_age=timedelta(hours=1), now=now, readback=True)
    verdict.checks += ["deposit_range", "deposit_link", "deposit_amount", "scope"]
    _deposit_range(verdict, guardrails, case.deposit_pct, case.service)
    expected = case.price_minor * case.deposit_pct // 100
    deposit, booking = case.deposit, case.booking
    if deposit is not None:
        check_source(verdict, deposit.source, max_age=timedelta(hours=1), now=now, readback=True)
    paid = deposit is not None and deposit.status == "paid"
    if deposit is not None and deposit.booking_ref not in (None, booking.booking_ref):
        verdict.block("deposit_booking_mismatch", "This deposit was paid for a different booking.")
    if paid and (deposit.currency != case.currency or deposit.amount_minor != expected):
        verdict.block("deposit_amount_mismatch", f"The deposit paid does not match the {expected} {case.currency} due.")
    decision = "awaiting_deposit"
    if booking.status in ("cancelled", "no_show"):
        decision = "closed"
        if paid:
            verdict.flag("refund_decision_required", "A paid deposit on a cancelled booking needs a decision under your "
                         "cancellation policy.")
    elif expected == 0 or paid:
        decision = "confirmed" if booking.status in ("accepted", "rescheduled") else "awaiting_acceptance"
        if decision == "confirmed" and not case.scope_accepted:
            verdict.flag("scope_not_confirmed", "The client has not accepted a written scope yet.")
    elif booking.status in ("accepted", "rescheduled"):
        decision = "hold"
        verdict.block("booking_without_deposit", "This booking is accepted but its deposit is unpaid. Hold the slot "
                      "or cancel it under your policy.")
    return verdict.result(service=case.service, decision=decision, expected_deposit_minor=expected,
                          balance_minor=case.price_minor - expected, currency=case.currency, payments_taken=0)


class QuoteLine(Strict):
    kind: Literal["labour", "materials", "callout", "other"]
    description: Label
    quantity: Annotated[Decimal, Field(gt=0, le=10_000)]
    unit_minor: Minor


class QuoteCase(Strict):
    quote_ref: Ref
    currency: Currency
    lines: list[QuoteLine] = Field(min_length=1, max_length=50)
    tax_pct: Annotated[Decimal, Field(ge=0, le=50)] = Decimal(0)
    quoted_total_minor: Minor
    deposit_pct: Annotated[int, Field(strict=True, ge=0, le=100)]
    valid_until: AwareDatetime
    job_status: Literal["quoted", "accepted", "completed"] = "quoted"
    site_evidence_refs: list[Ref] = Field(default_factory=list, max_length=20)
    completion_evidence_refs: list[Ref] = Field(default_factory=list, max_length=20)


@rule("growth.check_service_quote_and_deposit", QuoteCase)
def check_service_quote_and_deposit(case: QuoteCase, guardrails: Guardrails, now: datetime) -> dict:
    """Recompute the quote from its lines, keep the deposit in range and invoice completed work only with evidence."""
    verdict = Verdict()
    verdict.checks += ["quote_arithmetic", "deposit_range", "quote_validity", "field_evidence"]
    lines = [{"kind": x.kind, "description": x.description, "amount_minor": _round(x.quantity * x.unit_minor)} for x in case.lines]
    subtotal = sum(x["amount_minor"] for x in lines)
    tax = _round(Decimal(subtotal) * case.tax_pct / 100)
    total = subtotal + tax
    if total != case.quoted_total_minor:
        verdict.block("quote_total_mismatch", f"The quote says {case.quoted_total_minor} but its lines add up to {total} "
                      f"{case.currency}.")
    _deposit_range(verdict, guardrails, case.deposit_pct, case.quote_ref)
    if case.job_status == "quoted" and case.valid_until < now:
        verdict.flag("quote_expired", "This quote has expired. Re-issue it before the customer accepts.")
    if not case.site_evidence_refs:
        verdict.flag("site_evidence_missing", "Attach site photos or notes that support this quote.")
    if case.job_status == "completed" and not case.completion_evidence_refs:
        verdict.block("completion_evidence_missing", "Attach completion photos or a signed job sheet before the final invoice.")
    deposit = total * case.deposit_pct // 100
    return verdict.result(quote_ref=case.quote_ref, lines=lines, subtotal_minor=subtotal, tax_minor=tax, total_minor=total,
                          deposit_minor=deposit, balance_minor=total - deposit, currency=case.currency)


class CycleSubscriber(Strict):
    subscriber_ref: Ref
    state: Literal["active", "skipped", "paused", "cancelled"]
    payment_status: Literal["paid", "pending", "failed", "refunded", "not_charged"]
    fulfilment_status: Literal["unfulfilled", "shipped", "delivered", "returned"]
    consecutive_skips: Count = 0


class CycleCase(Strict):
    cycle_ref: Ref
    ship_by: AwareDatetime
    subscribers: list[CycleSubscriber] = Field(min_length=1, max_length=5000)
    payment_source: Source
    fulfilment_source: Source

    @model_validator(mode="after")
    def _unique(self) -> CycleCase:
        if len({s.subscriber_ref for s in self.subscribers}) != len(self.subscribers):
            raise ValueError("List each subscriber once.")
        return self


CHURN_SKIPS = 2
LISTED = 50


@rule("growth.reconcile_box_cycle", CycleCase)
def reconcile_box_cycle(case: CycleCase, guardrails: Guardrails, now: datetime) -> dict:
    """Match each box to its payment and shipment. Nothing ships unpaid and nobody pays for a skipped box."""
    verdict = Verdict()
    check_source(verdict, case.payment_source, max_age=timedelta(hours=24), now=now, readback=True)
    check_source(verdict, case.fulfilment_source, max_age=timedelta(hours=24), now=now, readback=True)
    verdict.checks += ["paid_before_ship", "skip_credit", "late_fulfilment", "churn_watch"]
    groups: dict[str, list[str]] = {k: [] for k in ("ship", "hold_payment", "shipped_unpaid", "credit_due", "late", "churn_watch")}
    for sub in case.subscribers:
        shipped = sub.fulfilment_status in ("shipped", "delivered")
        if shipped and sub.payment_status != "paid":
            groups["shipped_unpaid"].append(sub.subscriber_ref)
        if sub.state != "active" and sub.payment_status == "paid":
            groups["credit_due"].append(sub.subscriber_ref)
        if sub.state == "active" and not shipped and sub.fulfilment_status == "unfulfilled":
            if sub.payment_status == "paid":
                groups["ship"].append(sub.subscriber_ref)
                if now > case.ship_by:
                    groups["late"].append(sub.subscriber_ref)
            else:
                groups["hold_payment"].append(sub.subscriber_ref)
        if sub.consecutive_skips >= CHURN_SKIPS:
            groups["churn_watch"].append(sub.subscriber_ref)
    if groups["shipped_unpaid"]:
        verdict.block("shipped_unpaid", f"{len(groups['shipped_unpaid'])} boxes shipped without a paid charge. Reconcile "
                      "them before closing the cycle.")
    if groups["credit_due"]:
        verdict.flag("credit_or_refund_due", f"{len(groups['credit_due'])} skipped, paused or cancelled subscribers were charged.")
    if groups["late"]:
        verdict.flag("late_fulfilment", f"{len(groups['late'])} paid boxes are past the ship-by date.")
    if groups["churn_watch"]:
        verdict.flag("churn_risk", f"{len(groups['churn_watch'])} subscribers skipped {CHURN_SKIPS} or more cycles in a row. "
                     "Review them for a retention offer; nobody was contacted.")
    counts = {name: len(refs) for name, refs in groups.items()}
    return verdict.result(cycle_ref=case.cycle_ref, counts=counts, lists={k: v[:LISTED] for k, v in groups.items()},
                          contacted=0)
