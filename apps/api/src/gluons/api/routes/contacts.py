"""People who asked not to be contacted."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from gluons import contact_rules
from gluons.api.deps import PrincipalDep

router = APIRouter(prefix="/v1/contacts", tags=["contacts"])


class OptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(min_length=5, max_length=254, description="An email address or a phone number with its country code")
    reason: str = Field(min_length=3, max_length=300)


class LiftOptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(min_length=5, max_length=254)
    permission_note: str = Field(min_length=10, max_length=300, description="How and when the person gave permission again")


@router.post("/opt-outs")
def opt_out(body: OptOut, principal: PrincipalDep) -> dict[str, Any]:
    return contact_rules.opt_out(principal, body.address, reason=body.reason)


@router.post("/opt-outs/lift")
def lift(body: LiftOptOut, principal: PrincipalDep) -> dict[str, Any]:
    return contact_rules.lift_opt_out(principal, body.address, permission_note=body.permission_note)
