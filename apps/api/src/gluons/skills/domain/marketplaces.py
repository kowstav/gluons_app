"""Marketplace rules: channel-safe quantities, stock-out pauses, supplier margin drift and POD cutoffs.

Selling the same stock on several channels oversells unless each channel's quantity leaves a buffer
and is computed from a fresh provider count. Updates are quantity-only: a sync never changes a price,
title or listing state. Landed margin counts every cost per order, and a margin below the floor
blocks the order or publication rather than warning about it.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, model_validator

from gluons.skills.domain.verdicts import (
    Count,
    Currency,
    Guardrails,
    Label,
    Minor,
    Pct,
    Ref,
    Sku,
    Source,
    Strict,
    Verdict,
    check_source,
    pct,
    rule,
)

QUANTITY_ONLY = frozenset({"sku", "channel", "quantity"})


class ChannelListing(Strict):
    channel: Label
    sku: Sku
    listed_quantity: Count
    share_pct: Annotated[Decimal, Field(gt=0, le=100)] = Decimal(100)


class StockLine(Strict):
    sku: Sku
    on_hand: Annotated[int, Field(strict=True, ge=-1_000_000, le=10_000_000)]
    committed: Count = 0


class ChannelSyncCase(Strict):
    stock: list[StockLine] = Field(min_length=1, max_length=500)
    listings: list[ChannelListing] = Field(min_length=1, max_length=2000)
    requested_changes: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)
    source: Source

    @model_validator(mode="after")
    def _unique(self) -> ChannelSyncCase:
        if len({s.sku for s in self.stock}) != len(self.stock):
            raise ValueError("List each SKU's stock once.")
        if len({(x.channel, x.sku) for x in self.listings}) != len(self.listings):
            raise ValueError("List each channel listing once.")
        return self


def _sync_lag(guardrails: Guardrails) -> timedelta:
    return timedelta(minutes=guardrails.max_inventory_sync_lag_minutes or 15)


@rule("marketplaces.compute_channel_safe_quantities", ChannelSyncCase)
def compute_channel_safe_quantities(case: ChannelSyncCase, guardrails: Guardrails, now: datetime) -> dict:
    """Per-channel quantities from a fresh count, less commitments and the safety buffer, never below zero."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=_sync_lag(guardrails), now=now, readback=True, stale_blocks=True)
    verdict.checks += ["quantity_only", "safety_buffer", "no_negative_stock"]
    buffer = guardrails.inventory_safety_buffer if guardrails.inventory_safety_buffer is not None else 2
    for change in case.requested_changes:
        extra = sorted(set(change) - QUANTITY_ONLY)
        if extra:
            verdict.block("not_quantity_only", f"A stock sync may change quantity only, not {', '.join(extra)}.", fields=extra)
    stock = {line.sku: line for line in case.stock}
    by_sku: dict[str, list[ChannelListing]] = {}
    for listing in case.listings:
        by_sku.setdefault(listing.sku, []).append(listing)
    updates = []
    for sku, listings in sorted(by_sku.items()):
        line = stock.get(sku)
        if line is None:
            verdict.block("stock_count_missing", f"No fresh stock count for {sku}; its listings were left alone.", sku=sku)
            continue
        if line.on_hand < 0:
            verdict.block("negative_stock", f"{sku} shows {line.on_hand} on hand. Fix the count before syncing.", sku=sku)
            continue
        sellable = max(0, line.on_hand - line.committed - buffer)
        shares = sum((x.share_pct for x in listings), Decimal(0))
        if shares > 100:
            verdict.flag("shares_over_100", f"{sku}'s channel shares add up to {pct(shares)}%; each was scaled down.", sku=sku)
        for listing in listings:
            share = listing.share_pct * 100 / shares if shares > 100 else listing.share_pct
            quantity = int(Decimal(sellable) * share / 100)
            if quantity != listing.listed_quantity:
                updates.append({"sku": sku, "channel": listing.channel, "quantity": quantity})
    return verdict.result(updates=updates, safety_buffer=buffer, update_fields=sorted(QUANTITY_ONLY))


class StockoutCase(Strict):
    stock: list[StockLine] = Field(min_length=1, max_length=500)
    listings: list[ChannelListing] = Field(min_length=1, max_length=2000)
    source: Source


