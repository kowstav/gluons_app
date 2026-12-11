"""Provider catalog, simulator connections and per-business provider webhook endpoints."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from gluons import provider_webhooks
from gluons.api.deps import PrincipalDep
from gluons.providers import accounts, catalog, webhooks
from gluons.setup_guidance import SETUP_AREAS

router = APIRouter(prefix="/v1/providers", tags=["providers"])


class CreateEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: str = Field(min_length=3, max_length=40)
    signing_secret: SecretStr | None = Field(default=None, max_length=300)


class DisableEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


class SimulateDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_type: str = Field(min_length=1, max_length=120)
    object: dict[str, Any] = Field(default_factory=dict)


@router.get("")
def list_providers(principal: PrincipalDep) -> dict[str, Any]:
    principal.require("connections:read")
    entries = []
    for info in catalog.PROVIDERS.values():
        spec = webhooks.get(info.id)
        entries.append({**info.view(), "webhook_ingress": spec is not None,
                        "webhook_secret_source": spec.secret_source if spec else None})
    areas = [{"id": area, "label": label, "description": description}
             for area, (label, description) in SETUP_AREAS.items()]
    return {"providers": entries, "areas": areas}


@router.post("/{provider}/simulator-connection", status_code=201)
def connect_simulator(provider: str, principal: PrincipalDep) -> dict[str, Any]:
    return accounts.connect_simulator(principal, provider)


@router.post("/{provider}/webhook-endpoints", status_code=201)
def create_endpoint(provider: str, body: CreateEndpoint, principal: PrincipalDep) -> dict[str, Any]:
    secret = body.signing_secret.get_secret_value() if body.signing_secret else None
    return provider_webhooks.create_endpoint(principal, provider, connection_id=body.connection_id, signing_secret=secret)


@router.get("/webhook-endpoints")
def list_endpoints(principal: PrincipalDep) -> dict[str, Any]:
    return {"endpoints": provider_webhooks.list_endpoints(principal)}


@router.post("/webhook-endpoints/{endpoint_id}/disable")
def disable_endpoint(endpoint_id: str, body: DisableEndpoint, principal: PrincipalDep) -> dict[str, Any]:
    return provider_webhooks.disable_endpoint(principal, endpoint_id, expected_version=body.expected_version)


@router.post("/webhook-endpoints/{endpoint_id}/simulate")
def simulate(endpoint_id: str, body: SimulateDelivery, principal: PrincipalDep) -> dict[str, Any]:
    return provider_webhooks.simulate(principal, endpoint_id, event_type=body.event_type, obj=body.object)


@router.get("/webhook-events")
def list_events(principal: PrincipalDep,
                status: Literal["received", "processed", "no_matching_automation", "dead_letter"] | None = None,
                provider: str | None = Query(default=None, max_length=40), limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    return {"events": provider_webhooks.list_events(principal, status=status, provider=provider, limit=limit)}


@router.post("/webhook-events/{event_id}/retry")
def retry_event(event_id: str, principal: PrincipalDep) -> dict[str, Any]:
    return provider_webhooks.retry_event(principal, event_id)
