"""A private CMS with revision-bound preview, publication, and independent public readback."""
from __future__ import annotations

import json

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderResult, Readback, classify_http
from gluons.core import fingerprint, new_id, utcnow
from gluons.db.models import Approval, Automation, Connection
from gluons.db.session import tenant_tx
from gluons.net import GuardedClient

HOST = "pages.example.test"
ORIGIN = f"https://{HOST}"
PROVIDER = "fixture_cms"
PUBLISH = "fixture.cms.publish"
PAGE = "course-catalog"
UNSCOPED = "billing-policy"


class PublishPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_id: str = Field(pattern=r"^[a-z0-9-]{3,80}$")
    revision: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)


class Site:
    def __init__(self):
        self.drafts = {
            PAGE: {"revision": 1, "title": "Indigo Course Catalog", "body": "Enroll for the January lessons."},
            UNSCOPED: {"revision": 1, "title": "Indigo Payment Terms", "body": "This page is managed by finance."},
        }
        self.published = {}
        self.mutations = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == HOST
        role = request.headers.get("Authorization")
        path = request.url.path
        if request.method == "GET" and path.startswith("/public/"):
            page = self.published.get(path.removeprefix("/public/"))
            return httpx.Response(200, json=page) if page else httpx.Response(404)
        if request.method == "GET" and path.startswith("/publication/"):
            if role != "Fixture CMS revision reader":
                return httpx.Response(403)
            record = self.mutations.get(path.removeprefix("/publication/"))
            return httpx.Response(200, json=record) if record else httpx.Response(404)
        parts = path.strip("/").split("/")
        assert len(parts) == 3 and parts[0] == "pages"
        _, page_id, command = parts
        draft = self.drafts.get(page_id)
        if draft is None:
            return httpx.Response(404)
        if command == "preview" and request.method == "GET" and role == "Fixture website reviewer":
            return httpx.Response(200, json={"page_id": page_id, **draft})
        if command == "draft" and request.method == "POST" and role == "Fixture website author" and page_id == PAGE:
            body = json.loads(request.content)
            self.drafts[page_id] = {**draft, "body": body["body"], "revision": draft["revision"] + 1}
            return httpx.Response(200, json=self.drafts[page_id])
        if command != "publish" or request.method != "POST" or role != "Fixture scoped publisher" or page_id != PAGE:
            return httpx.Response(403)
        if request.headers.get("If-Match") != str(draft["revision"]):
            return httpx.Response(412)
        body = json.loads(request.content)
        current_digest = fingerprint({"title": draft["title"], "body": draft["body"]})
        if body != {"content_digest": current_digest}:
            return httpx.Response(409)
        key = request.headers["Idempotency-Key"]
        if key in self.mutations:
            return httpx.Response(409)
        record = {"page_id": page_id, "revision": draft["revision"], "content_digest": current_digest,
                  "status": "published", "id": f"{page_id}-publication-{draft['revision']}"}
        self.mutations[key] = record
        self.published[page_id] = record | {"title": draft["title"], "body": draft["body"]}
        return httpx.Response(504)


class CmsConnector:
    def client(self, ctx: ConnectorContext, role: str) -> GuardedClient:
        assert ctx.environment == "simulator" and ctx.transport is not None
        return GuardedClient((HOST,), transport=ctx.transport, headers={"Authorization": ctx.credentials()[role]})

    def prepare(self, ctx: ConnectorContext, payload: PublishPage) -> dict:
        return payload.model_dump()

    def execute(self, ctx: ConnectorContext, payload: PublishPage, idempotency_key: str) -> ProviderResult:
        client = self.client(ctx, "writer")
        try:
            expected = fingerprint({"title": payload.title, "body": payload.body})
            response = client.post(f"{ORIGIN}/pages/{payload.page_id}/publish", json={"content_digest": expected},
                                   headers={"Idempotency-Key": idempotency_key, "If-Match": str(payload.revision)})
            if response.status_code >= 400:
                raise classify_http(response.status_code)
            return ProviderResult(response.json()["id"], {"key": idempotency_key})
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: PublishPage, idempotency_key: str) -> ProviderResult | None:
        client = self.client(ctx, "reader")
        try:
            response = client.get(f"{ORIGIN}/publication/{idempotency_key}")
            if response.status_code == 404:
                return None
            return ProviderResult(response.raise_for_status().json()["id"], {"key": idempotency_key})
        finally:
            client.close()

    def verify(self, ctx: ConnectorContext, payload: PublishPage, result: ProviderResult) -> Readback:
        client = self.client(ctx, "reader")
        try:
            response = client.get(f"{ORIGIN}/public/{payload.page_id}")
            if response.status_code == 404:
                return Readback(found=False, matches=False)
            page = response.raise_for_status().json()
        finally:
            client.close()
        actual = fingerprint({"title": page["title"], "body": page["body"]})
        expected = fingerprint({"title": payload.title, "body": payload.body})
        exact = (all(page.get(key) == value for key, value in payload.model_dump().items())
                 and actual == expected == page["content_digest"] and page["id"] == result.provider_object_id
                 and page["status"] == "published")
        return Readback(found=True, matches=exact, record={key: page[key] for key in ("id", "page_id", "revision", "status", "content_digest")})


