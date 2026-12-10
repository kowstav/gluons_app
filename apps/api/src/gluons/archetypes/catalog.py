"""Typed business archetypes loaded from `packages/business_archetypes/`.

An archetype is reference data written by people: a starting plan, ranked pitfalls and the
guardrails a business of that shape needs. Loading validates every file strictly and checks that
each setup area, provider, skill and trigger it names actually exists, so a catalog edit cannot
quietly point an owner at something Gluons does not have.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from gluons.conditions import Condition
from gluons.config import REPO_ROOT
from gluons.core import not_found
from gluons.setup_guidance import SETUP_AREAS

CATALOG_DIR = REPO_ROOT / "packages" / "business_archetypes"
Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")]
Text = Annotated[str, Field(min_length=1, max_length=600)]
Category = Literal["commerce", "creator", "service", "software", "local", "marketplace"]
FulfillmentMode = Literal["digital", "dropship", "pod", "batch_manufacturing", "on_demand_service", "retainer_service",
                          "local_dispatch", "multi_channel"]
Strength = Literal["design", "writing", "coding", "sales_outreach", "operations", "community", "visual_craft", "cooking_food"]
InventoryProfile = Literal["none", "pod_or_dropship", "bulk_inventory", "local_service"]
BusinessModel = Literal["physical_goods", "digital_knowledge", "services_agency", "software_tools"]
Audience = Literal["b2b", "b2c"]
Severity = Literal["high", "medium", "low"]
TriggerKind = Literal["schedule", "provider_webhook", "manual"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CostItem(Strict):
    item: Text
    cost_usd: int = Field(ge=0, le=1_000_000)


class CapitalTier(Strict):
    min: int = Field(ge=0, le=1_000_000)
    recommended: int = Field(ge=0, le=1_000_000)
    breakdown: list[CostItem] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _consistent(self) -> CapitalTier:
        if self.min > self.recommended:
            raise ValueError("capital min cannot exceed the recommended amount")
        if sum(item.cost_usd for item in self.breakdown) != self.recommended:
            raise ValueError("the cost breakdown must add up to the recommended capital")
        return self


class TimeToRevenue(Strict):
    min: int = Field(ge=1, le=365)
    typical: int = Field(ge=1, le=365)

    @model_validator(mode="after")
    def _ordered(self) -> TimeToRevenue:
        if self.min > self.typical:
            raise ValueError("minimum days to first revenue cannot exceed the typical value")
        return self


class SkillAffinity(Strict):
    skill: Strength
    weight: int = Field(ge=1, le=3)


class Disqualifier(Strict):
    id: Slug
    when: Condition
    effect: Literal["block", "warn"]
    message: Text
    # A provider route to suggest instead, such as a merchant of record for India.
    reroute_providers: list[Slug] = Field(default_factory=list, max_length=5)


class ProviderChoice(Strict):
    primary: Slug
    alternatives: list[Slug] = Field(default_factory=list, max_length=6)
    # Tools used together with the primary in the same area, such as returns beside shipping labels.
    also_uses: list[Slug] = Field(default_factory=list, max_length=4)
    why: Text

    def slugs(self) -> list[str]:
        return [self.primary, *self.alternatives, *self.also_uses]


class AutomationTrigger(Strict):
    id: Slug
    skill: Slug
    kind: TriggerKind
    description: Text
    interval_seconds: int | None = Field(default=None, ge=900, le=31 * 24 * 3600)
    provider: Slug | None = None
    event_types: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=10)
    # Every pre-wired automation starts paused. The owner turns each one on separately.
    initial_state: Literal["paused_pending_owner_approval"]

    @model_validator(mode="after")
    def _shape(self) -> AutomationTrigger:
        if (self.kind == "schedule") != (self.interval_seconds is not None):
            raise ValueError(f"trigger {self.id}: only schedule triggers carry interval_seconds")
        if (self.kind == "provider_webhook") != (self.provider is not None and bool(self.event_types)):
            raise ValueError(f"trigger {self.id}: provider_webhook triggers need a provider and event types")
        return self


class DomainConstraints(Strict):
    min_gross_margin_pct: float | None = Field(default=None, ge=0, le=95)
    min_net_margin_pct: float | None = Field(default=None, ge=0, le=95)
    inventory_safety_buffer: int | None = Field(default=None, ge=0, le=1000)
    moq_sample_required: bool | None = None
    reserve_buffer_pct: float | None = Field(default=None, ge=0, le=100)
    max_supplier_cost_drift_pct: float | None = Field(default=None, ge=0, le=100)
    max_inventory_sync_lag_minutes: int | None = Field(default=None, ge=1, le=1440)
    refund_approval_threshold_usd: int | None = Field(default=None, ge=0, le=100_000)
    deposit_pct_min: int | None = Field(default=None, ge=0, le=100)
    deposit_pct_max: int | None = Field(default=None, ge=0, le=100)
    advance_cutoff_hours: int | None = Field(default=None, ge=0, le=720)
    daily_capacity_required: bool | None = None
    ttv_target_minutes: int | None = Field(default=None, ge=1, le=1440)
    dunning_grace_days: int | None = Field(default=None, ge=0, le=60)
    seasonal_cutoff_month_day: str | None = Field(default=None, pattern=r"^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
    max_launch_skus: int | None = Field(default=None, ge=1, le=500)
    speed_to_lead_minutes: int | None = Field(default=None, ge=1, le=1440)
    access_revocation_readback_required: bool | None = None
    separate_bom_required: bool | None = None

    @model_validator(mode="after")
    def _deposit_range(self) -> DomainConstraints:
        if self.deposit_pct_min is not None and self.deposit_pct_max is not None and self.deposit_pct_min > self.deposit_pct_max:
            raise ValueError("deposit_pct_min cannot exceed deposit_pct_max")
        return self


class RiskWarning(Strict):
    id: Slug
    severity: Severity
    title: Annotated[str, Field(min_length=1, max_length=160)]
    detail: Text
    mitigation: Text


class ComplianceNotes(Strict):
    global_: list[Text] = Field(alias="global", min_length=1, max_length=12)
    us_eu_uk: list[Text] = Field(min_length=1, max_length=12)
    india_export: list[Text] = Field(min_length=1, max_length=12)


class Milestone(Strict):
    id: Slug
    title: Annotated[str, Field(min_length=1, max_length=200)]
    setup_area: str | None = None
    skill: Slug | None = None


class Roadmap(Strict):
    day_1_3: list[Milestone] = Field(min_length=1, max_length=8)
    day_4_10: list[Milestone] = Field(min_length=1, max_length=8)
    day_11_20: list[Milestone] = Field(min_length=1, max_length=8)
    day_21_30: list[Milestone] = Field(min_length=1, max_length=8)

    def phases(self) -> list[tuple[str, str, list[Milestone]]]:
        return [("day_1_3", "Day 1–3", self.day_1_3), ("day_4_10", "Day 4–10", self.day_4_10),
                ("day_11_20", "Day 11–20", self.day_11_20), ("day_21_30", "Day 21–30", self.day_21_30)]


class Archetype(Strict):
    id: Slug
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    display_name: Annotated[str, Field(min_length=3, max_length=120)]
    tagline: Annotated[str, Field(min_length=10, max_length=240)]
    category: Category
    business_model: BusinessModel
    audience: list[Audience] = Field(min_length=1, max_length=2)
    inventory_profile: InventoryProfile
    fulfillment_risk: Severity
    capital_tier_usd: CapitalTier
    time_to_first_revenue_days: TimeToRevenue
    weekly_hours_min: int = Field(ge=1, le=80)
    fulfillment_mode: FulfillmentMode
    skill_affinities: list[SkillAffinity] = Field(min_length=1, max_length=8)
    interest_tags: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9 -]{1,39}$")]] = Field(min_length=1, max_length=20)
    disqualifiers: list[Disqualifier] = Field(default_factory=list, max_length=10)
    recommended_providers: dict[str, ProviderChoice] = Field(min_length=1)
    required_setup_areas: list[str] = Field(min_length=1, max_length=len(SETUP_AREAS))
    question_chain_id: Slug
    skill_bundle: list[Slug] = Field(min_length=1, max_length=12)
    automation_triggers: list[AutomationTrigger] = Field(default_factory=list, max_length=10)
    domain_constraints: DomainConstraints
    risk_warnings: list[RiskWarning] = Field(min_length=2, max_length=10)
    compliance_and_tax_notes: ComplianceNotes
    thirty_day_roadmap: Roadmap

    @model_validator(mode="after")
    def _internal(self) -> Archetype:
        problems = []
        if self.question_chain_id != self.id:
            problems.append("question_chain_id must equal the archetype id")
        for area in [*self.required_setup_areas, *self.recommended_providers]:
            if area not in SETUP_AREAS:
                problems.append(f"unknown setup area {area}")
        if len(set(self.required_setup_areas)) != len(self.required_setup_areas):
            problems.append("required_setup_areas repeats an area")
        if len(set(self.skill_bundle)) != len(self.skill_bundle):
            problems.append("skill_bundle repeats a skill")
        if len({a.skill for a in self.skill_affinities}) != len(self.skill_affinities):
            problems.append("skill_affinities repeats a strength")
        for trigger in self.automation_triggers:
            if trigger.skill not in self.skill_bundle:
                problems.append(f"trigger {trigger.id} uses {trigger.skill}, which is not in the skill bundle")
        ids = [t.id for t in self.automation_triggers] + [w.id for w in self.risk_warnings] + [d.id for d in self.disqualifiers]
        if len(set(ids)) != len(ids):
            problems.append("trigger, warning and disqualifier ids must be unique")
        milestones = [m for _, _, phase in self.thirty_day_roadmap.phases() for m in phase]
        if len({m.id for m in milestones}) != len(milestones):
            problems.append("roadmap milestone ids must be unique")
        for milestone in milestones:
            if milestone.setup_area is not None and milestone.setup_area not in SETUP_AREAS:
                problems.append(f"milestone {milestone.id} names unknown setup area {milestone.setup_area}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id, "version": self.version, "display_name": self.display_name, "tagline": self.tagline,
            "category": self.category, "business_model": self.business_model, "audience": list(self.audience),
            "fulfillment_mode": self.fulfillment_mode, "fulfillment_risk": self.fulfillment_risk,
            "capital_usd": {"min": self.capital_tier_usd.min, "recommended": self.capital_tier_usd.recommended},
            "time_to_first_revenue_days": self.time_to_first_revenue_days.model_dump(),
            "weekly_hours_min": self.weekly_hours_min,
            "primary_stack": {area: choice.primary for area, choice in self.recommended_providers.items()},
            "supporting_tools": sorted({slug for choice in self.recommended_providers.values() for slug in choice.also_uses}),
        }

    def detail(self) -> dict[str, Any]:
        from gluons.providers import catalog as providers

        data = self.model_dump(mode="json", by_alias=True)
        data["provider_details"] = {
            slug: providers.PROVIDERS[slug].view()
            for slug in sorted({slug for c in self.recommended_providers.values() for slug in c.slugs()})
        }
        data["evidence"] = {"basis": "operator_research_reference_data", "measured": False,
                            "notice": "Costs, timelines and pitfalls are planning estimates, not measured results for this business."}
        return data


class CatalogError(ValueError):
    pass


class ArchetypeCatalog:
    def __init__(self, archetypes: dict[str, Archetype]) -> None:
        self._items = archetypes

    def __len__(self) -> int:
        return len(self._items)

    def ids(self) -> list[str]:
        return sorted(self._items)

    def all(self) -> list[Archetype]:
        return [self._items[key] for key in sorted(self._items)]

    def get(self, archetype_id: str) -> Archetype:
        item = self._items.get(archetype_id)
        if item is None:
            raise not_found("Business archetype")
        return item

    def find(self, archetype_id: str) -> Archetype | None:
        return self._items.get(archetype_id)


def check_references(archetype: Archetype, *, skill_ids: set[str]) -> list[str]:
    """Cross-checks that need the rest of Gluons: providers and skills must really exist."""
    from gluons.providers import catalog as providers

    problems = []
    for area, choice in archetype.recommended_providers.items():
        if len(set(choice.slugs())) != len(choice.slugs()):
            problems.append(f"{area} names a provider twice")
        for slug in choice.slugs():
            info = providers.get(slug)
            if info is None:
                problems.append(f"{area} names unknown provider {slug}")
            elif area not in info.areas:
                problems.append(f"provider {slug} does not serve setup area {area}")
    for disqualifier in archetype.disqualifiers:
        problems.extend(f"disqualifier {disqualifier.id} reroutes to unknown provider {slug}"
                        for slug in disqualifier.reroute_providers if providers.get(slug) is None)
    for slug in archetype.skill_bundle:
        if slug not in skill_ids:
            problems.append(f"skill_bundle names unregistered skill {slug}")
    for trigger in archetype.automation_triggers:
        if trigger.provider is not None and providers.get(trigger.provider) is None:
            problems.append(f"trigger {trigger.id} names unknown provider {trigger.provider}")
        elif trigger.provider is not None and not providers.get(trigger.provider).webhooks:
            problems.append(f"trigger {trigger.id} needs webhooks that {trigger.provider} does not send")
    for _, _, phase in archetype.thirty_day_roadmap.phases():
        problems.extend(f"milestone {m.id} names skill {m.skill} outside the bundle"
                        for m in phase if m.skill is not None and m.skill not in archetype.skill_bundle)
    return problems


def load(directory: Path = CATALOG_DIR, *, skill_ids: set[str] | None = None) -> ArchetypeCatalog:
    items: dict[str, Archetype] = {}
    problems: list[str] = []
    for path in sorted(directory.glob("*.yaml")):
        if path.name == "schema.yaml":
            continue
        try:
            archetype = Archetype.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (ValidationError, yaml.YAMLError) as exc:
            problems.append(f"{path.name}: {exc}")
            continue
        if path.stem != archetype.id:
            problems.append(f"{path.name}: file name must match id {archetype.id}")
        if skill_ids is not None:
            problems.extend(f"{path.name}: {p}" for p in check_references(archetype, skill_ids=skill_ids))
        items[archetype.id] = archetype
    if problems:
        raise CatalogError("Business archetype catalog is invalid:\n" + "\n".join(problems))
    return ArchetypeCatalog(items)


def json_schema() -> dict[str, Any]:
    """The schema committed as `schema.yaml`. A test keeps the file in step with the models."""
    schema = Archetype.model_json_schema(by_alias=True)
    schema["$id"] = "https://gluons.app/schemas/business_archetype.json"
    schema["title"] = "Gluons business archetype"
    return schema


@lru_cache
def get_catalog() -> ArchetypeCatalog:
    from gluons.skills.registry import get_registry

    return load(skill_ids=set(get_registry().ids()))
