"""Klaviyo draft campaigns, profile updates and email unsubscribes. Gluons never sends or subscribes.

The campaign is created without any message, so it has nothing to send. Writing the email, then
scheduling or sending it, stays with the owner in Klaviyo, under a separate approval if Gluons ever
gains a send action. Readback fails if any message on the campaign is scheduled, sending or sent.

Klaviyo needs a `revision` header; the shapes here follow revision 2026-10-15, where a campaign is a
`definition` plus up to ten audiences of list or segment ids. Private keys authenticate as
`Klaviyo-API-Key`, OAuth tokens as `Bearer`. Klaviyo has no idempotency key and no metadata on a
campaign, so the campaign name ends with a short hash of the gateway key, and a lookup after a lost
response finds the earlier campaign with Klaviyo's `contains(name, …)` filter.

A profile is written through profile import, which creates or updates by email and is safe to
repeat, so a lost response is simply sent again. Profile import carries no consent, and Gluons
refuses custom properties that look like consent, so nothing here can make someone subscribed.

An unsubscribe removes a profile's email marketing consent account-wide. It names the profile by
id, so the email address never appears in a URL, and checks that the id and email belong together.
Klaviyo applies it as a background job, so readback reports it pending until the profile reads
`UNSUBSCRIBED`. Gluons cannot undo it: only the person can subscribe again.

Real Klaviyo accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against developers.klaviyo.com (create, get and list
campaigns, create or update profile, get profile, bulk unsubscribe profiles, API overview, rate
limits, OAuth set-up) and the 2026-10-15 OpenAPI documents.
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
UPSERT_PROFILE = "klaviyo.profile.upsert"
UNSUBSCRIBE = "klaviyo.profile.unsubscribe_email"
REVISION = "2026-10-15"
JSON_API = "application/vnd.api+json"
_ID = re.compile(r"^[A-Za-z0-9_]{6,64}$")
_GROUP = r"^[A-Za-z0-9_]{6,64}$"
_EMAIL = r"^[^@\s\"'(),]+@[^@\s\"'(),]+\.[^@\s\"'(),]+$"
# A custom property named like these could be read as consent by a segment or flow.
_CONSENT_WORDS = re.compile(r"consent|subscri|opt.?in|opt.?out|accepts?.?marketing|gdpr|permission", re.IGNORECASE)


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


class ProfileUpsert(BaseModel):
    """Create or update one profile by email. It never carries consent."""

    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254, pattern=_EMAIL)
    first_name: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\r\n]+$")
    last_name: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\r\n]+$")
    external_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")
    properties: dict[str, str | int | bool] = Field(default_factory=dict)

    @field_validator("properties")
    @classmethod
    def plain_properties(cls, value: dict[str, str | int | bool]) -> dict[str, str | int | bool]:
        if len(value) > 20:
            raise ValueError("Send at most 20 custom properties.")
        for key, item in value.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_ ]{0,49}", key):
                raise ValueError("Name properties with letters, digits, spaces and underscores.")
            if _CONSENT_WORDS.search(key):
                raise ValueError("Gluons never records consent. Leave consent to the person and Klaviyo's own forms.")
            if isinstance(item, str) and len(item) > 500:
                raise ValueError("Keep property values under 500 characters.")
        return value

    def attributes(self) -> dict[str, Any]:
        found = {"email": self.email, "first_name": self.first_name, "last_name": self.last_name, "external_id": self.external_id}
        attributes = {key: value for key, value in found.items() if value is not None}
        if self.properties:
            attributes["properties"] = dict(self.properties)
        return attributes


def _profile(body: Any) -> dict[str, Any] | None:
    data = body.get("data") if isinstance(body, dict) else None
    return data if isinstance(data, dict) and data.get("type") == "profile" and _ID.fullmatch(str(data.get("id", ""))) else None


def _read_profile(ctx: ConnectorContext, profile_id: str, *, subscriptions: bool = False) -> dict[str, Any] | None:
    if not _ID.fullmatch(profile_id):
        raise ProviderError("permanent", "Klaviyo profile identity is invalid.")
    params = {"additional-fields[profile]": "subscriptions"} if subscriptions else None
    return _profile(_call(ctx, "GET", f"/api/profiles/{profile_id}", params=params, allow_404=True))


def _email_hash(email: Any) -> str:
    return sha256_hex(str(email or "").strip().lower())[:32]


class ProfileUpsertConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return KLAVIYO.client(ctx)

    def prepare(self, ctx: ConnectorContext, payload: ProfileUpsert) -> dict:
        _check_key(ctx)
        return {"would_write_profile": sorted(payload.attributes()), "properties": sorted(payload.properties),
                "changes_consent": False,
                "notice": "Klaviyo creates the profile, or updates the one with this email. Consent is not touched."}

    def execute(self, ctx: ConnectorContext, payload: ProfileUpsert, idempotency_key: str) -> ProviderResult:
        body = {"data": {"type": "profile", "attributes": payload.attributes()}}
        profile = _profile(_call(ctx, "POST", "/api/profile-import", json=body, headers={"Content-Type": JSON_API}))
        if profile is None:
            raise ProviderError("ambiguous", "Klaviyo did not confirm the profile.")
        return ProviderResult(profile["id"], {"fields": sorted(payload.attributes()), "email_hash": _email_hash(payload.email),
                                              "changes_consent": False})

    def lookup(self, ctx: ConnectorContext, payload: ProfileUpsert, idempotency_key: str) -> ProviderResult | None:
        return None  # Profile import updates the profile with this email, so sending it again changes nothing more.

    def verify(self, ctx: ConnectorContext, payload: ProfileUpsert, result: ProviderResult) -> Readback:
        profile = _read_profile(ctx, result.provider_object_id or "")
        if profile is None:
            return Readback(found=False, matches=False, mismatches=("profile not found",))
        attributes = profile.get("attributes") or {}
        mismatches = []
        if _email_hash(attributes.get("email")) != _email_hash(payload.email):
            mismatches.append("email")
        for name in ("first_name", "last_name", "external_id"):
            if getattr(payload, name) is not None and attributes.get(name) != getattr(payload, name):
                mismatches.append(name)
        stored = attributes.get("properties") or {}
        mismatches += [f"property {key}" for key, value in sorted(payload.properties.items()) if stored.get(key) != value]
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": profile.get("id"), "fields": sorted(payload.attributes()), "updated": attributes.get("updated")})


class EmailUnsubscribe(BaseModel):
    """Remove one profile's email marketing consent, account-wide."""

    model_config = ConfigDict(extra="forbid")
    profile_id: str = Field(pattern=_ID.pattern)
    email: str = Field(max_length=254, pattern=_EMAIL, description="Must be the profile's email")


