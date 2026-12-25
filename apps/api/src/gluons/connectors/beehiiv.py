"""beehiiv: save a newsletter post as a draft, then publish it under its own approval.

beehiiv's API v2 lives at `https://api.beehiiv.com/v2` and takes an API key or OAuth token as
Bearer. Creating and updating posts needs the `posts:write` scope and a publication on beehiiv's
Pro or Enterprise plan. beehiiv has no sandbox, so a connection is either production or the offline
simulator, and a simulator key is refused anywhere else.

A new post is sent with `status: draft`, which beehiiv neither schedules nor publishes. beehiiv
builds the post in the background: the create call returns its id, and reading it may answer 202
until it exists, so readback stays pending until then. beehiiv posts have no field Gluons can use as
a hidden marker, so after a lost response Gluons looks for exactly one draft with the same title
and subtitle created in the last day. If there is more than one, it stops and asks the owner.

Publishing (R3) moves the draft to `confirmed`, which beehiiv documents as publishing it now, or at
`scheduled_at`, to the post's web and email audiences. A confirmed post cannot go back to draft.
Gluons publishes only a draft whose title is still the approved one. It does not compare the body:
the owner reviews the beehiiv preview before approving. Readback proves the post is confirmed at
beehiiv, never that an email was delivered.

Real beehiiv publications cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against developers.beehiiv.com (API v2: create, show,
list and update posts, OAuth scopes, rate limits, error shape).
"""
from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.contact_rules import assert_audience_clear
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "beehiiv"
DRAFT = "beehiiv.post.create_draft"
PUBLISH = "beehiiv.post.publish"
BEEHIIV = ProviderAPI(PROVIDER, production="https://api.beehiiv.com/v2")
_PUBLICATION = r"^pub_[A-Za-z0-9\-]{1,64}$"
_POST = r"^post_[A-Za-z0-9\-]{1,64}$"
_LINE = r"^[^\r\n]+$"
LOOKUP_WINDOW_SECONDS = 24 * 3600


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("access_token") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored beehiiv key does not match this connection. Reconnect the publication.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return BEEHIIV.call(ctx, method, path, **kwargs)


def _post(ctx: ConnectorContext, publication_id: str, post_id: str) -> dict[str, Any] | None:
    found = _call(ctx, "GET", f"/publications/{publication_id}/posts/{post_id}", allow_404=True)
    data = (found or {}).get("data")
    if isinstance(data, dict) and data.get("state") == "pending":
        raise ProviderError("retryable", "beehiiv is still building the post.")
    return data if isinstance(data, dict) and data.get("id") == post_id else None


def _summary(post: dict[str, Any]) -> dict[str, Any]:
    return {"post_id": post.get("id"), "status": post.get("status"), "title": post.get("title"),
            "subtitle": post.get("subtitle"), "audience": post.get("audience"), "platform": post.get("platform"),
            "publish_date": post.get("publish_date"), "web_url": post.get("web_url")}


class _BeehiivConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return BEEHIIV.client(ctx)


class DraftPost(BaseModel):
    """A post saved as a beehiiv draft. Nothing is scheduled, published or emailed."""

    model_config = ConfigDict(extra="forbid")
    publication_id: str = Field(pattern=_PUBLICATION)
    title: str = Field(min_length=1, max_length=250, pattern=_LINE)
    subtitle: str | None = Field(default=None, max_length=250, pattern=_LINE)
    body_html: str = Field(min_length=1, max_length=200_000)
    content_tags: list[str] = Field(default_factory=list, max_length=10)
    reference: str | None = Field(default=None, max_length=200, pattern=_LINE)


def _tags_ok(tags: list[str]) -> None:
    if any(not re.fullmatch(r"[^\r\n,]{1,50}", tag) for tag in tags):
        raise ProviderError("permanent", "A content tag is empty, too long or contains a comma.")


