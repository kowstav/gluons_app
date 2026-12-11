"""Circle community access: add one member to a space, or remove them from it.

Circle's Admin API v2 lives at `https://app.circle.so/api/admin/v2` and is available on every Circle
plan. It authenticates with an Admin API token as a Bearer token (Circle's quick start; its OpenAPI
document shows a `Token` scheme instead, which is not confirmed against a live community). Each
request counts toward the plan's monthly Admin API allowance, beyond which Circle charges per
request, so the connector makes only the reads it needs. Circle has no sandbox, so a connection is
either production or the offline simulator, and a simulator token is refused anywhere else.

Circle addresses space members by email in the query string. Gluons keeps HTTP client request
logging off (see `observability`), and receipts and readback records hold Circle's ids and a hash of
the address, so the address does not reach logs.

Adding (R2) refuses someone who is already an active member, so a success always means Gluons gave
the access. If the person is not yet in the community, Circle adds them and emails them. Removing
(R2) takes them out of the space only; they stay in the community. Circle answers a repeated add with
success and neither call carries a reference, so a lookup after a lost response reads the membership
instead of sending again. Readback checks Circle's own membership record; it does not prove the
person signed in or paid.

Real Circle communities cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against api.circle.so (Admin API quick start, usage and
limits, community members, space members).
"""
from __future__ import annotations

import re
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.core import sha256_hex
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "circle"
ADD = "circle.space_member.add"
REMOVE = "circle.space_member.remove"
API = "/api/admin/v2"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

CIRCLE = ProviderAPI(PROVIDER, production="https://app.circle.so")


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("access_token") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Circle token does not match this connection. Reconnect the community.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return CIRCLE.call(ctx, method, API + path, **kwargs)


def _member(ctx: ConnectorContext, email: str, space_id: int) -> dict[str, Any] | None:
    found = _call(ctx, "GET", "/space_member", params={"email": email, "space_id": space_id}, allow_404=True)
    if not isinstance(found, dict) or found.get("space_id") != space_id:
        return None
    person = found.get("community_member") or {}
    return found if str(person.get("email", "")).lower() == email else None


def _active(member: dict[str, Any] | None) -> bool:
    return bool(member) and member.get("status") == "active"


def _ref(email: str, space_id: int) -> str:
    return f"space:{space_id}:member:{sha256_hex(email)[:16]}"


class _CircleConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return CIRCLE.client(ctx)