def _marketing(profile: dict[str, Any]) -> dict[str, Any]:
    subscriptions = (profile.get("attributes") or {}).get("subscriptions") or {}
    marketing = (subscriptions.get("email") or {}).get("marketing")
    return marketing if isinstance(marketing, dict) else {}


class EmailUnsubscribeConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return KLAVIYO.client(ctx)

    def _check(self, ctx: ConnectorContext, payload: EmailUnsubscribe) -> dict[str, Any]:
        profile = _read_profile(ctx, payload.profile_id, subscriptions=True)
        if profile is None:
            raise ProviderError("permanent", "Klaviyo has no such profile on this account.")
        problems = []
        if _email_hash((profile.get("attributes") or {}).get("email")) != _email_hash(payload.email):
            problems.append("email_does_not_match_profile")
        marketing = _marketing(profile)
        return {"consent": marketing.get("consent"), "can_receive_email_marketing": marketing.get("can_receive_email_marketing"),
                "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: EmailUnsubscribe) -> dict:
        return {"would_unsubscribe": payload.profile_id, "scope": "all email marketing on this account",
                "profile": self._check(ctx, payload),
                "notice": "Klaviyo stops marketing email to this person. Gluons cannot subscribe them again."}

    def execute(self, ctx: ConnectorContext, payload: EmailUnsubscribe, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Klaviyo unsubscribe refused before sending: " + ", ".join(check["problems"]) + ".")
        if check["consent"] == "UNSUBSCRIBED":
            return ProviderResult(payload.profile_id, {"sent": False, "already_unsubscribed": True})
        body = {"data": {"type": "profile-subscription-bulk-delete-job", "attributes": {"profiles": {"data": [
            {"type": "profile", "attributes": {"email": payload.email,
                                               "subscriptions": {"email": {"marketing": {"consent": "UNSUBSCRIBED"}}}}}]}}}}
        _call(ctx, "POST", "/api/profile-subscription-bulk-delete-jobs", json=body, headers={"Content-Type": JSON_API})
        return ProviderResult(payload.profile_id, {"sent": True, "consent_before": check["consent"]})

    def lookup(self, ctx: ConnectorContext, payload: EmailUnsubscribe, idempotency_key: str) -> ProviderResult | None:
        """Unsubscribing twice is harmless, so only a profile that already reads unsubscribed stops a resend."""
        check = self._check(ctx, payload)
        if check["consent"] == "UNSUBSCRIBED":
            return ProviderResult(payload.profile_id, {"sent": True, "recovered_by_lookup": True})
        return None

    def verify(self, ctx: ConnectorContext, payload: EmailUnsubscribe, result: ProviderResult) -> Readback:
        profile = _read_profile(ctx, payload.profile_id, subscriptions=True)
        if profile is None:
            return Readback(found=False, matches=False, mismatches=("profile not found",))
        marketing = _marketing(profile)
        if marketing.get("consent") != "UNSUBSCRIBED":
            raise ProviderError("retryable", "Klaviyo has not finished the unsubscribe yet.")
        mismatches = []
        if marketing.get("can_receive_email_marketing") is not False:
            mismatches.append("can_receive_email_marketing")
        if _email_hash((profile.get("attributes") or {}).get("email")) != _email_hash(payload.email):
            mismatches.append("email")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": profile.get("id"), "consent": marketing.get("consent"),
            "can_receive_email_marketing": marketing.get("can_receive_email_marketing"),
            "consent_timestamp": marketing.get("consent_timestamp")})


