"""Business archetype catalog, deterministic recommendations and server-controlled discovery."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from gluons import discovery_sessions
from gluons.api.deps import IdempotencyKey, PrincipalDep, idempotent
from gluons.archetypes import materializer, owner_fit, service
from gluons.archetypes.recommender import DiscoveryProfile

router = APIRouter(prefix="/v1", tags=["discovery"])
AnswerValue = str | int | float | bool | list[str]


class StartDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archetype_id: str | None = Field(default=None, min_length=3, max_length=64)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(min_length=3, max_length=64)
    value: AnswerValue
    expected_version: int = Field(ge=1)
    acknowledge: list[str] = Field(default_factory=list, max_length=6)


class Revise(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(min_length=3, max_length=64)
    expected_version: int = Field(ge=1)


@router.get("/archetypes")
def list_archetypes(principal: PrincipalDep) -> dict:
    return service.list_archetypes(principal)


@router.get("/archetypes/{archetype_id}")
def get_archetype(archetype_id: str, principal: PrincipalDep) -> dict:
    return service.get_archetype(principal, archetype_id)


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=3, max_length=300)


@router.post("/discovery/match")
def match_goal(body: Goal, principal: PrincipalDep) -> dict:
    return service.match_goal(principal, body.goal)


class OwnerFitAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: dict[str, str] = Field(max_length=8)


@router.get("/archetypes/{archetype_id}/owner-fit")
def owner_fit_questions(archetype_id: str, principal: PrincipalDep) -> dict:
    return owner_fit.questions(principal, archetype_id)


@router.post("/archetypes/{archetype_id}/owner-fit")
def assess_owner_fit(archetype_id: str, body: OwnerFitAnswers, principal: PrincipalDep) -> dict:
    return owner_fit.assess(principal, archetype_id, body.answers)


@router.post("/discovery/recommend")
def recommend(body: DiscoveryProfile, principal: PrincipalDep) -> dict:
    return service.recommend_for(principal, body)


@router.post("/discovery/sessions", status_code=201)
def start(body: StartDiscovery, principal: PrincipalDep, key: IdempotencyKey) -> dict:
    return idempotent(principal, key, {"operation": "discovery.start", **body.model_dump()},
                      lambda: discovery_sessions.start(principal, archetype_id=body.archetype_id))


@router.get("/discovery/sessions")
def list_sessions(principal: PrincipalDep, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"sessions": discovery_sessions.list_sessions(principal)}


@router.get("/discovery/sessions/{discovery_id}")
def get_session(discovery_id: str, principal: PrincipalDep, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return discovery_sessions.get_state(principal, discovery_id)


@router.post("/discovery/sessions/{discovery_id}/answers")
def answer(discovery_id: str, body: Answer, principal: PrincipalDep) -> dict[str, Any]:
    return discovery_sessions.answer(principal, discovery_id, question_id=body.question_id, value=body.value,
                                     expected_version=body.expected_version, acknowledge=body.acknowledge)


@router.post("/discovery/sessions/{discovery_id}/revise")
def revise(discovery_id: str, body: Revise, principal: PrincipalDep) -> dict[str, Any]:
    return discovery_sessions.revise(principal, discovery_id, question_id=body.question_id,
                                     expected_version=body.expected_version)


@router.post("/discovery/sessions/{discovery_id}/materialize")
def materialize(discovery_id: str, principal: PrincipalDep, key: IdempotencyKey) -> dict:
    return idempotent(principal, key, {"operation": "discovery.materialize", "id": discovery_id},
                      lambda: materializer.materialize(principal, discovery_id))
