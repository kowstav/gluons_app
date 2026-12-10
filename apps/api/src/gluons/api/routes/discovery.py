"""Business archetype catalog and deterministic discovery recommendations."""
from __future__ import annotations

from fastapi import APIRouter

from gluons.api.deps import PrincipalDep
from gluons.archetypes import service
from gluons.archetypes.recommender import DiscoveryProfile

router = APIRouter(prefix="/v1", tags=["discovery"])


@router.get("/archetypes")
def list_archetypes(principal: PrincipalDep) -> dict:
    return service.list_archetypes(principal)


@router.get("/archetypes/{archetype_id}")
def get_archetype(archetype_id: str, principal: PrincipalDep) -> dict:
    return service.get_archetype(principal, archetype_id)


@router.post("/discovery/recommend")
def recommend(body: DiscoveryProfile, principal: PrincipalDep) -> dict:
    return service.recommend_for(principal, body)
