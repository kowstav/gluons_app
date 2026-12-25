"""Ghost: save a post as a draft, then publish it, and optionally email it, under its own approval.

Each Ghost site has its own Admin API at `https://{admin domain}/ghost/api/admin/`, so the
connection stores the site's admin URL. It is checked like any customer-entered URL: https only and
never an internal address. A Custom Integration's Admin API key (`id:secret`) authenticates by
signing a short HS256 JWT (`kid` = id, `aud` = `/admin/`, at most five minutes long) for each step,
sent as `Authorization: Ghost <token>`. `Accept-Version` names the oldest API version Gluons works
with; `v5.0` lets Ghost 5 and Ghost 6 sites answer. Ghost has no sandbox. A separate site the owner
keeps for testing can be connected as `sandbox`; any other site is production.

A new post is created with `status: draft` from HTML (`?source=html`; Ghost converts it to its
editor format, which can lose some markup). It carries an internal tag `#gluons-<hash>`. Ghost
hides tags that start with `#` from themes, so a lookup after a lost response can find the draft
without readers ever seeing the marker.

Publishing (R3) sets `status: published` with the `updated_at` Ghost last returned, which Ghost
uses to refuse a stale edit. Ghost emails a post if and only if the publish request names an active
newsletter, so Gluons adds `newsletter` and `email_segment` only when the approval says to send
email, and readback checks that an email exists exactly when it was approved. Gluons publishes only
a draft whose title is still the approved one; it does not compare the body, which the owner
reviews in Ghost before approving. Readback never proves that an email was delivered.

Real Ghost sites cannot be connected yet, so these actions run only against the offline simulator
below. Facts checked 2026-12-11 against docs.ghost.org (Admin API authentication and token,
versioning, creating, updating, publishing and sending posts, browse parameters, errors).
"""
from __future__ import annotations

import re
import time
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field, model_validator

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
from gluons.core import sha256_hex
from gluons.net import GuardedClient, HostNotAllowed, assert_safe_customer_url
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "ghost"
DRAFT = "ghost.post.create_draft"
PUBLISH = "ghost.post.publish"
ACCEPT_VERSION = "v5.0"
ADMIN_PATH = "/ghost/api/admin"
SIMULATOR_ORIGIN = "https://ghost-simulator.gluons.invalid"
TOKEN_SECONDS = 240
MEMBER_PAGES = 20
_POST_ID = r"^[a-f0-9]{24}$"
_LINE = r"^[^\r\n]+$"


def _key(credentials: dict[str, Any]) -> tuple[str, bytes]:
    """The Admin API key id and the HMAC key (Ghost's secret is hex)."""
    value = credentials.get("admin_api_key") or credentials.get("api_key")
    if isinstance(value, str) and value.startswith(simulator.SIM_PREFIX):
        # The simulator's credential is the key id; its secret is derived so the JWT is really signed.
        return value, bytes.fromhex(sha256_hex(value))
    key_id, _, secret = value.partition(":") if isinstance(value, str) else ("", "", "")
    if not re.fullmatch(r"[a-f0-9]{8,64}", key_id) or not re.fullmatch(r"(?:[a-f0-9]{2}){16,64}", secret):
        raise ProviderError("auth", "The stored Ghost Admin API key is not in id:secret form. Reconnect the site.")
    return key_id, bytes.fromhex(secret)


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    key_id, secret = _key(credentials)
    now = int(time.time())
    token = jwt.encode({"iat": now, "exp": now + TOKEN_SECONDS, "aud": "/admin/"}, secret, algorithm="HS256",
                       headers={"kid": key_id})
    return {"Authorization": f"Ghost {token}"}


def _origin(ctx: ConnectorContext) -> str:
    if ctx.environment == "simulator":
        return SIMULATOR_ORIGIN
    url = ctx.metadata.get("admin_url")
    if not isinstance(url, str):
        raise ProviderError("permanent", "The Ghost connection has no admin URL. Reconnect the site.")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment or parts.username or parts.port:
        raise ProviderError("permanent", "The Ghost admin URL must be a plain https address.")
    try:
        assert_safe_customer_url(url)
    except HostNotAllowed as exc:
        raise ProviderError("permanent", "The Ghost admin URL is not reachable from Gluons.") from exc
    return f"https://{parts.hostname}{parts.path.rstrip('/')}"


