"""Regional decision rules: India payment rails and paperwork, return-policy clauses, Stripe descriptors.

These rules prepare decisions and drafts; they never file, register or publish anything, and they
never call a result compliant. Every output is general guidance marked for review by the owner and,
for legal or tax substance, a qualified professional. Statutory references are recorded with their
sources in docs/research/regional_rules_current.md.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field

from gluons.archetypes.catalog import BusinessModel
from gluons.archetypes.recommender import DIGITAL_MODELS, payment_rail
from gluons.skills.domain.verdicts import Guardrails, Label, Source, Strict, Verdict, check_source, rule

LEGAL_REVIEW = "qualified_review_required"


class IndiaRailCase(Strict):
    business_model: BusinessModel
    target_market: Literal["domestic", "international", "both"]
    payment_preference: Literal["no_preference", "stripe_direct", "razorpay", "merchant_of_record"] = "no_preference"
    has_gstin: bool
    has_lut_current_year: bool = False
    has_iec: bool = False
    ships_physical_goods: bool
    source: Source


@rule("compliance.select_india_payment_rail", IndiaRailCase)
def select_india_payment_rail(case: IndiaRailCase, guardrails: Guardrails, now: datetime) -> dict:
    """The recommender's rail, plus the paperwork the owner must hold before the first export sale."""
    verdict = Verdict()
    check_source(verdict, case.source, max_age=timedelta(days=90), now=now)
    verdict.checks += ["payment_rail", "export_paperwork"]
    rail = payment_rail("IN", case.business_model, case.target_market, case.payment_preference)
    exporting = case.target_market != "domestic"
    flags = []
    if exporting:
        flags.append({"id": "e_fira", "required": True, "held": None,
                      "note": "Keep the e-FIRA (foreign inward remittance advice) for every export payment."})
        if rail["rail"] != "merchant_of_record" or case.ships_physical_goods:
            flags.append({"id": "gst_registration", "required": True, "held": case.has_gstin})
            flags.append({"id": "lut", "required": True, "held": case.has_lut_current_year,
                          "note": "A Letter of Undertaking for this financial year lets exports go without paying IGST."})
        if case.ships_physical_goods:
            flags.append({"id": "iec", "required": True, "held": case.has_iec})
    for flag in flags:
        if flag["held"] is False:
            verdict.flag(f"{flag['id']}_missing", f"Obtain {flag['id'].upper().replace('_', ' ')} before the first export sale.")
    if case.payment_preference == "stripe_direct":
        verdict.flag("stripe_direct_unconfirmed", "Direct Stripe is not assumed to be available to Indian entities. Confirm "
                     "eligibility before building on it.")
    if exporting and case.business_model in DIGITAL_MODELS and rail["rail"] != "merchant_of_record":
        verdict.flag("foreign_indirect_tax", "Selling digital goods abroad without a merchant of record leaves foreign "
                     "VAT/GST with you.")
    verdict.flag(LEGAL_REVIEW, "This is general guidance, not tax advice. A chartered accountant confirms the rail and "
                 "paperwork before the first sale.")
    return verdict.result(rail=rail["rail"], providers=rail["providers"], why=rail["why"], paperwork=flags,
                          basis="general_guidance_not_tax_advice", review=LEGAL_REVIEW)


class ReturnPolicyCase(Strict):
    markets: list[Literal["EU", "UK", "US", "IN"]] = Field(min_length=1, max_length=4)
    sells_personalised_goods: bool
    sells_standard_goods: bool
    store_return_window_days: Annotated[int, Field(strict=True, ge=0, le=365)]
    contact_email_ref: Label


_CLAUSES = {
    "personalised_eu": ("EU", "Items made to your specifications or clearly personalised cannot be returned for a change "
                        "of mind (Consumer Rights Directive 2011/83/EU, Art. 16(c)). This does not affect your rights "
                        "if the item is faulty or not as described."),
    "personalised_uk": ("UK", "Items made to your specifications or clearly personalised cannot be cancelled for a change "
                        "of mind (Consumer Contracts Regulations 2013, reg. 28(1)(b)). Your rights under the Consumer "
                        "Rights Act 2015 for faulty or misdescribed goods still apply."),
    "withdrawal_eu_uk": ("EU/UK", "For other items you may cancel within 14 days of receiving them without giving a "
                         "reason, and we will refund you."),
    "faulty_eu": ("EU", "If an item is faulty or not as described, you are entitled to a repair, replacement or refund "
                  "under the EU legal guarantee (Directive (EU) 2019/771)."),
    "faulty_uk": ("UK", "If an item is faulty or not as described, you can reject it for a full refund within 30 days "
                  "(Consumer Rights Act 2015, s. 22), or ask for a repair or replacement."),
}