@rule("marketplaces.trigger_cross_channel_stockout_pause", StockoutCase)
def trigger_cross_channel_stockout_pause(case: StockoutCase, guardrails: Guardrails, now: datetime) -> dict:
    """When sellable stock reaches zero, every channel stops selling it. Pausing never needs fresher data than selling."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=_sync_lag(guardrails), now=now, readback=True)
    verdict.checks.append("stockout")
    buffer = guardrails.inventory_safety_buffer if guardrails.inventory_safety_buffer is not None else 2
    stock = {line.sku: line for line in case.stock}
    pauses = []
    for listing in case.listings:
        line = stock.get(listing.sku)
        sellable = None if line is None else line.on_hand - line.committed - buffer
        if (line is None or sellable <= 0) and listing.listed_quantity > 0:
            pauses.append({"sku": listing.sku, "channel": listing.channel, "quantity": 0,
                           "reason": "no_count" if line is None else "stocked_out"})
    if any(p["reason"] == "no_count" for p in pauses):
        verdict.flag("paused_without_count", "Some listings were paused because no stock count arrived. Check the feed.")
    return verdict.result(pauses=pauses, safety_buffer=buffer)


class CostLine(Strict):
    label: Label
    minor: Minor


class MarginCase(Strict):
    sku: Sku
    currency: Currency
    price_minor: Annotated[int, Field(strict=True, ge=1, le=10**12)]
    baseline_supplier_cost_minor: Minor
    current_supplier_cost_minor: Minor
    shipping_minor: Minor = 0
    duties_minor: Minor = 0
    payment_fee_pct: Pct = Decimal(0)
    payment_fee_fixed_minor: Minor = 0
    ad_cost_per_order_minor: Minor = 0
    other_costs: list[CostLine] = Field(default_factory=list, max_length=20)
    supplier_quote_source: Source
    action: Literal["publish", "supplier_order", "review_only"] = "review_only"


@rule("marketplaces.detect_supplier_margin_drift", MarginCase)
def detect_supplier_margin_drift(case: MarginCase, guardrails: Guardrails, now: datetime) -> dict:
    """Landed margin after every per-order cost. Below the floor, publishing or ordering is blocked."""
    verdict = Verdict()
    check_source(verdict, case.supplier_quote_source, max_age=timedelta(days=7), now=now)
    verdict.checks += ["supplier_drift", "landed_margin"]
    fee = int((Decimal(case.price_minor) * case.payment_fee_pct / 100).to_integral_value()) + case.payment_fee_fixed_minor
    costs = {"supplier": case.current_supplier_cost_minor, "shipping": case.shipping_minor, "duties": case.duties_minor,
             "payment_fees": fee, "advertising": case.ad_cost_per_order_minor,
             **{f"other:{line.label}": line.minor for line in case.other_costs}}
    landed = sum(costs.values())
    margin_pct = Decimal(case.price_minor - landed) * 100 / case.price_minor
    floor = guardrails.min_net_margin_pct if guardrails.min_net_margin_pct is not None else guardrails.min_gross_margin_pct
    if floor is not None and margin_pct < Decimal(str(floor)):
        message = f"Landed margin is {pct(margin_pct)}%, below the {floor}% floor."
        if case.action == "review_only":
            verdict.flag("margin_below_floor", message)
        else:
            verdict.block("margin_below_floor", message + f" This {case.action.replace('_', ' ')} is blocked.")
    drift = None
    if case.baseline_supplier_cost_minor:
        drift = Decimal(case.current_supplier_cost_minor - case.baseline_supplier_cost_minor) * 100 / case.baseline_supplier_cost_minor
        limit = guardrails.max_supplier_cost_drift_pct
        if limit is not None and drift > Decimal(str(limit)):
            verdict.flag("supplier_cost_drift", f"The supplier cost rose {pct(drift)}%, above the {limit}% limit. Re-quote "
                         "or reprice.")
    return verdict.result(sku=case.sku, currency=case.currency, landed_cost_minor=landed, cost_breakdown=costs,
                          landed_margin_pct=pct(margin_pct), supplier_drift_pct=None if drift is None else pct(drift),
                          margin_floor_pct=floor)


class PodCutoffCase(Strict):
    product_ref: Ref
    order_at: AwareDatetime
    deliver_by: AwareDatetime
    production_days: Annotated[int, Field(strict=True, ge=0, le=60)]
    transit_days_max: Annotated[int, Field(strict=True, ge=0, le=60)]
    design_sample_approved: bool
    policy_signed_off: bool
    source: Source


@rule("marketplaces.check_seasonal_pod_cutoff", PodCutoffCase)
def check_seasonal_pod_cutoff(case: PodCutoffCase, guardrails: Guardrails, now: datetime) -> dict:
    """Promise a seasonal date only when the slowest production and transit still meet it."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=7), now=now)
    verdict.checks += ["cutoff", "sample_approval", "policy_signoff"]
    latest = case.order_at + timedelta(days=case.production_days + case.transit_days_max)
    slack = (case.deliver_by - latest).days
    if latest > case.deliver_by:
        verdict.block("misses_deliver_by", f"At the slowest, this arrives {-slack} days after {case.deliver_by.date()}. "
                      "Do not promise the date.")
    elif slack < 2:
        verdict.flag("tight_cutoff", "Less than two days of slack. Promise the date only with a faster shipping method.")
    if guardrails.seasonal_cutoff_month_day:
        month, day = (int(part) for part in guardrails.seasonal_cutoff_month_day.split("-"))
        try:
            cutoff = case.order_at.replace(month=month, day=day, hour=23, minute=59, second=59, microsecond=0)
        except ValueError:
            cutoff = None
        if cutoff is not None and case.order_at > cutoff and case.deliver_by.year == cutoff.year:
            verdict.block("past_seasonal_cutoff", f"Orders after {guardrails.seasonal_cutoff_month_day} miss the seasonal date.")
    if not case.design_sample_approved:
        verdict.block("design_sample_not_approved", "Approve a printed sample of this design before selling it.")
    if not case.policy_signed_off:
        verdict.block("policy_not_signed_off", "Sign off the shipping and returns policy for this product first.")
    return verdict.result(product_ref=case.product_ref, latest_arrival=latest.isoformat(), slack_days=slack)


Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
TRACKING_GRACE = timedelta(days=3)
SCAN_STALL = timedelta(days=5)


