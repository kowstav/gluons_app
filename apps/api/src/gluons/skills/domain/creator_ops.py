"""Creator business rules: refund-linked access revocation, licence keys, webhook drift and newsletters.

A refund and an access change are two provider records that can arrive in either order. These rules
pass only when both have been read back from the providers and agree, so a delayed or lost event
leaves the case open for review instead of leaving a refunded customer with access, or a paying one
without it. Gluons never invents licence keys: the provider issues them and these rules verify the
readback.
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
    Pct,
    Ref,
    Source,
    Strict,
    Verdict,
    check_source,
    pct,
    rule,
)

READBACK_MAX_AGE = timedelta(minutes=30)


class RefundReadback(Strict):
    refund_ref: Ref
    status: Literal["pending", "succeeded", "failed", "canceled"]
    amount_minor: Minor
    currency: Currency
    refunded_at: AwareDatetime | None = None
    source: Source


class AccessReadback(Strict):
    enrolment_ref: Ref
    status: Literal["active", "revoked", "suspended", "not_found"]
    changed_at: AwareDatetime | None = None
    source: Source


class RevocationCase(Strict):
    order_ref: Ref
    paid_minor: Minor
    currency: Currency
    refund: RefundReadback
    access: AccessReadback


@rule("creator.verify_course_refund_revocation", RevocationCase)
def verify_course_refund_revocation(case: RevocationCase, guardrails: Guardrails, now: datetime) -> dict:
    """A full refund ends access; both facts must be read back and must agree."""
    verdict = Verdict()
    for source in (case.refund.source, case.access.source):
        check_source(verdict, source, max_age=READBACK_MAX_AGE, now=now,
                     readback=guardrails.access_revocation_readback_required is not False)
    verdict.checks += ["refund_state", "access_state", "ordering"]
    refund, access = case.refund, case.access
    full = refund.currency == case.currency and refund.amount_minor >= case.paid_minor
    next_action = "none"
    if refund.status != "succeeded":
        verdict.flag("refund_not_settled", f"The refund is {refund.status}. Keep access until it succeeds.")
    elif not full:
        verdict.flag("partial_refund", "A partial refund does not end access by itself. Decide this case yourself.")
    elif access.status == "active":
        verdict.block("access_still_active", "The refund succeeded but the customer still has access. Revoke it, then "
                      "read the enrolment back.")
        next_action = "revoke_access"
    elif access.status in ("revoked", "suspended"):
        if refund.refunded_at and access.changed_at and access.changed_at < refund.refunded_at - timedelta(days=1):
            verdict.flag("access_ended_before_refund", "Access ended a day or more before the refund. Check it was this refund.")
    else:
        verdict.flag("enrolment_not_found", "The course platform has no matching enrolment. Check the order link.")
    return verdict.result(order_ref=case.order_ref, refund_status=refund.status, access_status=access.status,
                          full_refund=full, next_action=next_action)


class LicenseReadback(Strict):
    status: Literal["active", "inactive", "expired", "disabled"]
    order_ref: Ref
    product_ref: Ref
    activation_limit: Annotated[int, Field(strict=True, ge=0, le=10_000)] | None = None
    key_last4: Annotated[str, Field(pattern=r"^[A-Za-z0-9]{4}$")]
    source: Source


class LicenseCase(Strict):
    order_ref: Ref
    product_ref: Ref
    order_status: Literal["pending", "paid", "refunded", "partially_refunded", "failed"]
    order_source: Source
    expected_activation_limit: Annotated[int, Field(strict=True, ge=0, le=10_000)] | None = None
    licence: LicenseReadback | None = None


@rule("creator.mint_and_verify_license_key", LicenseCase)
def mint_and_verify_license_key(case: LicenseCase, guardrails: Guardrails, now: datetime) -> dict:
    """Decide whether the provider should issue a key, then verify the key it issued. Only the last four characters are kept."""
    verdict = Verdict()
    check_source(verdict, case.order_source, max_age=READBACK_MAX_AGE, now=now, readback=True)
    verdict.checks += ["paid_order", "licence_readback"]
    decision = "wait"
    if case.order_status in ("refunded", "failed"):
        decision = "revoke" if case.licence and case.licence.status == "active" else "none"
        if decision == "revoke":
            verdict.block("licence_active_after_refund", "The order is refunded but its licence is active. Disable it.")
    elif case.order_status == "partially_refunded":
        verdict.flag("partial_refund", "Partially refunded order: decide whether the licence stays active.")
    elif case.order_status == "pending":
        verdict.flag("order_not_paid", "The order is not paid yet. Do not issue a licence.")
    elif case.licence is None:
        decision = "issue"
    else:
        lic = case.licence
        check_source(verdict, lic.source, max_age=READBACK_MAX_AGE, now=now, readback=True)
        decision = "verified"
        if lic.order_ref != case.order_ref or lic.product_ref != case.product_ref:
            verdict.block("licence_mismatch", "The licence belongs to a different order or product.")
        if lic.status != "active":
            verdict.block("licence_not_active", f"The licence is {lic.status}, not active.")
        if case.expected_activation_limit is not None and lic.activation_limit != case.expected_activation_limit:
            verdict.flag("activation_limit_mismatch", f"The licence allows {lic.activation_limit} activations, "
                         f"not {case.expected_activation_limit}.")
    return verdict.result(order_ref=case.order_ref, decision=decision,
                          key_last4=case.licence.key_last4 if case.licence else None)


class Subscription(Strict):
    provider: Label
    endpoint_ref: Ref
    event_types: list[Label] = Field(min_length=1, max_length=50)


class ObservedSubscription(Subscription):
    enabled: bool
    last_delivery_at: AwareDatetime | None = None
    recent_failures: Count = 0


class DriftCase(Strict):
    expected: list[Subscription] = Field(min_length=1, max_length=50)
    observed: list[ObservedSubscription] = Field(max_length=100)
    max_quiet_hours: Annotated[int, Field(strict=True, ge=1, le=24 * 30)] = 24
    source: Source

    @model_validator(mode="after")
    def _unique(self) -> DriftCase:
        keys = [(s.provider, s.endpoint_ref) for s in self.expected]
        if len(set(keys)) != len(keys):
            raise ValueError("List each expected subscription once.")
        return self


@rule("creator.check_zap_or_webhook_drift", DriftCase)
def check_zap_or_webhook_drift(case: DriftCase, guardrails: Guardrails, now: datetime) -> dict:
    """Compare the subscriptions the business relies on with what the provider reports now."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(hours=1), now=now, readback=True)
    verdict.checks.append("subscription_drift")
    lag = timedelta(hours=case.max_quiet_hours)
    observed = {(s.provider, s.endpoint_ref): s for s in case.observed}
    rows = []
    for want in case.expected:
        got = observed.get((want.provider, want.endpoint_ref))
        row = {"provider": want.provider, "endpoint_ref": want.endpoint_ref}
        if got is None:
            verdict.block("subscription_missing", f"{want.provider} no longer sends to {want.endpoint_ref}.", **row)
            rows.append({**row, "state": "missing"})
            continue
        missing = sorted(set(want.event_types) - set(got.event_types))
        state = "ok"
        if not got.enabled:
            verdict.block("subscription_disabled", f"{want.provider} disabled the subscription to {want.endpoint_ref}.", **row)
            state = "disabled"
        elif missing:
            verdict.block("events_missing", f"{want.provider} no longer sends {', '.join(missing)}.", **row, missing=missing)
            state = "drifted"
        elif got.recent_failures:
            verdict.flag("delivery_failures", f"{got.recent_failures} recent deliveries to {want.endpoint_ref} failed.", **row)
            state = "failing"
        elif got.last_delivery_at is None or now - got.last_delivery_at > lag:
            verdict.flag("quiet_subscription", f"No delivery to {want.endpoint_ref} recently. Check it is still wired up.", **row)
            state = "quiet"
        rows.append({**row, "state": state, "missing_events": missing,
                     "extra_events": sorted(set(got.event_types) - set(want.event_types))})
    return verdict.result(subscriptions=rows)


