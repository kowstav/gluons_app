"""Principal-checked reads over the archetype catalog. REST and MCP call these same functions."""
from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from gluons.archetypes.catalog import get_catalog
from gluons.archetypes.recommender import DiscoveryProfile, recommend
from gluons.authz import Principal
from gluons.core import validation_failed


def list_archetypes(principal: Principal) -> dict[str, Any]:
    principal.require("skills:read")
    catalog = get_catalog()
    return {"archetypes": [item.summary() for item in catalog.all()], "count": len(catalog),
            "evidence": {"basis": "operator_research_reference_data", "measured": False}}


def get_archetype(principal: Principal, archetype_id: str) -> dict[str, Any]:
    principal.require("skills:read")
    return get_catalog().get(archetype_id).detail()


def parse_profile(data: dict[str, Any]) -> DiscoveryProfile:
    try:
        return DiscoveryProfile.model_validate(data)
    except ValidationError as exc:
        raise validation_failed("Check the discovery profile: " + "; ".join(
            f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}" for error in exc.errors()[:5])) from exc


def recommend_for(principal: Principal, profile: dict[str, Any] | DiscoveryProfile) -> dict[str, Any]:
    principal.require("skills:read")
    parsed = profile if isinstance(profile, DiscoveryProfile) else parse_profile(profile)
    return recommend(parsed, get_catalog())


_SYNONYMS = (
    (r"\bt[\s-]?shirts?\b|\btshirts?\b|\btees?\b", "t-shirts"),
    (r"\be-?com\b|\becomm?\b|\bonline store\b|\bonline shop\b", "ecommerce"),
    (r"\bprint[\s-]on[\s-]demand\b|\bpod\b", "print on demand"),
    (r"\bnewsletters?\b", "newsletter"),
    (r"\bcourses?\b", "courses"),
)


def match_goal(principal: Principal, goal: str) -> dict[str, Any]:
    """Pick the business type a plain-language goal most likely means, such as "build me an online tshirt store".

    Matching uses each archetype's published interest tags. Ties go to the cheaper start. The owner
    can always choose another type; this only decides which questions to ask first.
    """
    principal.require("skills:read")
    text = " " + " ".join(goal.casefold().split()) + " "
    if not 3 <= len(text.strip()) <= 300:
        raise validation_failed("Describe the business in a few words.")
    for pattern, replacement in _SYNONYMS:
        text = re.sub(pattern, f" {replacement} ", text)
    scored = []
    for archetype in get_catalog().all():
        hits = [tag for tag in archetype.interest_tags if re.search(rf"(?<![a-z]){re.escape(tag)}(?![a-z])", text)]
        if hits:
            scored.append((len(hits), -archetype.capital_tier_usd.min, archetype, hits))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    matches = [{"archetype_id": a.id, "display_name": a.display_name, "tagline": a.tagline, "matched": hits}
               for _, _, a, hits in scored[:3]]
    return {"goal": goal, "match": matches[0] if matches else None, "alternatives": matches[1:],
            "next_step": {"tool": "start_business_discovery" if matches else "list_business_archetypes",
                          "instruction": ("Start discovery with the matched archetype_id, or offer the alternatives if the owner meant another."
                                          if matches else "No type matched. Offer list_business_archetypes or open discovery without one.")}}