register_action(ActionSpec(
    name=DRAFT, permission="draft", risk_tier="R1", capability="email_marketing", input_model=DraftCampaign,
    description="Create a Klaviyo campaign shell for chosen lists or segments, with no message and no send",
    required_scopes={PROVIDER: ("campaigns:read", "campaigns:write")}, irreversible=False,
    resources=lambda payload: {"reference": payload.reference, "audiences": payload.included}))
register_connector(PROVIDER, DRAFT, DraftCampaignConnector())
register_action(ActionSpec(
    name=UPSERT_PROFILE, permission="update_contacts", risk_tier="R2", capability="email_marketing", input_model=ProfileUpsert,
    description="Create or update one Klaviyo profile by email, without touching consent",
    required_scopes={PROVIDER: ("profiles:read", "profiles:write")}, irreversible=False,
    resources=lambda payload: {"profile_email_hash": _email_hash(payload.email)}))
register_connector(PROVIDER, UPSERT_PROFILE, ProfileUpsertConnector())
register_action(ActionSpec(
    name=UNSUBSCRIBE, permission="unsubscribe_contact", risk_tier="R2", capability="email_marketing", input_model=EmailUnsubscribe,
    description="Unsubscribe one Klaviyo profile from all email marketing",
    required_scopes={PROVIDER: ("lists:write", "profiles:read", "profiles:write", "subscriptions:write")}, irreversible=True,
    resources=lambda payload: {"profile": payload.profile_id}))
