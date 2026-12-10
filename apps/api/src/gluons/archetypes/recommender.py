"""Deterministic archetype fit scoring.

No model is involved. The same profile and catalog always produce the same ranking, the weights
are published with every result, and each point is traceable to a stated reason. Hard checks
remove an archetype entirely; softer mismatches stay visible as warnings. Scores rank options
for a conversation with the owner; they do not predict revenue.
"""
from __future__ import annotations

from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from gluons.archetypes.catalog import Archetype, ArchetypeCatalog, Strength
from gluons.passport import SENSITIVE_MARKERS

SCORING_VERSION = "1"
CapitalBand = Literal["under_250", "250_1000", "1000_5000", "5000_plus"]
HoursBand = Literal["under_10", "10_25", "25_plus"]
TargetMarket = Literal["domestic", "us_eu_global", "both"]
AudiencePreference = Literal["b2b", "b2c", "both"]
ModelPreference = Literal["physical_goods", "digital_knowledge", "services_agency", "software_tools", "open"]
InventoryAppetite = Literal["none", "pod_or_dropship", "bulk_inventory", "local_service"]
PaymentPreference = Literal["stripe_direct", "merchant_of_record", "razorpay", "undecided"]

CAPITAL_BANDS: dict[str, tuple[int, int | None]] = {
    "under_250": (0, 249), "250_1000": (250, 1000), "1000_5000": (1000, 5000), "5000_plus": (5000, None),
}
HOURS_BANDS: dict[str, tuple[int, int | None]] = {"under_10": (0, 9), "10_25": (10, 25), "25_plus": (25, None)}
WEIGHTS = {"capital": 25, "time": 15, "skills": 20, "business_model": 15, "audience": 10, "operations": 10, "interests": 5}
# How well an owner's stated appetite fits the operations an archetype needs: 2 full, 1 partial, 0 incompatible.
OPERATIONS_FIT: dict[str, dict[str, int]] = {
    "none": {"none": 2, "pod_or_dropship": 1, "bulk_inventory": 0, "local_service": 1},
    "pod_or_dropship": {"none": 2, "pod_or_dropship": 2, "bulk_inventory": 1, "local_service": 1},
    "bulk_inventory": {"none": 2, "pod_or_dropship": 2, "bulk_inventory": 2, "local_service": 1},
    "local_service": {"none": 2, "pod_or_dropship": 1, "bulk_inventory": 1, "local_service": 2},
}
DIGITAL_MODELS = frozenset({"digital_knowledge", "software_tools"})