class NewsletterCase(Strict):
    subscribers: Count
    consent_basis: Literal["double_opt_in", "single_opt_in", "imported_unknown", "purchased"]
    open_rate_pct: Pct
    click_rate_pct: Pct
    issues_per_week: Annotated[int, Field(strict=True, ge=1, le=7)]
    sponsor_slots_per_issue: Annotated[int, Field(strict=True, ge=0, le=5)]
    sponsor_cpm_minor: Minor | None = None
    currency: Currency
    sponsorship_disclosed: bool
    referral_rewards: list[Annotated[int, Field(strict=True, ge=1, le=100_000)]] = Field(default_factory=list, max_length=6)
    source: Source


@rule("creator.build_newsletter_flywheel_plan", NewsletterCase)
def build_newsletter_flywheel_plan(case: NewsletterCase, guardrails: Guardrails, now: datetime) -> dict:
    """A weekly plan with estimated sponsor income. Consent and disclosure come before growth."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=14), now=now)
    verdict.checks += ["consent_basis", "sponsor_disclosure"]
    if case.consent_basis in ("imported_unknown", "purchased"):
        verdict.block("consent_unproven", "Send only to subscribers who opted in. Re-confirm consent before the next issue.")
    elif case.consent_basis == "single_opt_in":
        verdict.flag("single_opt_in", "Single opt-in lists bounce and complain more. Consider confirming subscribers.")
    if case.sponsor_slots_per_issue and not case.sponsorship_disclosed:
        verdict.block("sponsorship_undisclosed", "Label every sponsored placement as sponsored.")
    opens = int(Decimal(case.subscribers) * case.open_rate_pct / 100)
    sponsor = None
    if case.sponsor_slots_per_issue and case.sponsor_cpm_minor is not None:
        per_issue = opens * case.sponsor_cpm_minor // 1000 * case.sponsor_slots_per_issue
        sponsor = {"per_issue_minor": per_issue, "per_month_minor": per_issue * case.issues_per_week * 52 // 12,
                   "currency": case.currency, "basis": "estimated_from_opens_and_cpm", "measured": False}
    milestones = [{"referrals": n, "status": "planned"} for n in sorted(set(case.referral_rewards))]
    return verdict.result(issues_per_week=case.issues_per_week, expected_opens_per_issue=opens,
                          click_rate_pct=pct(case.click_rate_pct), sponsorship=sponsor, referral_milestones=milestones,
                          basis="owner_supplied_metrics", measured=False)


class PaymentReadback(Strict):
    payment_ref: Ref
    order_ref: Ref
    status: Literal["pending", "succeeded", "failed", "refunded", "partially_refunded", "disputed"]
    amount_minor: Minor
    currency: Currency
    source: Source


class EnrolmentReadback(Strict):
    status: Literal["none", "pending", "active", "revoked"]
    enrolment_ref: Ref | None = None
    order_ref: Ref | None = None
    cohort_ref: Ref | None = None
    source: Source


class Cohort(Strict):
    cohort_ref: Ref
    starts_at: AwareDatetime
    capacity: Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
    enrolled: Count


class GrantCase(Strict):
    order_ref: Ref
    price_minor: Minor
    currency: Currency
    payment: PaymentReadback
    enrolment: EnrolmentReadback
    cohort: Cohort | None = None


@rule("creator.verify_course_access_grant", GrantCase)
def verify_course_access_grant(case: GrantCase, guardrails: Guardrails, now: datetime) -> dict:
    """Course access follows the payment provider's current record, whatever order the events arrived in."""
    verdict = Verdict()
    check_source(verdict, case.payment.source, max_age=READBACK_MAX_AGE, now=now, readback=True)
    check_source(verdict, case.enrolment.source, max_age=READBACK_MAX_AGE, now=now, readback=True)
    verdict.checks += ["payment_link", "access_matches_payment", "cohort_capacity"]
    payment, enrolment = case.payment, case.enrolment
    if payment.order_ref != case.order_ref:
        verdict.block("payment_mismatch", "This payment belongs to a different order.")
    if enrolment.order_ref is not None and enrolment.order_ref != case.order_ref:
        verdict.block("enrolment_mismatch", "This enrolment was created for a different order.")
    action = "none"
    if payment.status == "succeeded":
        if payment.currency != case.currency or payment.amount_minor < case.price_minor:
            verdict.block("underpaid", "The payment is less than the course price. Reconcile it before granting access.")
        elif enrolment.status in ("none", "pending"):
            action = "grant_access"
            cohort = case.cohort
            if cohort is not None and cohort.enrolled >= cohort.capacity:
                verdict.flag("cohort_full", f"Cohort {cohort.cohort_ref} is full. Offer the next cohort or a refund.")
            elif cohort is not None and cohort.starts_at < now:
                verdict.flag("cohort_started", "This cohort has started. Confirm a late joiner gets the recordings.")
        elif enrolment.status == "revoked":
            verdict.flag("revoked_while_paid", "Access was revoked although the payment stands. Check why before restoring it.")
    elif payment.status == "pending":
        if enrolment.status == "active":
            verdict.flag("access_before_payment", "Access is active while the payment is still pending.")
    elif payment.status == "failed":
        if enrolment.status == "active":
            action = "revoke_access"
            verdict.block("access_without_payment", "The payment failed but access is active.")
    elif payment.status == "refunded":
        if enrolment.status in ("active", "pending"):
            action = "revoke_access"
            verdict.block("access_after_refund", "The payment was refunded but access remains. Revoke it, then read it back.")
    elif payment.status == "partially_refunded":
        verdict.flag("partial_refund", "A partial refund normally keeps access. Confirm what was agreed.")
    else:
        verdict.flag("dispute_open", "The payment is disputed. Keep evidence of access and use for the response.")
    return verdict.result(order_ref=case.order_ref, next_action=action, payment_status=payment.status,
                          access=enrolment.status, decided_from="provider_readback")