@rule("compliance.generate_custom_goods_return_policy", ReturnPolicyCase)
def generate_custom_goods_return_policy(case: ReturnPolicyCase, guardrails: Guardrails, now: datetime) -> dict:
    """A draft policy whose personalised-goods exception never reaches faulty goods. Always reviewed before use."""
    verdict = Verdict()
    verdict.checks += ["statutory_minimums", "faulty_goods_preserved"]
    markets = set(case.markets)
    keys = []
    if case.sells_personalised_goods:
        keys += [k for k, m in (("personalised_eu", "EU"), ("personalised_uk", "UK")) if m in markets]
    if case.sells_standard_goods and markets & {"EU", "UK"}:
        keys.append("withdrawal_eu_uk")
        if case.store_return_window_days < 14:
            verdict.flag("window_below_statutory", "EU and UK customers get at least 14 days to cancel standard items; the "
                         "store window cannot be shorter for them.")
    keys += [k for k, m in (("faulty_eu", "EU"), ("faulty_uk", "UK")) if m in markets]
    clauses = [{"id": k, "market": _CLAUSES[k][0], "text": _CLAUSES[k][1]} for k in keys]
    clauses.append({"id": "store_window", "market": "all",
                    "text": f"You can return unused items in their original condition within {case.store_return_window_days} "
                            f"days. Contact {case.contact_email_ref} to start a return."})
    if markets & {"US", "IN"}:
        verdict.flag("local_rules_not_drafted", "US state and Indian consumer rules are not drafted here. Add them with "
                     "your adviser.")
    verdict.flag("legal_review_required", "This is a draft. Have it reviewed before you publish it.")
    return verdict.result(clauses=clauses, status_label="draft_requires_legal_review", review=LEGAL_REVIEW)


_DESCRIPTOR_FORBIDDEN = re.compile(r"[<>\\'\"*]")
_LATIN = re.compile(r"^[\x20-\x7E]*$")


class DescriptorCase(Strict):
    statement_descriptor: Annotated[str, Field(max_length=40)]
    prefix: Annotated[str, Field(max_length=40)] | None = None
    customer_regions: list[Literal["EEA", "UK", "IN", "US", "OTHER"]] = Field(min_length=1, max_length=5)
    integration: Literal["checkout_session", "payment_intents", "legacy_charges"]
    three_d_secure: Literal["automatic", "any", "disabled"] = "automatic"


def _descriptor_problems(value: str, *, low: int, high: int, name: str) -> list[str]:
    problems = []
    if not low <= len(value) <= high:
        problems.append(f"The {name} needs {low} to {high} characters; it has {len(value)}.")
    if not re.search(r"[A-Za-z]", value):
        problems.append(f"The {name} needs at least one letter.")
    if not _LATIN.fullmatch(value):
        problems.append(f"The {name} must use Latin characters only.")
    if _DESCRIPTOR_FORBIDDEN.search(value):
        problems.append(f"The {name} cannot contain < > \\ ' \" or *.")
    return problems


@rule("compliance.validate_stripe_descriptor_and_3ds", DescriptorCase)
def validate_stripe_descriptor_and_3ds(case: DescriptorCase, guardrails: Guardrails, now: datetime) -> dict:
    """Descriptor format per Stripe's documented rules, and an integration that can run 3DS where it is required."""
    verdict = Verdict()
    verdict.checks += ["descriptor_format", "strong_authentication"]
    for problem in _descriptor_problems(case.statement_descriptor, low=5, high=22, name="statement descriptor"):
        verdict.block("descriptor_invalid", problem)
    if case.prefix is not None:
        for problem in _descriptor_problems(case.prefix, low=2, high=10, name="descriptor prefix"):
            verdict.block("prefix_invalid", problem)
    strong_auth = sorted(set(case.customer_regions) & {"EEA", "UK", "IN"})
    if strong_auth:
        if case.integration == "legacy_charges":
            verdict.block("no_3ds_support", f"Customers in {', '.join(strong_auth)} need card authentication (3DS). Use "
                          "Checkout or Payment Intents instead of the legacy Charges API.")
        if case.three_d_secure == "disabled":
            verdict.block("3ds_disabled", f"Card authentication cannot be turned off for customers in {', '.join(strong_auth)}.")
    return verdict.result(statement_descriptor=case.statement_descriptor, strong_authentication_regions=strong_auth,
                          basis="provider_documentation")