class Tracking(Strict):
    status: Literal["none", "label_created", "in_transit", "delivered", "exception", "returned"]
    carrier: Label | None = None
    number_ref: Ref | None = None
    last_scan_at: AwareDatetime | None = None
    source: Source


class OrderRiskCase(Strict):
    order_ref: Ref
    currency: Currency
    total_minor: Minor
    placed_at: AwareDatetime
    promised_delivery_by: AwareDatetime | None = None
    payment_risk: Literal["normal", "elevated", "highest", "unknown"]
    cvc_check: Literal["pass", "fail", "unavailable"] = "unavailable"
    address_check: Literal["pass", "fail", "unavailable"] = "unavailable"
    billing_country: Country
    shipping_country: Country
    first_order: bool
    payment_source: Source
    supplier_order_placed: bool = False
    tracking: Tracking | None = None


@rule("marketplaces.review_order_fraud_and_tracking", OrderRiskCase)
def review_order_fraud_and_tracking(case: OrderRiskCase, guardrails: Guardrails, now: datetime) -> dict:
    """Hold the supplier order on the processor's highest risk level, and review orders whose tracking stalls.

    A dropshipped order spends money with the supplier the moment it is placed, so a risky payment holds
    fulfilment until a person decides. The payment risk comes from the processor's readback, never from
    the storefront or a customer message.
    """
    verdict = Verdict()
    check_source(verdict, case.payment_source, max_age=timedelta(hours=1), now=now, readback=True)
    verdict.checks += ["payment_risk", "card_checks", "tracking"]
    if case.payment_risk == "highest":
        verdict.block("fraud_risk_highest", "The payment processor rates this order at its highest risk. Hold the supplier "
                      "order and review or refund it with the processor.")
    elif case.payment_risk == "elevated":
        verdict.flag("fraud_risk_elevated", "The payment processor rates this order at elevated risk. Check it before fulfilling.")
    elif case.payment_risk == "unknown":
        verdict.flag("fraud_risk_unknown", "No risk evaluation came back from the processor for this payment.")
    for name, value in (("cvc", case.cvc_check), ("address", case.address_check)):
        if value == "fail":
            verdict.flag(f"{name}_check_failed", f"The card {name} check failed.")
    if case.first_order and case.billing_country != case.shipping_country:
        verdict.flag("first_order_country_mismatch", f"A first order billed in {case.billing_country} ships to "
                     f"{case.shipping_country}.")
    tracking_state = "not_shipped"
    if case.supplier_order_placed:
        tracking = case.tracking
        if tracking is not None:
            check_source(verdict, tracking.source, max_age=timedelta(hours=24), now=now, readback=True)
        if tracking is None or tracking.status == "none":
            tracking_state = "missing"
            if now - case.placed_at > TRACKING_GRACE:
                verdict.flag("tracking_missing", "No tracking number three days after the supplier order. Ask the supplier.")
        else:
            tracking_state = tracking.status
            if tracking.status == "exception":
                verdict.flag("tracking_exception", "The carrier reports a delivery exception.")
            stalled = tracking.last_scan_at is not None and now - tracking.last_scan_at > SCAN_STALL
            if tracking.status in ("label_created", "in_transit") and stalled:
                verdict.flag("tracking_stalled", "No carrier scan for five days. Contact the supplier before the customer does.")
        if case.promised_delivery_by is not None and now > case.promised_delivery_by and tracking_state != "delivered":
            verdict.flag("past_promised_date", "The promised delivery date has passed. Tell the customer what happens next.")
    decision = "hold" if verdict.blocked else "review" if verdict.review else "proceed"
    return verdict.result(order_ref=case.order_ref, fulfilment_decision=decision, tracking_state=tracking_state,
                          risk_source="payment_processor_readback")


