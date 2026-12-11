"""Klaviyo draft campaigns: set up a campaign and its audience, never send it.

The campaign is created without any message, so it has nothing to send. Writing the email, then
scheduling or sending it, stays with the owner in Klaviyo, under a separate approval if Gluons ever
gains a send action. Readback fails if any message on the campaign is scheduled, sending or sent.

Klaviyo needs a `revision` header; the shapes here follow revision 2026-10-15, where a campaign is a
`definition` plus up to ten audiences of list or segment ids. Private keys authenticate as
`Klaviyo-API-Key`, OAuth tokens as `Bearer`. Klaviyo has no idempotency key and no metadata on a
campaign, so the campaign name ends with a short hash of the gateway key, and a lookup after a lost
response finds the earlier campaign with Klaviyo's `contains(name, …)` filter.

Real Klaviyo accounts cannot be connected yet, so this action runs only against the offline
simulator below. Facts checked 2026-12-11 against developers.klaviyo.com (create, get and list
campaigns, API overview, OAuth set-up) and the 2026-10-15 OpenAPI documents.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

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

PROVIDER = "klaviyo"
DRAFT = "klaviyo.campaign.create_draft"
REVISION = "2026-10-15"
JSON_API = "application/vnd.api+json"
_ID = re.compile(r"^[A-Za-z0-9_]{6,64}$")
_GROUP = r"^[A-Za-z0-9_]{6,64}$"


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    token, key = credentials.get("access_token"), credentials.get("api_key")
    if isinstance(token, str) and token:
        return {"Authorization": f"Bearer {token}"}
    if isinstance(key, str) and key:
        return {"Authorization": f"Klaviyo-API-Key {key}"}
    raise ProviderError("auth", "The stored Klaviyo credential is incomplete. Reconnect the account.")


KLAVIYO = ProviderAPI(PROVIDER, production="https://a.klaviyo.com", sandbox="https://a.klaviyo.com", headers=_auth,
                      static_headers=(("revision", REVISION), ("Accept", JSON_API)))


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:16]


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("access_token") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Klaviyo credential does not match this connection. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return KLAVIYO.call(ctx, method, path, **kwargs)


class DraftCampaign(BaseModel):
    """A campaign shell aimed at owner-chosen lists or segments. It holds no message."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\r\n()']+$")
    included: list[str] = Field(min_length=1, max_length=10, description="List or segment ids to send to")
    excluded: list[str] = Field(default_factory=list, max_length=10, description="List or segment ids to leave out")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    @field_validator("included", "excluded")
    @classmethod
    def group_ids(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value) or any(not re.fullmatch(_GROUP, item) for item in value):
            raise ValueError("Use distinct Klaviyo list or segment ids.")
        return sorted(value)

    def campaign_name(self, marker: str) -> str:
        return f"{self.name} ({marker})"


def _audiences(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in body.get("included") or [] if isinstance(row, dict) and row.get("type") == "campaign-audience"]


def _message_statuses(body: dict[str, Any]) -> list[Any]:
    return [((row.get("attributes") or {}).get("definition") or {}).get("status")
            for row in body.get("included") or [] if isinstance(row, dict) and row.get("type") == "campaign-message"]


class DraftCampaignConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return KLAVIYO.client(ctx)

    def prepare(self, ctx: ConnectorContext, payload: DraftCampaign) -> dict:
        _check_key(ctx)
        return {"would_create": "Klaviyo draft campaign with no message", "name": payload.name,
                "included": payload.included, "excluded": payload.excluded, "sends": False,
                "notice": "Gluons creates the campaign shell only. Writing, scheduling and sending stay with you in Klaviyo."}

    def execute(self, ctx: ConnectorContext, payload: DraftCampaign, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        body = {"data": {"type": "campaign", "attributes": {
            "definition": {"name": payload.campaign_name(marker)},
            "audiences": [{"temporary_id": "gluons-audience", "name": "Gluons audience", "included": payload.included,
                           "excluded": payload.excluded}],
        }}}
        created = _call(ctx, "POST", "/api/campaigns", json=body, headers={"Content-Type": JSON_API}) or {}
        return self._result(created.get("data") or {}, marker)

    def _result(self, campaign: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _ID.fullmatch(str(campaign.get("id", ""))) or campaign.get("type") != "campaign":
            raise ProviderError("ambiguous", "Klaviyo did not confirm a campaign id.")
        definition = (campaign.get("attributes") or {}).get("definition") or {}
        receipt = {"gluons_key": marker, "name": definition.get("name"), "sends": False}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(campaign["id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: DraftCampaign, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        page = _call(ctx, "GET", "/api/campaigns", params={"filter": f"contains(name,'{marker}')"}) or {}
        rows = [row for row in page.get("data") or [] if isinstance(row, dict)
                and str(((row.get("attributes") or {}).get("definition") or {}).get("name", "")).endswith(f"({marker})")]
        if len(rows) > 1:
            raise ProviderError("ambiguous", "Klaviyo holds more than one campaign for this attempt. Reconcile it by hand.")
        if rows:
            return self._result(rows[0], marker, recovered=True)
        if (page.get("links") or {}).get("next"):
            raise ProviderError("ambiguous", "Klaviyo lookup is inconclusive. Reconcile the earlier attempt before retrying.")
        return None

    def verify(self, ctx: ConnectorContext, payload: DraftCampaign, result: ProviderResult) -> Readback:
        if not _ID.fullmatch(result.provider_object_id or ""):
            raise ProviderError("permanent", "Klaviyo campaign identity is invalid.")
        body = _call(ctx, "GET", f"/api/campaigns/{result.provider_object_id}",
                     params={"include": "campaign-audiences,campaign-messages"}, allow_404=True)
        campaign = (body or {}).get("data")
        if not isinstance(campaign, dict):
            return Readback(found=False, matches=False, mismatches=("campaign not found",))
        definition = (campaign.get("attributes") or {}).get("definition") or {}
        mismatches = []
        if definition.get("name") != payload.campaign_name(str(result.receipt.get("gluons_key"))):
            mismatches.append("name")
        if definition.get("archived") is True:
            mismatches.append("archived")
        audiences = _audiences(body)
        targets = [((row.get("attributes") or {}).get("definition") or {}) for row in audiences]
        if len(targets) != 1 or sorted(targets[0].get("included") or []) != payload.included or sorted(
                targets[0].get("excluded") or []) != payload.excluded:
            mismatches.append("audience")
        statuses = _message_statuses(body)
        if any(status != "draft" for status in statuses):
            mismatches.append("message_status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": campaign.get("id"), "name": definition.get("name"), "audiences": len(audiences),
            "message_statuses": statuses, "sends_scheduled": any(status in ("scheduled", "sending", "sent") for status in statuses)})


register_action(ActionSpec(
    name=DRAFT, permission="draft", risk_tier="R1", capability="email_marketing", input_model=DraftCampaign,
    description="Create a Klaviyo campaign shell for chosen lists or segments, with no message and no send",
    required_scopes={PROVIDER: ("campaigns:read", "campaigns:write")}, irreversible=False,
    resources=lambda payload: {"reference": payload.reference, "audiences": payload.included}))
register_connector(PROVIDER, DRAFT, DraftCampaignConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Klaviyo's JSON:API envelopes and `errors[]`
# shape, requires the revision header, checks audience group ids against seeded lists, and only
# understands the `contains(name, …)` filter the connector uses. Error codes it invents where
# Klaviyo documents none start with `simulator_`. Every id carries `sim`.
# ---------------------------------------------------------------------------------------------


def _error(status: int, code: str) -> httpx.Response:
    return simulator.json_response(status, {"errors": [{"id": "sim", "code": code, "title": code, "detail": code}]})


class KlaviyoSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        path, method = request.url.path, request.method
        if request.headers.get("revision") != REVISION:
            return _error(400, "simulator_revision_required")
        if path == "/api/campaigns" and method == "POST":
            return self._create(simulator.body(request), state)
        if path == "/api/campaigns" and method == "GET":
            return self._list(request.url.params, state)
        match = re.fullmatch(r"/api/campaigns/([A-Za-z0-9_]+)", path)
        if method == "GET" and match:
            campaign = state.objects.get(f"cmp:{match.group(1)}")
            if campaign is None:
                return _error(404, "not_found")
            return simulator.json_response(200, {"data": campaign, "included": self._included(campaign["id"], request, state),
                                                 "links": {"self": request.url.path}})
        return _error(404, "not_found")

    @staticmethod
    def _included(campaign_id: str, request: httpx.Request, state: simulator.SimState) -> list[dict[str, Any]]:
        wanted = set((request.url.params.get("include") or "").split(","))
        rows = []
        for key, row in state.objects.items():
            if row.get("campaign_id") != campaign_id:
                continue
            if (key.startswith("aud:") and "campaign-audiences" in wanted) or (key.startswith("msg:") and "campaign-messages" in wanted):
                rows.append({name: value for name, value in row.items() if name != "campaign_id"})
        return rows

    def _create(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        attributes = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
        definition, audiences = attributes.get("definition"), attributes.get("audiences")
        if data.get("type") != "campaign" or not isinstance(definition, dict):
            return _error(400, "invalid")
        if not isinstance(audiences, list) or not 1 <= len(audiences) <= 10:
            return _error(400, "invalid")
        temporary_ids = set()
        for audience in audiences:
            groups = (audience.get("included") or []) + (audience.get("excluded") or []) if isinstance(audience, dict) else None
            if not groups or not audience.get("temporary_id") or any(f"grp:{group}" not in state.objects for group in groups):
                return _error(400, "simulator_unknown_audience")
            temporary_ids.add(audience["temporary_id"])
        messages = attributes.get("messages") or []
        if any(not isinstance(row, dict) or row.get("audience_temporary_id") not in temporary_ids for row in messages):
            return _error(400, "invalid")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        campaign_id = state.next_id("cmp")
        stamp = f"2026-12-11T00:00:{state.counters['clock'] % 60:02d}Z"
        campaign = {"type": "campaign", "id": campaign_id, "attributes": {
            "created_at": stamp, "updated_at": stamp,
            "definition": {"name": definition.get("name"), "builder": definition.get("builder"), "archived": False,
                           "description": definition.get("description"), "send_settings": definition.get("send_settings")}},
            "links": {"self": f"/api/campaigns/{campaign_id}"}}
        state.objects[f"cmp:{campaign_id}"] = campaign
        for audience in audiences:
            audience_id = state.next_id("aud")
            state.objects[f"aud:{audience_id}"] = {"type": "campaign-audience", "id": audience_id, "campaign_id": campaign_id,
                                                   "attributes": {"created": stamp, "updated": stamp, "definition": {
                                                       "name": audience.get("name"), "included": audience.get("included") or [],
                                                       "excluded": audience.get("excluded") or [], "priority": None}}}
        for message in messages:
            message_id = state.next_id("msg")
            state.objects[f"msg:{message_id}"] = {"type": "campaign-message", "id": message_id, "campaign_id": campaign_id,
                                                  "attributes": {"definition": {"name": message.get("name"), "status": "draft"}}}
        return simulator.json_response(201, {"data": campaign})

    def _list(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        rows = [row for key, row in state.objects.items() if key.startswith("cmp:")]
        raw = params.get("filter")
        if raw:
            match = re.fullmatch(r"contains\(name,'([^']*)'\)", raw)
            if not match:
                return _error(400, "simulator_unsupported_filter")
            rows = [row for row in rows if match.group(1) in str(row["attributes"]["definition"].get("name") or "")]
        return simulator.json_response(200, {"data": rows[:100], "links": {
            "self": "/api/campaigns?" + urlencode(dict(params)), "next": None, "prev": None}})


def seed_list(tenant_id: str) -> str:
    """Add a list to the simulated account. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        group_id = state.next_id("lst")
        state.objects[f"grp:{group_id}"] = {"type": "list", "id": group_id}
        return group_id


def add_scheduled_message(tenant_id: str, campaign_id: str, status: str = "scheduled") -> None:
    """Play someone scheduling a message on a simulated campaign in Klaviyo. Tests only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        message_id = state.next_id("msg")
        state.objects[f"msg:{message_id}"] = {"type": "campaign-message", "id": message_id, "campaign_id": campaign_id,
                                              "attributes": {"definition": {"name": "Added in Klaviyo", "status": status}}}


simulator.register(PROVIDER, KlaviyoSimulator)