class SpaceMember(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    space_id: int = Field(ge=1)
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    @field_validator("email")
    @classmethod
    def plain_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not _EMAIL.fullmatch(value):
            raise ValueError("Use a single email address.")
        return value


def _record(member: dict[str, Any] | None, payload: SpaceMember) -> dict[str, Any]:
    member = member or {}
    return {"space_id": payload.space_id, "member_id": member.get("id"), "community_member_id": member.get("community_member_id"),
            "status": member.get("status"), "access_type": member.get("access_type"), "email_hash": sha256_hex(payload.email)[:16]}


class AddConnector(_CircleConnector):
    def prepare(self, ctx: ConnectorContext, payload: SpaceMember) -> dict:
        member = _member(ctx, payload.email, payload.space_id)
        return {"would_add_to_space": payload.space_id, "already_a_member": _active(member),
                "notice": "If this person is not in your community yet, Circle adds them and emails them an invitation. "
                          "Each Admin API request counts toward your Circle plan's monthly allowance."}

    def execute(self, ctx: ConnectorContext, payload: SpaceMember, idempotency_key: str) -> ProviderResult:
        if _active(_member(ctx, payload.email, payload.space_id)):
            raise ProviderError("permanent", "Circle add refused before sending: already_a_member.")
        answer = _call(ctx, "POST", "/space_members", json={"email": payload.email, "space_id": payload.space_id}) or {}
        if answer.get("success") is not True:
            raise ProviderError("ambiguous", "Circle did not confirm the new space member.")
        return ProviderResult(_ref(payload.email, payload.space_id), {"space_id": payload.space_id})

    def lookup(self, ctx: ConnectorContext, payload: SpaceMember, idempotency_key: str) -> ProviderResult | None:
        if not _active(_member(ctx, payload.email, payload.space_id)):
            return None
        return ProviderResult(_ref(payload.email, payload.space_id), {"space_id": payload.space_id, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: SpaceMember, result: ProviderResult) -> Readback:
        member = _member(ctx, payload.email, payload.space_id)
        if not member:
            return Readback(found=False, matches=False, mismatches=("space member not found",))
        active = _active(member)
        return Readback(found=True, matches=active, mismatches=() if active else ("status",), record=_record(member, payload))


class RemoveConnector(_CircleConnector):
    def prepare(self, ctx: ConnectorContext, payload: SpaceMember) -> dict:
        member = _member(ctx, payload.email, payload.space_id)
        return {"would_remove_from_space": payload.space_id, "currently_a_member": _active(member),
                "notice": "The person loses access to this space but stays in your community."}

    def execute(self, ctx: ConnectorContext, payload: SpaceMember, idempotency_key: str) -> ProviderResult:
        if not _active(_member(ctx, payload.email, payload.space_id)):
            raise ProviderError("permanent", "Circle removal refused before sending: not_a_member.")
        _call(ctx, "DELETE", "/space_members", params={"email": payload.email, "space_id": payload.space_id})
        return ProviderResult(_ref(payload.email, payload.space_id), {"space_id": payload.space_id})

    def lookup(self, ctx: ConnectorContext, payload: SpaceMember, idempotency_key: str) -> ProviderResult | None:
        if _active(_member(ctx, payload.email, payload.space_id)):
            return None
        return ProviderResult(_ref(payload.email, payload.space_id), {"space_id": payload.space_id, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: SpaceMember, result: ProviderResult) -> Readback:
        member = _member(ctx, payload.email, payload.space_id)
        active = _active(member)
        return Readback(found=True, matches=not active, mismatches=("status",) if active else (), record={
            **_record(member, payload), "removed": not active, "community_membership_kept": True})


register_action(ActionSpec(
    name=ADD, permission="grant_access", risk_tier="R2", capability="community", input_model=SpaceMember,
    description="Add one person to one Circle space, inviting them to the community if needed",
    irreversible=False, resources=lambda payload: {"space": payload.space_id, "reference": payload.reference}))
register_connector(PROVIDER, ADD, AddConnector())
register_action(ActionSpec(
    name=REMOVE, permission="revoke_access", risk_tier="R2", capability="community", input_model=SpaceMember,
    description="Remove one person from one Circle space; they stay in the community",
    irreversible=False, resources=lambda payload: {"space": payload.space_id, "reference": payload.reference}))
register_connector(PROVIDER, REMOVE, RemoveConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Circle's shapes: the space member record with
# its nested `community_member`, `{success, message}` replies, and the `{success, message,
# error_details}` error body. Spaces and Circle users must be seeded first; adding someone who is not
# in the community yet adds them and records the invitation email Circle would send. Messages Circle
# does not document start with `simulator_`. Ids start at 930000001 and records carry `simulator`.
# ---------------------------------------------------------------------------------------------


def _error(status: int, message: str) -> httpx.Response:
    return simulator.json_response(status, {"success": False, "message": message, "error_details": None})


class CircleSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return _error(401, "simulator_bearer_token_required")
        path, method, params = request.url.path.rstrip("/"), request.method, request.url.params
        if path == f"{API}/space_member" and method == "GET":
            row = self._find(state, str(params.get("email", "")).lower(), params.get("space_id"))
            return simulator.json_response(200, row) if row else _error(404, "simulator_space_member_not_found")
        if path == f"{API}/space_members" and method == "POST":
            body = simulator.body(request)
            return self._add(state, str(body.get("email", "")).lower(), body.get("space_id"))
        if path == f"{API}/space_members" and method == "DELETE":
            row = self._find(state, str(params.get("email", "")).lower(), params.get("space_id"))
            if row is None or row["status"] != "active":
                return _error(404, "simulator_space_member_not_found")
            row["status"] = "inactive"
            return simulator.json_response(200, {"message": "This member has been removed from the space."})
        return _error(404, "simulator_not_found")

    @staticmethod
    def _find(state: simulator.SimState, email: str, space_id: Any) -> dict[str, Any] | None:
        return next((row for key, row in state.objects.items() if key.startswith("space_member:")
                     and row["community_member"]["email"] == email and str(row["space_id"]) == str(space_id)), None)

    def _add(self, state: simulator.SimState, email: str, space_id: Any) -> httpx.Response:
        if not isinstance(space_id, int) or f"space:{space_id}" not in state.objects:
            return _error(404, "simulator_space_not_found")
        person = state.objects.get(f"person:{email}")
        if person is None:
            return _error(422, "Email must belong to an existing Circle user.")
        if not person["community_member"]:
            person.update(community_member=True, invitation_emails=person.get("invitation_emails", 0) + 1)
        row = self._find(state, email, space_id)
        if row is None:
            state.counters["space_member"] = state.counters.get("space_member", 0) + 1
            row = {"id": 930_000_000 + state.counters["space_member"], "space_id": space_id,
                   "community_member_id": person["community_member_id"], "moderator": False, "access_type": "member",
                   "status": "active", "community_member": {"name": person["name"], "email": email}, "simulator": True}
            state.objects[f"space_member:{row['id']}"] = row
        row["status"] = "active"
        return simulator.json_response(200, {"success": True, "message": "This user has been added to the space."})


def seed_space(tenant_id: str, space_id: int) -> None:
    """Add a space to a simulated Circle community. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"space:{space_id}"] = {"id": space_id}


def seed_person(tenant_id: str, email: str, name: str = "Simulated member", *, in_community: bool = True) -> None:
    """Add a Circle user, optionally already in the community. Tests and demos only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        state.counters["person"] = state.counters.get("person", 0) + 1
        state.objects[f"person:{email.lower()}"] = {"name": name, "community_member": in_community,
                                                    "community_member_id": 935_000_000 + state.counters["person"]}


simulator.register(PROVIDER, CircleSimulator)