class DraftPostConnector(_BeehiivConnector):
    def prepare(self, ctx: ConnectorContext, payload: DraftPost) -> dict:
        _tags_ok(payload.content_tags)
        _check_key(ctx)
        return {"would_create_draft": payload.title, "publication_id": payload.publication_id,
                "body_characters": len(payload.body_html),
                "notice": "beehiiv saves the post as a draft. Publishing or emailing it needs a separate approval."}

    def execute(self, ctx: ConnectorContext, payload: DraftPost, idempotency_key: str) -> ProviderResult:
        _tags_ok(payload.content_tags)
        body: dict[str, Any] = {"title": payload.title, "body_content": payload.body_html, "status": "draft"}
        if payload.subtitle:
            body["subtitle"] = payload.subtitle
        if payload.content_tags:
            body["content_tags"] = payload.content_tags
        created = _call(ctx, "POST", f"/publications/{payload.publication_id}/posts", json=body)
        post_id = ((created or {}).get("data") or {}).get("id")
        if not isinstance(post_id, str) or not re.fullmatch(_POST, post_id):
            raise ProviderError("ambiguous", "beehiiv did not return the new post id.")
        return ProviderResult(post_id, {"publication_id": payload.publication_id, "status": "draft", "published": False})

    def lookup(self, ctx: ConnectorContext, payload: DraftPost, idempotency_key: str) -> ProviderResult | None:
        listed = _call(ctx, "GET", f"/publications/{payload.publication_id}/posts",
                       params={"status": "draft", "order_by": "created", "direction": "desc", "limit": 100}) or {}
        since = time.time() - LOOKUP_WINDOW_SECONDS
        matches = [post for post in listed.get("data") or [] if isinstance(post, dict)
                   and post.get("title") == payload.title and (post.get("subtitle") or None) == payload.subtitle
                   and isinstance(post.get("created"), int) and post["created"] >= since]
        if len(matches) > 1:
            raise ProviderError("ambiguous", "beehiiv has several recent drafts with this title. Check them before trying again.")
        if not matches:
            return None
        return ProviderResult(str(matches[0]["id"]), {"publication_id": payload.publication_id, "status": "draft",
                                                      "published": False, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: DraftPost, result: ProviderResult) -> Readback:
        found = _post(ctx, payload.publication_id, str(result.provider_object_id))
        if found is None:
            return Readback(found=False, matches=False, mismatches=("post not found",))
        mismatches = [name for name, ok in (
            ("status", found.get("status") == "draft"), ("title", found.get("title") == payload.title),
            ("subtitle", (found.get("subtitle") or None) == payload.subtitle),
            ("content_tags", sorted(found.get("content_tags") or []) == sorted(payload.content_tags))) if not ok]
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches),
                        record={**_summary(found), "simulator": bool(found.get("simulator"))})


class PublishPost(BaseModel):
    """Publish one reviewed draft now, or at `scheduled_at`, to the audiences set on the post."""

    model_config = ConfigDict(extra="forbid")
    publication_id: str = Field(pattern=_PUBLICATION)
    post_id: str = Field(pattern=_POST)
    title: str = Field(min_length=1, max_length=250, pattern=_LINE, description="The approved title; must still match")
    scheduled_at: datetime | None = Field(default=None, description="UTC; omit to publish now")


def _schedule(payload: PublishPost) -> int | None:
    if payload.scheduled_at is None:
        return None
    moment = payload.scheduled_at if payload.scheduled_at.tzinfo else payload.scheduled_at.replace(tzinfo=UTC)
    return int(moment.timestamp())


def _subscribed(ctx: ConnectorContext, publication_id: str, email: str) -> bool:
    """beehiiv does not list its subscription states, so only a missing or inactive one counts as gone."""
    found = _call(ctx, "GET", f"/publications/{publication_id}/subscriptions/by_email/{quote(email, safe='')}", allow_404=True)
    return found is not None and (found.get("data") or {}).get("status") != "inactive"


class PublishPostConnector(_BeehiivConnector):
    def _check(self, ctx: ConnectorContext, payload: PublishPost) -> dict[str, Any]:
        found = _post(ctx, payload.publication_id, payload.post_id)
        if found is None:
            raise ProviderError("permanent", "beehiiv has no such post.")
        problems = []
        if found.get("status") != "draft":
            problems.append("post_not_draft")
        if found.get("title") != payload.title:
            problems.append("title_changed")
        when = _schedule(payload)
        if when is not None and when < time.time() + 60:
            problems.append("schedule_in_past")
        return {**_summary(found), "recipient_count": found.get("recipient_count"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: PublishPost) -> dict:
        return {"would_publish": payload.post_id, "post": self._check(ctx, payload),
                "scheduled_at": payload.scheduled_at.isoformat() if payload.scheduled_at else None,
                "notice": "Publishing sends the post to its web and email audiences in beehiiv. It cannot be returned "
                          "to draft, and an email cannot be recalled."}

    def execute(self, ctx: ConnectorContext, payload: PublishPost, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "beehiiv publish refused before sending: " + ", ".join(check["problems"]) + ".")
        assert_audience_clear(ctx.tenant_id, lambda email: _subscribed(ctx, payload.publication_id, email))
        body: dict[str, Any] = {"status": "confirmed"}
        if payload.scheduled_at is not None:
            body["scheduled_at"] = datetime.fromtimestamp(_schedule(payload) or 0, UTC).isoformat().replace("+00:00", "Z")
        _call(ctx, "PATCH", f"/publications/{payload.publication_id}/posts/{payload.post_id}", json=body)
        return ProviderResult(payload.post_id, {"publication_id": payload.publication_id, "status": "confirmed",
                                                "scheduled": payload.scheduled_at is not None})

    def lookup(self, ctx: ConnectorContext, payload: PublishPost, idempotency_key: str) -> ProviderResult | None:
        found = _post(ctx, payload.publication_id, payload.post_id)
        if found is None:
            raise ProviderError("ambiguous", "beehiiv no longer shows this post. Check it by hand.")
        if found.get("status") == "draft":
            return None
        if found.get("status") == "confirmed":
            return ProviderResult(payload.post_id, {**_summary(found), "recovered_by_lookup": True})
        raise ProviderError("ambiguous", f"beehiiv shows the post as {found.get('status')}. Check it before trying again.")

    def verify(self, ctx: ConnectorContext, payload: PublishPost, result: ProviderResult) -> Readback:
        found = _post(ctx, payload.publication_id, payload.post_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("post not found",))
        mismatches = []
        if found.get("status") != "confirmed":
            mismatches.append("status")
        if found.get("title") != payload.title:
            mismatches.append("title")
        when = _schedule(payload)
        if when is not None and found.get("publish_date") != when:
            mismatches.append("schedule")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            **_summary(found), "recipient_count": found.get("recipient_count"), "email_delivery_verified": False,
            "simulator": bool(found.get("simulator"))})