register_connector(PROVIDER, UNSUBSCRIBE, EmailUnsubscribeConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Klaviyo's JSON:API envelopes and `errors[]`
# shape, requires the revision header, checks audience group ids against seeded lists, and only
# understands the `contains(name, …)` filter the connector uses. Profile import creates or updates
# by email and refuses an external id that belongs to another profile. An unsubscribe job is queued
# and answered 202 with no body; `process_jobs` plays Klaviyo working through the queue. Error codes
# it invents where Klaviyo documents none start with `simulator_`. Every id carries `sim`.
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
        if path == "/api/profile-import" and method == "POST":
            return self._import_profile(simulator.body(request), state)
        if path == "/api/profile-subscription-bulk-delete-jobs" and method == "POST":
            return self._unsubscribe(simulator.body(request), state)
        profile = re.fullmatch(r"/api/profiles/([A-Za-z0-9_]+)", path)
        if method == "GET" and profile:
            return self._get_profile(profile.group(1), request.url.params, state)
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

    _PROFILE_FIELDS = frozenset({"email", "phone_number", "external_id", "first_name", "last_name", "organization", "locale",
                                 "title", "image", "location", "properties"})

    @staticmethod
    def _profiles(state: simulator.SimState) -> list[dict[str, Any]]:
        return [row for key, row in state.objects.items() if key.startswith("prf:")]

    def _import_profile(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        attributes = data.get("attributes") if isinstance(data.get("attributes"), dict) else None
        if data.get("type") != "profile" or attributes is None or set(attributes) - self._PROFILE_FIELDS:
            return _error(400, "invalid")
        email = str(attributes.get("email") or "").strip().lower()
        if not email:
            return _error(400, "invalid")
        by_email = next((row for row in self._profiles(state) if row["attributes"]["email"] == email), None)
        external = attributes.get("external_id")
        by_external = next((row for row in self._profiles(state)
                            if external and row["attributes"].get("external_id") == external), None)
        if by_external is not None and by_email is not None and by_external is not by_email:
            return _error(409, "duplicate_profile")
        profile = by_email or by_external
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        stamp = f"2026-12-11T01:00:{state.counters['clock'] % 60:02d}Z"
        created = profile is None
        if created:
            profile_id = state.next_id("prf")
            profile = {"type": "profile", "id": profile_id, "attributes": {
                "email": email, "created": stamp, "properties": {}, "subscriptions": {"email": {"marketing": {
                    "can_receive_email_marketing": False, "consent": "NEVER_SUBSCRIBED", "consent_timestamp": None,
                    "method": None, "suppression": [], "list_suppressions": []}}}}}
            state.objects[f"prf:{profile_id}"] = profile
        fields = {key: value for key, value in attributes.items() if key != "properties"}
        profile["attributes"].update(fields, email=email, updated=stamp)
        profile["attributes"]["properties"].update(attributes.get("properties") or {})
        return simulator.json_response(201 if created else 200, {"data": self._public(profile, subscriptions=False)})

    @staticmethod
    def _public(profile: dict[str, Any], *, subscriptions: bool) -> dict[str, Any]:
        copy = {**profile, "attributes": {key: value for key, value in profile["attributes"].items()
                                          if subscriptions or key != "subscriptions"}}
        return {**copy, "links": {"self": f"/api/profiles/{profile['id']}"}}

    def _get_profile(self, profile_id: str, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        profile = state.objects.get(f"prf:{profile_id}")
        if profile is None:
            return _error(404, "not_found")
        wanted = "subscriptions" in (params.get("additional-fields[profile]") or "").split(",")
        return simulator.json_response(200, {"data": self._public(profile, subscriptions=wanted)})

    def _unsubscribe(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        profiles = (((data.get("attributes") or {}).get("profiles") or {}).get("data"))
        if data.get("type") != "profile-subscription-bulk-delete-job" or not isinstance(profiles, list) or not 1 <= len(profiles) <= 100:
            return _error(400, "invalid")
        emails = []
        for row in profiles:
            attributes = row.get("attributes") if isinstance(row, dict) else None
            marketing = ((((attributes or {}).get("subscriptions") or {}).get("email") or {}).get("marketing") or {})
            if row.get("type") != "profile" or not (attributes or {}).get("email") or marketing.get("consent") != "UNSUBSCRIBED":
                return _error(400, "invalid")
            emails.append(str(attributes["email"]).strip().lower())
        job_id = state.next_id("job")
        state.objects[f"job:{job_id}"] = {"id": job_id, "emails": emails, "done": False}
        return httpx.Response(202)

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


def seed_profile(tenant_id: str, email: str, *, consent: str = "SUBSCRIBED") -> str:
    """Add a profile with the given email consent to the simulated account. Tests and demos only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        profile_id = state.next_id("prf")
        state.objects[f"prf:{profile_id}"] = {"type": "profile", "id": profile_id, "attributes": {
            "email": email.strip().lower(), "created": "2026-12-01T00:00:00Z", "updated": "2026-12-01T00:00:00Z", "properties": {},
            "subscriptions": {"email": {"marketing": {
                "can_receive_email_marketing": consent == "SUBSCRIBED", "consent": consent,
                "consent_timestamp": "2026-12-01T00:00:00Z" if consent != "NEVER_SUBSCRIBED" else None,
                "method": "FORM" if consent == "SUBSCRIBED" else None, "suppression": [], "list_suppressions": []}}}}}
        return profile_id


def process_jobs(tenant_id: str) -> int:
    """Play Klaviyo working through queued unsubscribe jobs. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        done = 0
        for key, job in list(state.objects.items()):
            if not key.startswith("job:") or job["done"]:
                continue
            for profile in (row for name, row in state.objects.items() if name.startswith("prf:")):
                if profile["attributes"]["email"] in job["emails"]:
                    profile["attributes"]["subscriptions"]["email"]["marketing"].update(
                        consent="UNSUBSCRIBED", can_receive_email_marketing=False, consent_timestamp="2026-12-11T02:00:00Z",
                        method="API")
            job["done"] = True
            done += 1
        return done


simulator.register(PROVIDER, KlaviyoSimulator)