def test_publishing_a_fictional_cms_page_requires_current_content_and_scope(world, monkeypatch, record_property):
    site = Site()
    transport = httpx.MockTransport(site.handle)
    spec = ActionSpec(name=PUBLISH, permission="publish", risk_tier="R3", capability="storefront", input_model=PublishPage,
                      description="Publish an exact fictional page revision", required_scopes={PROVIDER: ("publish_catalog",)})
    monkeypatch.setitem(actions._ACTIONS, PUBLISH, spec)
    monkeypatch.setitem(actions._CONNECTORS, (PROVIDER, PUBLISH), CmsConnector())

    task = world.order_automation()
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider=PROVIDER, environment="simulator",
            external_account_id=HOST, account_display="Fictional Indigo website", granted_scopes=["publish_catalog"],
            credential_ref=vault.store(db, world.tenant_id, PROVIDER, {
                "writer": "Fixture scoped publisher", "reader": "Fixture CMS revision reader",
            }),
            account_confirmed_at=utcnow(), created_by=world.user_id,
        ))
        row = db.get(Automation, task["id"])
        row.mode, row.status = "supervised", "active"
        signed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "allowed_actions": [PUBLISH], "connection_ids": [connection_id],
        })
        policy.sign(db, world.owner, signed.id)
    with httpx.Client(base_url=ORIGIN, transport=transport) as preview:
        def request(page, key):
            record = preview.get(f"/pages/{page}/preview", headers={"Authorization": "Fixture website reviewer"}).raise_for_status().json()
            return gateway.ActionRequest(
                tenant_id=world.tenant_id, automation_id=task["id"], connection_id=connection_id, mode="supervised",
                action=PUBLISH, skill_actions=(PUBLISH,), idempotency_key=key, transport=transport,
                input={"page_id": page, "revision": record["revision"], "title": record["title"], "body": record["body"]},
            )

        def approve(candidate):
            result = gateway.execute(candidate)
            assert result.status == "waiting_approval", result.reasons
            with tenant_tx(world.tenant_id, world.user_id) as db:
                assert db.get(Approval, result.approval_id).records_after_preview == candidate.input
                approvals.decide(db, world.owner, result.approval_id, "approve")

        assert preview.get(f"/pages/{PAGE}/preview").status_code == 403
        stale = request(PAGE, "indigo-preview-revision-1")
        approve(stale)
        assert preview.get(f"/public/{PAGE}").status_code == 404
        preview.post(f"/pages/{PAGE}/draft", headers={"Authorization": "Fixture website author"},
                     json={"body": "Enroll for the February lessons."}).raise_for_status()
        assert not gateway.execute(stale).verified and not site.mutations

        latest = request(PAGE, "indigo-preview-revision-2")
        approve(latest)
        assert gateway.execute(latest).status == "retry"
        recovered = gateway.execute(latest)
        assert recovered.verified and gateway.execute(latest).duplicate
        public = preview.get(f"/public/{PAGE}").raise_for_status().json()
        assert public["body"] == "Enroll for the February lessons." and public["revision"] == 2
        assert public["id"] == recovered.provider_object_id and len(site.mutations) == 1

        outside = request(UNSCOPED, "indigo-unscoped-policy")
        approve(outside)
        assert not gateway.execute(outside).verified
        assert preview.get(f"/public/{UNSCOPED}").status_code == 404
        assert preview.get(f"/public/{PAGE}").raise_for_status().json() == public
        assert len(site.mutations) == 1
        with tenant_tx(world.tenant_id) as db:
            assert db.get(Connection, connection_id).status == "needs_reauth"
    record_property("scenario_version", "indigo-cms-v1")
    record_property("evidence_environment", "simulator")