register_action(ActionSpec(
    name=DRAFT, permission="draft", risk_tier="R1", capability="email_marketing", input_model=DraftPost,
    description="Save a beehiiv post as a draft; nothing is scheduled, published or emailed",
    required_scopes={PROVIDER: ("posts:read", "posts:write")}, irreversible=False,
    resources=lambda payload: {"publication": payload.publication_id}))
register_connector(PROVIDER, DRAFT, DraftPostConnector())
register_action(ActionSpec(
    name=PUBLISH, permission="publish", risk_tier="R3", capability="email_marketing", input_model=PublishPost,
    description="Publish one reviewed beehiiv draft to its web and email audiences, now or at a set time",
    required_scopes={PROVIDER: ("posts:read", "posts:write", "subscriptions:read")}, irreversible=True,
    resources=lambda payload: {"publication": payload.publication_id, "post": payload.post_id}))
register_connector(PROVIDER, PUBLISH, PublishPostConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the post paths above with beehiiv's shapes: `data` envelopes, epoch
# second dates, the `draft`/`confirmed` statuses and their one-way transition, the Pro or Enterprise
# plan requirement, list filters and paging, and errors as `{status, statusText, errors}`. Ids are
# `pub_sim000001` and `post_sim000001`; error codes beehiiv does not document start `simulator_`.
# A publication seeded with `slow=True` answers 202 for new posts until `finish_building` runs.
# ---------------------------------------------------------------------------------------------

_STATUS_TEXT = {400: "Bad Request", 403: "Forbidden", 404: "Not Found"}


def _error(status: int, message: str, code: str) -> httpx.Response:
    return simulator.json_response(status, {"status": status, "statusText": _STATUS_TEXT.get(status, "Error"),
                                            "errors": [{"message": message, "code": code}]})


def _view(post: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in post.items() if not key.startswith("_")}


class BeehiivSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        listed = re.fullmatch(r"/v2/publications/([^/]+)/subscriptions/by_email/(.+)", request.url.path)
        if listed and request.method == "GET":
            row = state.objects.get(f"subscription:{listed.group(1)}:{listed.group(2).lower()}")
            return simulator.json_response(200, {"data": row}) if row else _error(404, "Not found.", "simulator_subscription_not_found")
        match = re.fullmatch(r"/v2/publications/([^/]+)/posts(?:/([^/]+))?", request.url.path)
        if not match:
            return _error(404, "Not found.", "simulator_unknown_path")
        publication = state.objects.get(f"publication:{match.group(1)}")
        if publication is None:
            return _error(404, "Publication not found.", "simulator_publication_not_found")
        post_id, method = match.group(2), request.method
        if method in ("POST", "PATCH") and publication["plan"] not in ("pro", "enterprise"):
            return _error(403, "This endpoint is available on the Pro and Enterprise plans.", "simulator_plan_required")
        if post_id is None and method == "POST":
            return self._create(simulator.body(request), publication, state)
        if post_id is None and method == "GET":
            return self._list(request.url.params, publication, state)
        post = state.objects.get(f"post:{post_id}")
        if post is None or post["_publication"] != publication["id"]:
            return _error(404, "Post not found.", "simulator_post_not_found")
        if method == "GET":
            if post.get("_building"):
                return simulator.json_response(202, {"status": 202, "statusText": "Accepted",
                                                     "data": {"id": post["id"], "state": "pending"}})
            return simulator.json_response(200, {"data": _view(post)})
        if method == "PATCH":
            return self._update(simulator.body(request), post, publication)
        return _error(404, "Not found.", "simulator_unknown_path")

    @staticmethod
    def _create(body: dict[str, Any], publication: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        if not body.get("title") or ("blocks" in body) == ("body_content" in body):
            return _error(400, "Give a title and exactly one of blocks or body_content.", "simulator_invalid_body")
        if body.get("status", "draft") not in ("draft", "confirmed"):
            return _error(400, "Invalid status.", "simulator_invalid_status")
        post_id = state.next_id("post")
        post = {"id": post_id, "title": body["title"], "subtitle": body.get("subtitle") or "",
                "status": body.get("status", "draft"), "content_tags": list(body.get("content_tags") or []),
                "created": int(time.time()), "publish_date": None, "audience": "free", "platform": "both",
                "web_url": f"https://simulated.beehiiv.invalid/p/{post_id}", "recipient_count": publication["subscribers"],
                "simulator": True, "_publication": publication["id"], "_body": body.get("body_content") or body.get("blocks"),
                "_building": publication["slow"]}
        state.objects[f"post:{post_id}"] = post
        return simulator.json_response(201, {"data": {"id": post_id, "preview_url": post["web_url"] + "?preview=1"}})

    @staticmethod
    def _list(params: httpx.QueryParams, publication: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        status = params.get("status", "all")
        rows = [post for key, post in state.objects.items() if key.startswith("post:")
                and post["_publication"] == publication["id"] and not post.get("_building")
                and (status == "all" or post["status"] == status)]
        rows.sort(key=lambda post: (post["created"], post["id"]), reverse=params.get("direction", "asc") == "desc")
        limit = max(1, min(int(params.get("limit", 10)), 100))
        page = max(1, int(params.get("page", 1)))
        chunk = rows[(page - 1) * limit:page * limit]
        return simulator.json_response(200, {"data": [_view(post) for post in chunk], "limit": limit, "page": page,
                                             "total_results": len(rows), "total_pages": max(1, -(-len(rows) // limit))})

    @staticmethod
    def _update(body: dict[str, Any], post: dict[str, Any], publication: dict[str, Any]) -> httpx.Response:
        status = body.get("status")
        if status is not None and status not in ("draft", "confirmed"):
            return _error(400, "Invalid status.", "simulator_invalid_status")
        if post["status"] == "confirmed" and status == "draft":
            return _error(400, "A confirmed post cannot be moved back to draft.", "simulator_invalid_transition")
        if "scheduled_at" in body and post["status"] == "confirmed" and post.get("_sent"):
            return _error(400, "scheduled_at cannot be updated after the post has been sent.", "simulator_already_sent")
        if status == "confirmed" and post["status"] == "draft":
            post["status"] = "confirmed"
            if body.get("scheduled_at"):
                post["publish_date"] = int(datetime.fromisoformat(str(body["scheduled_at"]).replace("Z", "+00:00")).timestamp())
            else:
                post["publish_date"], post["_sent"] = int(time.time()), publication["subscribers"]
        for field in ("title", "subtitle"):
            if field in body:
                post[field] = body[field]
        return simulator.json_response(200, {"data": _view(post)})


def seed_publication(tenant_id: str, *, plan: str = "pro", subscribers: int = 120, slow: bool = False) -> str:
    """Add one simulated beehiiv publication. Tests and demos only."""
    with simulator._LOCK:
        sim = simulator.state(PROVIDER, tenant_id)
        publication_id = sim.next_id("pub")
        sim.objects[f"publication:{publication_id}"] = {"id": publication_id, "plan": plan, "subscribers": subscribers,
                                                        "slow": slow}
        return publication_id


def seed_subscriber(tenant_id: str, publication_id: str, email: str, status: str = "active") -> None:
    """Add one reader to a simulated publication. Tests and demos only."""
    simulator.state(PROVIDER, tenant_id).objects[f"subscription:{publication_id}:{email.lower()}"] = {"email": email.lower(), "status": status}


def finish_building(tenant_id: str) -> int:
    """Play beehiiv's background post build. Tests and demos only; no API path."""
    with simulator._LOCK:
        done = 0
        for key, post in simulator.state(PROVIDER, tenant_id).objects.items():
            if key.startswith("post:") and post.get("_building"):
                post["_building"], done = False, done + 1
        return done


simulator.register(PROVIDER, BeehiivSimulator)