class PausedListing(Strict):
    channel: Label
    sku: Sku
    state: Literal["paused", "active"]
    paused_reason: Literal["stocked_out", "no_count", "kill_switch", "owner"] | None = None


class ReleaseRequest(Strict):
    channel: Label
    sku: Sku


class ReleaseCase(Strict):
    stock: list[StockLine] = Field(min_length=1, max_length=500)
    listings: list[PausedListing] = Field(min_length=1, max_length=2000)
    release: list[ReleaseRequest] = Field(min_length=1, max_length=500)
    source: Source


@rule("marketplaces.check_listing_release", ReleaseCase)
def check_listing_release(case: ReleaseCase, guardrails: Guardrails, now: datetime) -> dict:
    """A paused listing resumes only on a fresh count above the buffer. A kill-switch pause needs the owner.

    The payload cannot claim the owner released a kill switch: that release is always a review, which
    in live mode is an owner approval recorded by Gluons.
    """
    verdict = Verdict()
    check_source(verdict, case.source, max_age=_sync_lag(guardrails), now=now, readback=True, stale_blocks=True)
    verdict.checks += ["release_stock", "release_authority"]
    buffer = guardrails.inventory_safety_buffer if guardrails.inventory_safety_buffer is not None else 2
    stock = {line.sku: line for line in case.stock}
    listings = {(x.channel, x.sku): x for x in case.listings}
    resumes = []
    for request in case.release:
        listing = listings.get((request.channel, request.sku))
        where = f"{request.sku} on {request.channel}"
        if listing is None:
            verdict.block("listing_unknown", f"{where} is not a known listing.", sku=request.sku, channel=request.channel)
            continue
        if listing.state == "active":
            verdict.flag("already_active", f"{where} is already selling.", sku=request.sku, channel=request.channel)
            continue
        line = stock.get(request.sku)
        if line is None:
            verdict.block("stock_count_missing", f"No fresh stock count for {request.sku}; {where} stays paused.", sku=request.sku)
            continue
        channels = sum(1 for x in case.listings if x.sku == request.sku and
                       (x.state == "active" or any(r.sku == x.sku and r.channel == x.channel for r in case.release)))
        sellable = line.on_hand - line.committed - buffer
        if sellable <= 0:
            verdict.block("release_without_stock", f"{where} has no sellable stock above the buffer of {buffer}.",
                          sku=request.sku, channel=request.channel)
            continue
        if listing.paused_reason in ("kill_switch", "owner"):
            verdict.flag("owner_release_required", f"{where} was paused by the owner or the kill switch. Only the owner "
                         "can resume it.", sku=request.sku, channel=request.channel)
        resumes.append({"sku": request.sku, "channel": request.channel, "quantity": sellable // max(channels, 1)})
    return verdict.result(resumes=resumes, safety_buffer=buffer, update_fields=sorted(QUANTITY_ONLY))