def _api(ctx: ConnectorContext) -> ProviderAPI:
    base = _origin(ctx) + ADMIN_PATH
    return ProviderAPI(PROVIDER, production=base, sandbox=base, headers=_auth,
                       static_headers=(("Accept-Version", ACCEPT_VERSION),))


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    value = credentials.get("admin_api_key") or credentials.get("api_key")
    is_sim = isinstance(value, str) and value.startswith(simulator.SIM_PREFIX)
    if not isinstance(value, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Ghost key does not match this connection. Reconnect the site.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return _api(ctx).call(ctx, method, path, **kwargs)


def _marker(idempotency_key: str) -> str:
    return "#gluons-" + sha256_hex(idempotency_key)[:16]


def _post(ctx: ConnectorContext, post_id: str) -> dict[str, Any] | None:
    found = _call(ctx, "GET", f"/posts/{post_id}/", params={"include": "tags,newsletter"}, allow_404=True)
    posts = (found or {}).get("posts")
    post = posts[0] if isinstance(posts, list) and posts and isinstance(posts[0], dict) else None
    return post if post and post.get("id") == post_id else None


def _tag_names(post: dict[str, Any]) -> list[str]:
    return [str(tag.get("name")) for tag in post.get("tags") or [] if isinstance(tag, dict)]


def _summary(post: dict[str, Any]) -> dict[str, Any]:
    email = post.get("email") if isinstance(post.get("email"), dict) else None
    newsletter = post.get("newsletter") if isinstance(post.get("newsletter"), dict) else None
    return {"post_id": post.get("id"), "status": post.get("status"), "title": post.get("title"), "slug": post.get("slug"),
            "url": post.get("url"), "published_at": post.get("published_at"),
            "newsletter": newsletter.get("slug") if newsletter else None,
            "email_status": email.get("status") if email else None,
            "email_recipient_filter": email.get("recipient_filter") if email else None}


class _GhostConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return _api(ctx).client(ctx)


class DraftPost(BaseModel):
    """A post saved as a Ghost draft. Nothing is published or emailed."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=255, pattern=_LINE)
    html: str = Field(min_length=1, max_length=500_000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    custom_excerpt: str | None = Field(default=None, max_length=300, pattern=_LINE)
    reference: str | None = Field(default=None, max_length=200, pattern=_LINE)

    @model_validator(mode="after")
    def public_tags(self) -> DraftPost:
        if any(not re.fullmatch(r"[^#\r\n,][^\r\n,]{0,190}", tag) for tag in self.tags):
            raise ValueError("Tags must be 1-191 characters, without commas, and must not start with #.")
        return self


class DraftPostConnector(_GhostConnector):
    def prepare(self, ctx: ConnectorContext, payload: DraftPost) -> dict:
        _check_key(ctx)
        return {"would_create_draft": payload.title, "site": urlsplit(_origin(ctx)).hostname, "tags": payload.tags,
                "notice": "Ghost saves the post as a draft. Publishing or emailing it needs a separate approval."}

    def execute(self, ctx: ConnectorContext, payload: DraftPost, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        post: dict[str, Any] = {"title": payload.title, "html": payload.html, "status": "draft",
                                "tags": [*payload.tags, marker]}
        if payload.custom_excerpt:
            post["custom_excerpt"] = payload.custom_excerpt
        created = _call(ctx, "POST", "/posts/", params={"source": "html"}, json={"posts": [post]})
        posts = (created or {}).get("posts")
        post_id = posts[0].get("id") if isinstance(posts, list) and posts and isinstance(posts[0], dict) else None
        if not isinstance(post_id, str) or not re.fullmatch(_POST_ID, post_id):
            raise ProviderError("ambiguous", "Ghost did not return the new post id.")
        return ProviderResult(post_id, {"marker_tag": marker, "status": "draft", "published": False})

    def lookup(self, ctx: ConnectorContext, payload: DraftPost, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        listed = _call(ctx, "GET", "/posts/", params={"filter": "status:draft", "include": "tags", "limit": 50,
                                                      "order": "created_at desc"}) or {}
        matches = [post for post in listed.get("posts") or [] if isinstance(post, dict) and marker in _tag_names(post)]
        if len(matches) > 1:
            raise ProviderError("ambiguous", "Ghost has more than one draft with this Gluons marker. Check them by hand.")
        if not matches:
            return None
        return ProviderResult(str(matches[0].get("id")), {"marker_tag": marker, "status": "draft", "published": False,
                                                           "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: DraftPost, result: ProviderResult) -> Readback:
        found = _post(ctx, str(result.provider_object_id))
        if found is None:
            return Readback(found=False, matches=False, mismatches=("post not found",))
        marker = result.receipt.get("marker_tag")
        names = _tag_names(found)
        mismatches = [name for name, ok in (
            ("status", found.get("status") == "draft"), ("title", found.get("title") == payload.title),
            ("marker_tag", bool(marker) and marker in names),
            ("tags", sorted(name for name in names if name != marker) == sorted(payload.tags))) if not ok]
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches),
                        record={**_summary(found), "simulator": bool(found.get("simulator"))})


class PublishPost(BaseModel):
    """Publish one reviewed draft on the site, and email it only if the approval says so."""

    model_config = ConfigDict(extra="forbid")
    post_id: str = Field(pattern=_POST_ID)
    title: str = Field(min_length=1, max_length=255, pattern=_LINE, description="The approved title; must still match")
    send_email: bool = False
    newsletter_slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9\-]{0,190}$")
    email_segment: Literal["all", "status:free", "status:-free"] = "all"

    @model_validator(mode="after")
    def email_needs_newsletter(self) -> PublishPost:
        if self.send_email != (self.newsletter_slug is not None):
            raise ValueError("Name a newsletter exactly when the post is to be emailed.")
        return self


def _readers(ctx: ConnectorContext, found: set[str]) -> set[str]:
    """Every member who gets some newsletter. Ghost documents no filter by email, so the list is read once, in pages."""
    for page in range(1, MEMBER_PAGES + 1):
        body = _call(ctx, "GET", "/members/", params={"limit": 100, "page": page}) or {}
        found.update(str(row.get("email", "")).lower() for row in body.get("members") or [] if row.get("subscribed") is not False)
        if not ((body.get("meta") or {}).get("pagination") or {}).get("next"):
            return found
    raise ProviderError("permanent", "This site has too many members to check against your opt-outs. Compare the lists in Ghost first.")


class PublishPostConnector(_GhostConnector):
    def _check(self, ctx: ConnectorContext, payload: PublishPost) -> dict[str, Any]:
        found = _post(ctx, payload.post_id)
        if found is None:
            raise ProviderError("permanent", "Ghost has no such post.")
        problems = []
        if found.get("status") != "draft":
            problems.append("post_not_draft")
        if found.get("title") != payload.title:
            problems.append("title_changed")
        if not isinstance(found.get("updated_at"), str):
            problems.append("updated_at_missing")
        return {**_summary(found), "updated_at": found.get("updated_at"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: PublishPost) -> dict:
        return {"would_publish": payload.post_id, "post": self._check(ctx, payload),
                "email": {"newsletter": payload.newsletter_slug, "segment": payload.email_segment} if payload.send_email else None,
                "notice": "Publishing makes the post public on the site." + (
                    " It is also emailed to the chosen members, and an email cannot be recalled." if payload.send_email
                    else " No email is sent.")}

    def execute(self, ctx: ConnectorContext, payload: PublishPost, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Ghost publish refused before sending: " + ", ".join(check["problems"]) + ".")
        if payload.send_email:
            readers: set[str] = set()
            assert_audience_clear(ctx.tenant_id, lambda email: email in (readers or _readers(ctx, readers)))
        params = {"newsletter": payload.newsletter_slug, "email_segment": payload.email_segment} if payload.send_email else None
        updated = _call(ctx, "PUT", f"/posts/{payload.post_id}/", params=params,
                        json={"posts": [{"status": "published", "updated_at": check["updated_at"]}]})
        posts = (updated or {}).get("posts")
        status = posts[0].get("status") if isinstance(posts, list) and posts and isinstance(posts[0], dict) else None
        return ProviderResult(payload.post_id, {"status": status, "emailed": payload.send_email})

    def lookup(self, ctx: ConnectorContext, payload: PublishPost, idempotency_key: str) -> ProviderResult | None:
        found = _post(ctx, payload.post_id)
        if found is None:
            raise ProviderError("ambiguous", "Ghost no longer shows this post. Check the site by hand.")
        if found.get("status") == "draft":
            return None
        if found.get("status") in ("published", "sent"):
            return ProviderResult(payload.post_id, {**_summary(found), "recovered_by_lookup": True})
        raise ProviderError("ambiguous", f"Ghost shows the post as {found.get('status')}. Check it before trying again.")

    def verify(self, ctx: ConnectorContext, payload: PublishPost, result: ProviderResult) -> Readback:
        found = _post(ctx, payload.post_id)
        if found is None:
            return Readback(found=False, matches=False, mismatches=("post not found",))
        summary = _summary(found)
        mismatches = []
        if found.get("status") != "published":
            mismatches.append("status")
        if found.get("title") != payload.title:
            mismatches.append("title")
        if payload.send_email and (summary["newsletter"] != payload.newsletter_slug or summary["email_status"] is None):
            mismatches.append("email")
        if not payload.send_email and summary["email_status"] is not None:
            mismatches.append("email_sent_without_approval")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            **summary, "email_delivery_verified": False, "simulator": bool(found.get("simulator"))})


register_action(ActionSpec(
    name=DRAFT, permission="draft", risk_tier="R1", capability="publishing", input_model=DraftPost,
    description="Save a Ghost post as a draft; nothing is published or emailed", irreversible=False,
    resources=lambda payload: {"title": payload.title}))
register_connector(PROVIDER, DRAFT, DraftPostConnector())
register_action(ActionSpec(
    name=PUBLISH, permission="publish", risk_tier="R3", capability="publishing", input_model=PublishPost,
    description="Publish one reviewed Ghost draft, and email it to one newsletter only when approved", irreversible=True,
    resources=lambda payload: {"post": payload.post_id, "newsletter": payload.newsletter_slug}))
register_connector(PROVIDER, PUBLISH, PublishPostConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the Admin API post paths above at a fixed `.invalid` host and checks
# the JWT as Ghost does: HS256, `kid`, audience `/admin/`, at most five minutes. It keeps Ghost's
# shapes (`posts` arrays, `meta.pagination`, `errors` with a `type`), internal `#` tags, the
# `updated_at` check on edits, and emails a published post only when a seeded active newsletter is
# named. Ids are 24 hex digits; the 409 for a stale `updated_at` is the simulator's choice, since
# Ghost's docs do not state the status. Everything it returns carries `simulator: true`.
# ---------------------------------------------------------------------------------------------


def _error(status: int, kind: str, message: str) -> httpx.Response:
    return simulator.json_response(status, {"errors": [{"message": message, "type": kind}]})


def _jwt_ok(request: httpx.Request) -> bool:
    header = request.headers.get("authorization", "")
    if not header.startswith("Ghost "):
        return False
    token = header[6:]
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        if not isinstance(kid, str) or not kid.startswith(simulator.SIM_PREFIX):
            return False
        claims = jwt.decode(token, bytes.fromhex(sha256_hex(kid)), algorithms=["HS256"], audience="/admin/")
    except jwt.PyJWTError:
        return False
    return isinstance(claims.get("iat"), int) and claims.get("exp", 0) - claims["iat"] <= 300


class GhostSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not _jwt_ok(request):
            return _error(401, "UnauthorizedError", "Invalid token")
        if request.url.host == urlsplit(SIMULATOR_ORIGIN).hostname and request.method == "GET" and request.url.path == ADMIN_PATH + "/members/":
            rows = [row for key, row in state.objects.items() if key.startswith("member:")]
            page, limit = int(request.url.params.get("page", 1)), int(request.url.params.get("limit", 15))
            return simulator.json_response(200, {"members": rows[(page - 1) * limit:page * limit], "meta": {"pagination": {
                "page": page, "limit": limit, "next": page + 1 if len(rows) > page * limit else None}}})
        match = re.fullmatch(ADMIN_PATH + r"/posts/(?:([a-f0-9]{24})/)?", request.url.path)
        if request.url.host != urlsplit(SIMULATOR_ORIGIN).hostname or not match:
            return _error(404, "NotFoundError", "Resource not found")
        post_id, method, params = match.group(1), request.method, request.url.params
        if post_id is None and method == "POST":
            return self._create(simulator.body(request), params, state)
        if post_id is None and method == "GET":
            return self._browse(params, state)
        post = state.objects.get(f"post:{post_id}")
        if post is None:
            return _error(404, "NotFoundError", "Post not found.")
        if method == "GET":
            return simulator.json_response(200, {"posts": [self._view(post)]})
        if method == "PUT":
            return self._edit(simulator.body(request), params, post, state)
        return _error(404, "NotFoundError", "Resource not found")

    @staticmethod
    def _view(post: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in post.items() if not key.startswith("_")}

    @staticmethod
    def _stamp(state: simulator.SimState) -> str:
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        return f"2026-12-11T00:{state.counters['clock'] // 60 % 60:02d}:{state.counters['clock'] % 60:02d}.000Z"

    def _create(self, body: dict[str, Any], params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        posts = body.get("posts")
        if not isinstance(posts, list) or len(posts) != 1 or not isinstance(posts[0], dict) or not posts[0].get("title"):
            return _error(422, "ValidationError", "Validation error, cannot save post.")
        given = posts[0]
        state.counters["post"] = state.counters.get("post", 0) + 1
        post_id = f"{state.counters['post']:024x}"
        tags = [{"id": "tag" + sha256_hex(name)[:21], "name": name, "slug": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
                 "visibility": "internal" if name.startswith("#") else "public"} for name in given.get("tags") or []]
        stamp = self._stamp(state)
        post = {"id": post_id, "uuid": f"00000000-0000-4000-8000-{state.counters['post']:012d}", "title": given["title"],
                "slug": re.sub(r"[^a-z0-9]+", "-", given["title"].lower()).strip("-"), "status": given.get("status", "draft"),
                "html": given.get("html") if params.get("source") == "html" else None, "tags": tags,
                "custom_excerpt": given.get("custom_excerpt"), "created_at": stamp, "updated_at": stamp,
                "published_at": None, "url": f"{SIMULATOR_ORIGIN}/p/{post_id}/", "newsletter": None, "email": None,
                "simulator": True}
        state.objects[f"post:{post_id}"] = post
        return simulator.json_response(201, {"posts": [self._view(post)]})

    def _browse(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        wanted = params.get("filter")
        if wanted is not None and not re.fullmatch(r"status:(draft|published|scheduled|sent)", wanted):
            return _error(400, "BadRequestError", "Error parsing filter")
        rows = [post for key, post in state.objects.items() if key.startswith("post:")
                and (wanted is None or post["status"] == wanted.split(":")[1])]
        rows.sort(key=lambda post: post["created_at"] + post["id"], reverse=params.get("order", "").endswith("desc"))
        limit = max(1, min(int(params.get("limit", 15)), 100))
        page = max(1, int(params.get("page", 1)))
        pages = max(1, -(-len(rows) // limit))
        return simulator.json_response(200, {"posts": [self._view(post) for post in rows[(page - 1) * limit:page * limit]],
                                             "meta": {"pagination": {"page": page, "limit": limit, "pages": pages,
                                                                     "total": len(rows), "next": page + 1 if page < pages else None,
                                                                     "prev": page - 1 if page > 1 else None}}})

    def _edit(self, body: dict[str, Any], params: httpx.QueryParams, post: dict[str, Any],
              state: simulator.SimState) -> httpx.Response:
        posts = body.get("posts")
        change = posts[0] if isinstance(posts, list) and posts and isinstance(posts[0], dict) else None
        if change is None or not change.get("updated_at"):
            return _error(422, "ValidationError", "Validation error, cannot edit post.")
        if change["updated_at"] != post["updated_at"]:
            return _error(409, "UpdateCollisionError", "Saving failed! Someone else is editing this post.")
        newsletter = None
        if params.get("newsletter"):
            newsletter = state.objects.get(f"newsletter:{params['newsletter']}")
            if newsletter is None or newsletter["status"] != "active":
                return _error(422, "ValidationError", "The newsletter is not active.")
        if change.get("status") == "published" and post["status"] == "draft":
            post["status"], post["published_at"] = "published", self._stamp(state)
            if newsletter is not None:
                post["newsletter"] = {"slug": newsletter["slug"], "name": newsletter["name"]}
                post["email"] = {"status": "submitted", "recipient_filter": params.get("email_segment", "all"),
                                 "email_count": newsletter["members"]}
        if "title" in change:
            post["title"] = change["title"]
        post["updated_at"] = self._stamp(state)
        return simulator.json_response(200, {"posts": [self._view(post)]})


def seed_newsletter(tenant_id: str, slug: str = "default-newsletter", *, members: int = 40, status: str = "active") -> None:
    """Add one simulated Ghost newsletter. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"newsletter:{slug}"] = {
            "slug": slug, "name": slug.replace("-", " ").title(), "members": members, "status": status}


def seed_member(tenant_id: str, email: str, *, subscribed: bool = True) -> None:
    """Add one simulated Ghost member. Tests and demos only."""
    simulator.state(PROVIDER, tenant_id).objects[f"member:{email.lower()}"] = {"email": email.lower(), "subscribed": subscribed}


simulator.register(PROVIDER, GhostSimulator)
