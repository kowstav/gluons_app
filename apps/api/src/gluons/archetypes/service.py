"""Principal-checked reads over the archetype catalog. REST and MCP call these same functions."""
from __future__ import annotations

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