class DiscoveryProfile(BaseModel):
    """What the owner told Gluons. Every field is a stated preference, never verified fact."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    capital_band: CapitalBand
    weekly_hours: HoursBand
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
    target_market: TargetMarket = "domestic"
    audience: AudiencePreference = "both"
    strengths: list[Strength] = Field(default_factory=list, max_length=8)
    business_model_preference: ModelPreference = "open"
    inventory_appetite: InventoryAppetite = "none"
    payment_preference: PaymentPreference = "undecided"
    interest_tags: list[Annotated[str, Field(min_length=2, max_length=40)]] = Field(default_factory=list, max_length=10)

    @field_validator("country", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("strengths")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return sorted(set(value))

    @field_validator("interest_tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        if any(SENSITIVE_MARKERS.search(tag) for tag in value):
            raise ValueError("Interest tags must be short topics without credentials or identifiers.")
        return sorted({" ".join(tag.casefold().split()) for tag in value})

    def facts(self) -> dict[str, Any]:
        capital_low, capital_high = CAPITAL_BANDS[self.capital_band]
        hours_low, hours_high = HOURS_BANDS[self.weekly_hours]
        return {
            **self.model_dump(), "capital_min_usd": capital_low, "capital_max_usd": capital_high,
            "weekly_hours_min": hours_low, "weekly_hours_max": hours_high,
            "cross_border": self.target_market != "domestic",
        }


def _half_up(value: Fraction) -> int:
    return int(value + Fraction(1, 2)) if value >= 0 else -int(-value + Fraction(1, 2))


def _capital(profile: DiscoveryProfile, archetype: Archetype, reasons: list[str], blocked: list[str]) -> Fraction:
    _, high = CAPITAL_BANDS[profile.capital_band]
    tier = archetype.capital_tier_usd
    if high is not None and high < tier.min:
        blocked.append(f"Needs at least ${tier.min:,} to start; the selected budget tops out at ${high:,}.")
        return Fraction(0)
    if high is None or high >= tier.recommended:
        reasons.append(f"Budget covers the recommended ${tier.recommended:,} start.")
        return Fraction(WEIGHTS["capital"])
    span = tier.recommended - tier.min
    partial = Fraction(10) + (Fraction(15) * (high - tier.min) / span if span else Fraction(0))
    reasons.append(f"Budget covers the ${tier.min:,} minimum but not the ${tier.recommended:,} recommended start.")
    return partial


def _time(profile: DiscoveryProfile, archetype: Archetype, warnings: list[str]) -> Fraction:
    _, high = HOURS_BANDS[profile.weekly_hours]
    if high is None or high >= archetype.weekly_hours_min:
        return Fraction(WEIGHTS["time"])
    warnings.append(f"Usually needs {archetype.weekly_hours_min}+ hours a week; the selected time is below that.")
    return Fraction(7) if high * 5 >= archetype.weekly_hours_min * 3 else Fraction(0)


def _skills(profile: DiscoveryProfile, archetype: Archetype, reasons: list[str]) -> Fraction:
    total = sum(a.weight for a in archetype.skill_affinities)
    matched = [a for a in archetype.skill_affinities if a.skill in profile.strengths]
    if matched:
        reasons.append("Uses your strengths: " + ", ".join(a.skill.replace("_", " ") for a in matched) + ".")
    return Fraction(WEIGHTS["skills"] * sum(a.weight for a in matched), total)


def _model(profile: DiscoveryProfile, archetype: Archetype, reasons: list[str]) -> Fraction:
    if profile.business_model_preference == "open":
        return Fraction(10)
    if profile.business_model_preference == archetype.business_model:
        reasons.append("Matches the kind of business you prefer.")
        return Fraction(WEIGHTS["business_model"])
    return Fraction(0)


def _audience(profile: DiscoveryProfile, archetype: Archetype, warnings: list[str]) -> Fraction:
    served = set(archetype.audience)
    if profile.audience == "both":
        return Fraction(WEIGHTS["audience"]) if len(served) == 2 else Fraction(7)
    if profile.audience in served:
        return Fraction(WEIGHTS["audience"])
    warnings.append(f"Mostly sells to {' and '.join(sorted(a.upper() for a in served))} customers.")
    return Fraction(0)


def _operations(profile: DiscoveryProfile, archetype: Archetype, warnings: list[str], blocked: list[str]) -> Fraction:
    fit = OPERATIONS_FIT[profile.inventory_appetite][archetype.inventory_profile]
    if fit == 0:
        blocked.append("Requires holding and shipping inventory, which you chose to avoid.")
        return Fraction(0)
    if fit == 1:
        warnings.append("Day-to-day operations differ from the working style you chose.")
        return Fraction(4)
    return Fraction(WEIGHTS["operations"])


def _interests(profile: DiscoveryProfile, archetype: Archetype, reasons: list[str]) -> Fraction:
    hits = sorted({tag for tag in profile.interest_tags for known in archetype.interest_tags
                   if tag == known or (len(tag) >= 4 and (tag in known or known in tag))})
    if hits:
        reasons.append("Fits your interests: " + ", ".join(hits) + ".")
        return Fraction(WEIGHTS["interests"])
    return Fraction(0)


def payment_rail(country: str, business_model: str, target_market: str, payment_preference: str = "undecided") -> dict[str, Any]:
    """Region-aware payment routing used by the recommender and the compliance skill."""
    selling_abroad = target_market != "domestic"
    if country == "IN":
        if business_model in DIGITAL_MODELS and selling_abroad:
            rail, providers = "merchant_of_record", ["paddle", "lemon_squeezy"]
            why = ("Stripe India accounts are invite-only. A merchant of record sells globally, handles foreign VAT/GST "
                   "and pays out as a single export remittance.")
        elif selling_abroad and business_model == "services_agency":
            rail, providers = "india_psp_international", ["razorpay", "paddle"]
            why = "Use Razorpay with international payments enabled, or a merchant of record for productized digital services."
        else:
            rail, providers = "india_psp", ["razorpay"]
            why = "Razorpay supports UPI, cards and net banking for domestic Indian customers."
        if payment_preference == "stripe_direct":
            why += " Direct Stripe is not assumed to be available for Indian entities; confirm eligibility first."
        return {"rail": rail, "providers": providers, "why": why}
    if business_model in DIGITAL_MODELS and selling_abroad:
        return {"rail": "merchant_of_record_or_stripe_tax", "providers": ["paddle", "lemon_squeezy", "stripe"],
                "why": "Selling digital goods across borders creates VAT/GST collection duties. A merchant of record takes them on."}
    return {"rail": "direct_processor", "providers": ["stripe"], "why": "A direct processor fits domestic sales."}


def advisory(country: str, target_market: str, payment_preference: str, ranked: list[Archetype]) -> dict[str, Any] | None:
    """Cross-border and India-specific obligations for the given archetypes. General guidance, not tax advice."""
    if country != "IN" and target_market == "domestic":
        return None
    rails = {a.id: payment_rail(country, a.business_model, target_market, payment_preference) for a in ranked}
    if country != "IN":
        return {"country": country, "cross_border": True, "payment_rails": rails,
                "obligations": ["Check VAT/GST collection duties in each destination before the first sale.",
                                "Customs duties and restricted goods rules apply to physical exports."],
                "basis": "general_guidance_not_tax_advice"}
    physical = any(a.business_model == "physical_goods" for a in ranked)
    obligations = []
    if target_market != "domestic":
        obligations.append("Digital and service exports: GST registration and an annual LUT to export without IGST; keep e-FIRA "
                           "records for every foreign remittance.")
        if physical:
            obligations.append("Physical exports: Importer Exporter Code (IEC), AD Code registration at the shipping port, and shipping bills.")
    obligations.append("Food businesses need FSSAI registration or a licence before selling.")
    return {"country": "IN", "cross_border": target_market != "domestic", "payment_rails": rails,
            "obligations": obligations, "basis": "general_guidance_not_tax_advice",
            "notice": "Confirm registrations with a qualified chartered accountant before trading."}


def score(profile: DiscoveryProfile, archetype: Archetype) -> dict[str, Any]:
    reasons: list[str] = []
    warnings: list[str] = []
    blocked: list[str] = []
    rerouted: list[str] = []
    breakdown = {
        "capital": _capital(profile, archetype, reasons, blocked),
        "time": _time(profile, archetype, warnings),
        "skills": _skills(profile, archetype, reasons),
        "business_model": _model(profile, archetype, reasons),
        "audience": _audience(profile, archetype, warnings),
        "operations": _operations(profile, archetype, warnings, blocked),
        "interests": _interests(profile, archetype, reasons),
    }
    facts = profile.facts()
    for rule in archetype.disqualifiers:
        if rule.when.evaluate(facts):
            (blocked if rule.effect == "block" else warnings).append(rule.message)
            rerouted.extend(p for p in rule.reroute_providers if p not in rerouted)
    total = sum(breakdown.values(), Fraction(0))
    return {
        "archetype_id": archetype.id,
        "score": 0 if blocked else _half_up(total),
        "score_breakdown": {key: float(round(value, 2)) for key, value in breakdown.items()},
        "fit_reasons": reasons, "warnings": warnings, "blocked_reasons": blocked, "reroute_providers": rerouted,
    }


ESTIMATE_NOTICE = ("Capital, time to first revenue and weekly hours are typical ranges for this kind of business, not a quote "
                   "or a forecast for yours. The capital breakdown shows how the figure is built.")


def _recommendation(rank: int, archetype: Archetype, scored: dict[str, Any]) -> dict[str, Any]:
    stack = {area: choice.primary for area, choice in archetype.recommended_providers.items()}
    for provider in scored["reroute_providers"]:
        from gluons.providers import catalog as providers

        info = providers.get(provider)
        if info is not None:
            for area in info.areas:
                if area in stack:
                    stack[area] = provider
    return {
        "rank": rank, "archetype_id": archetype.id, "display_name": archetype.display_name, "tagline": archetype.tagline,
        "score": scored["score"], "score_breakdown": scored["score_breakdown"], "fit_reasons": scored["fit_reasons"],
        "warnings": scored["warnings"], "capital_usd": {"min": archetype.capital_tier_usd.min,
                                                       "recommended": archetype.capital_tier_usd.recommended,
                                                       "breakdown": [i.model_dump() for i in archetype.capital_tier_usd.breakdown]},
        "time_to_first_revenue_days": archetype.time_to_first_revenue_days.model_dump(),
        "weekly_hours_min": archetype.weekly_hours_min, "fulfillment_mode": archetype.fulfillment_mode,
        "fulfillment_risk": archetype.fulfillment_risk, "recommended_stack": stack,
        "top_pitfalls": [{"id": w.id, "severity": w.severity, "title": w.title, "mitigation": w.mitigation}
                         for w in archetype.risk_warnings[:3]],
        "guardrails": archetype.domain_constraints.model_dump(exclude_none=True),
        "question_chain_id": archetype.question_chain_id,
        "estimates": {"kind": "estimated", "measured": False, "source": "archetype_catalog",
                      "covers": ["capital_usd", "time_to_first_revenue_days", "weekly_hours_min"],
                      "notice": ESTIMATE_NOTICE},
    }


def recommend(profile: DiscoveryProfile, catalog: ArchetypeCatalog, *, limit: int = 3) -> dict[str, Any]:
    scored = [(archetype, score(profile, archetype)) for archetype in catalog.all()]
    eligible = sorted(((a, s) for a, s in scored if not s["blocked_reasons"]), key=lambda pair: (-pair[1]["score"], pair[0].id))
    top = eligible[:limit]
    recommendations = [_recommendation(rank, archetype, result) for rank, (archetype, result) in enumerate(top, start=1)]
    return {
        "profile": profile.model_dump(),
        "recommendations": recommendations,
        "comparison": {
            "metrics": ["capital_min_usd", "capital_recommended_usd", "typical_days_to_first_revenue", "weekly_hours_min",
                        "fulfillment_risk", "recommended_stack"],
            "estimated_metrics": ["capital_min_usd", "capital_recommended_usd", "typical_days_to_first_revenue", "weekly_hours_min"],
            "rows": [{"archetype_id": r["archetype_id"], "capital_min_usd": r["capital_usd"]["min"],
                      "capital_recommended_usd": r["capital_usd"]["recommended"],
                      "typical_days_to_first_revenue": r["time_to_first_revenue_days"]["typical"],
                      "weekly_hours_min": r["weekly_hours_min"], "fulfillment_risk": r["fulfillment_risk"],
                      "recommended_stack": r["recommended_stack"]} for r in recommendations],
        },
        "excluded": [{"archetype_id": a.id, "blocked_reasons": s["blocked_reasons"]}
                     for a, s in scored if s["blocked_reasons"]],
        "india_global_advisory": advisory(profile.country, profile.target_market, profile.payment_preference, [a for a, _ in top]),
        "scoring": {"method": "deterministic_weighted", "version": SCORING_VERSION, "weights": dict(WEIGHTS), "max_score": 100},
        "evidence": {"basis": "owner_stated_preferences", "measured": False,
                     "notice": "Fit scores rank options for discussion. They are not revenue or success predictions."},
    }