class SponsorInvoice(Strict):
    invoice_ref: Ref
    status: Literal["draft", "open", "paid", "void", "uncollectible"]
    amount_minor: Minor
    currency: Currency
    source: Source


class IssueCase(Strict):
    issue_ref: Ref
    scheduled_for: AwareDatetime
    content_review: Literal["approved", "pending", "changes_requested"]
    consent_basis: Literal["double_opt_in", "single_opt_in", "imported_unknown", "purchased"]
    audience_count: Count
    audience_source: Source
    sponsored: bool = False
    sponsor_ref: Ref | None = None
    disclosure_label: Label | None = None
    sponsor_copy_approved: bool = False
    sponsor_invoice: SponsorInvoice | None = None
    prepayment_required: bool = True


@rule("creator.check_sponsored_issue_release", IssueCase)
def check_sponsored_issue_release(case: IssueCase, guardrails: Guardrails, now: datetime) -> dict:
    """An issue goes out only with approved content, an opted-in list and every sponsorship labelled and agreed."""
    verdict = Verdict()
    check_source(verdict, case.audience_source, max_age=timedelta(hours=24), now=now, readback=True)
    verdict.checks += ["content_approval", "consent_basis", "sponsor_disclosure", "sponsor_payment"]
    if case.content_review != "approved":
        verdict.block("content_not_approved", "The owner has not approved this issue's content.")
    if case.consent_basis in ("imported_unknown", "purchased"):
        verdict.block("consent_unproven", "Send only to subscribers who opted in.")
    if case.sponsored:
        if not case.disclosure_label:
            verdict.block("sponsorship_undisclosed", "Label the sponsored placement before sending.")
        if case.sponsor_ref is None:
            verdict.flag("sponsor_unknown", "Name the sponsor this placement is for.")
        if not case.sponsor_copy_approved:
            verdict.flag("sponsor_copy_unapproved", "The sponsor has not approved the placement copy.")
        invoice = case.sponsor_invoice
        if invoice is not None:
            check_source(verdict, invoice.source, max_age=timedelta(hours=24), now=now, readback=True)
        if case.prepayment_required and (invoice is None or invoice.status != "paid"):
            verdict.flag("sponsor_unpaid", "The sponsor invoice is not paid and your terms ask for prepayment.")
    if case.scheduled_for < now:
        verdict.flag("schedule_in_past", "The scheduled send time has passed. Pick a new one.")
    return verdict.result(issue_ref=case.issue_ref, audience_count=case.audience_count,
                          next_action="schedule_send" if not verdict.blocked else "hold", send_requires_owner_approval=True)
