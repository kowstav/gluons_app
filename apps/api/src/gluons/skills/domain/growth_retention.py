"""Growth and retention rules: agency intake, SaaS activation and dunning, retainer health, catering and box BOMs.

Each rule turns owner-supplied or provider-read facts into one reviewable decision. Money that moves
(deposits, refunds) and access that changes (dunning restrictions) are proposed, never performed, and
an access change passes only on a provider readback. Allergen and food-safety requests always reach
a person. ROI and health scores are estimates and say so.
"""
from __future__ import annotations

import re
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
