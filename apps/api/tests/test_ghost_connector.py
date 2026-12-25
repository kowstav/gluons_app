"""Ghost drafts and publishing through the real gateway against the offline simulator.

Simulator evidence only: no Ghost site, key or network call is involved. The simulator checks the
Admin API JWT and answers Ghost's documented post paths and shapes, so these tests prove connector,
gateway and readback behaviour, not that a Ghost site accepted or emailed anything. The production
JWT and site URL handling are checked against a labelled provider double.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import jwt
import pytest
from pydantic import ValidationError

from gluons import gateway
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import ghost
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, receipt_environment, request

ACTIONS = [ghost.DRAFT, ghost.PUBLISH]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "ghost")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _draft(title: str = "Spring launch", **extra) -> dict:
    return {"title": title, "html": "<p>Hello <strong>readers</strong></p>", "tags": ["News"], **extra}


def _posts(world) -> list[dict]:
    return [row for key, row in simulator.state("ghost", world.tenant_id).objects.items() if key.startswith("post:")]


def _puts(world) -> list[str]:
    return [path for method, path in simulator.state("ghost", world.tenant_id).requests if method == "PUT"]


def _make_draft(world, connection_id: str, automation_id: str, key: str = "draft-1") -> dict:
    result = approve_and_run(world, request(world, automation_id, connection_id, ghost.DRAFT, _draft(), key))
    assert result.verified and result.status == "success", result.reasons
    return _posts(world)[-1]


def _publish(post: dict, **extra) -> dict:
    return {"post_id": post["id"], "title": post["title"], **extra}


def test_the_catalog_reports_ghost_actions_and_simulator_but_no_live_connection():
    view = catalog.get("ghost").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("ghost") == []


def test_a_draft_carries_a_hidden_marker_and_publishes_without_email_unless_approved(world):
    connection_id, automation_id = _setup(world)
    ghost.seed_newsletter(world.tenant_id)
    draft = approve_and_run(world, request(world, automation_id, connection_id, ghost.DRAFT, _draft(), "draft"))
    assert draft.verified and draft.status == "success", draft.reasons
    assert receipt_environment(world, draft.receipt_id) == "simulator"
    post = _posts(world)[0]
    assert post["status"] == "draft" and post["html"].startswith("<p>Hello")
    marker = [tag for tag in post["tags"] if tag["name"].startswith("#gluons-")]
    assert len(marker) == 1 and marker[0]["visibility"] == "internal"
    published = approve_and_run(world, request(world, automation_id, connection_id, ghost.PUBLISH, _publish(post), "pub"))
    assert published.verified and published.status == "success", published.reasons
    assert post["status"] == "published" and post["email"] is None and len(_puts(world)) == 1


def test_an_approved_email_goes_to_the_named_newsletter_and_segment(world):
    connection_id, automation_id = _setup(world)
    ghost.seed_newsletter(world.tenant_id, "weekly", members=55)
    post = _make_draft(world, connection_id, automation_id)
    sent = approve_and_run(world, request(world, automation_id, connection_id, ghost.PUBLISH,
                                          _publish(post, send_email=True, newsletter_slug="weekly",
                                                   email_segment="status:-free"), "email"))
    assert sent.verified and sent.status == "success", sent.reasons
    assert post["newsletter"]["slug"] == "weekly" and post["email"]["recipient_filter"] == "status:-free"


def test_email_and_newsletter_must_be_named_together():
    with pytest.raises(ValidationError):
        ghost.PublishPost(post_id="0" * 24, title="T", send_email=True)
    with pytest.raises(ValidationError):
        ghost.PublishPost(post_id="0" * 24, title="T", newsletter_slug="weekly")
    with pytest.raises(ValidationError):
        ghost.DraftPost(title="T", html="<p>x</p>", tags=["#sneaky-internal"])


def test_shadow_publish_reads_the_draft_and_changes_nothing(world):
    connection_id, automation_id = _setup(world)
    post = _make_draft(world, connection_id, automation_id)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, ghost.PUBLISH, _publish(post), "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["post"]["problems"] == [] and preview.preview["email"] is None
    assert _puts(world) == [] and post["status"] == "draft"


def test_a_changed_title_or_a_published_post_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    post = _make_draft(world, connection_id, automation_id)
    approved_title = post["title"]
    post["title"] = "Edited after review"
    changed = approve_and_run(world, request(world, automation_id, connection_id, ghost.PUBLISH,
                                             {"post_id": post["id"], "title": approved_title}, "changed"))
    assert changed.status == "failed" and "title_changed" in changed.warnings[0]
    post["status"] = "published"
    again = approve_and_run(world, request(world, automation_id, connection_id, ghost.PUBLISH, _publish(post), "again"))
    assert again.status == "failed" and "post_not_draft" in again.warnings[0]
    assert _puts(world) == []


def test_an_edit_in_ghost_between_check_and_publish_is_refused_by_ghost(world):
    connection_id, automation_id = _setup(world)
    post = _make_draft(world, connection_id, automation_id)
    original = ghost.PublishPostConnector._check

    def edited_meanwhile(self, ctx, payload):
        check = original(self, ctx, payload)
        post["updated_at"] = "2026-12-11T09:00:00.000Z"  # someone saved the post in Ghost Admin
        return check

    ghost.PublishPostConnector._check = edited_meanwhile
    try:
        result = approve_and_run(world, request(world, automation_id, connection_id, ghost.PUBLISH, _publish(post), "race"))
    finally:
        ghost.PublishPostConnector._check = original
    assert result.status == "failed" and post["status"] == "draft"


def test_a_lost_create_response_is_recovered_by_the_marker_tag(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, ghost.DRAFT, _draft(), "lost")
    simulator.inject_fault("ghost", world.tenant_id, "POST", r"/ghost/api/admin/posts/", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_posts(world)) == 1


def test_a_lost_publish_response_is_read_back_and_never_resent(world):
    connection_id, automation_id = _setup(world)
    post = _make_draft(world, connection_id, automation_id)
    action = request(world, automation_id, connection_id, ghost.PUBLISH, _publish(post), "lost-pub")
    simulator.inject_fault("ghost", world.tenant_id, "PUT", r"/ghost/api/admin/posts/.+", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_puts(world)) == 1


def test_production_signs_a_short_admin_jwt_for_the_stored_site():
    """Provider double, not Ghost: checks the request Gluons would send in production."""
    seen: list[httpx.Request] = []
    key_id, secret = "a" * 24, "b" * 64

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"posts": [{"id": "c" * 24, "title": "T", "status": "draft",
                                                     "updated_at": "2026-12-11T00:00:00.000Z"}]})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="ghost", environment="production",
                           external_account_id=None, metadata={"admin_url": "https://blog.example.com/"},
                           transport=httpx.MockTransport(double), credentials=lambda: {"admin_api_key": f"{key_id}:{secret}"})
    check = ghost.PublishPostConnector()._check(ctx, ghost.PublishPost(post_id="c" * 24, title="T"))
    assert check["problems"] == []
    sent = seen[0]
    assert sent.url.host == "blog.example.com" and sent.url.path == f"/ghost/api/admin/posts/{'c' * 24}/"
    assert sent.headers["accept-version"] == "v5.0"
    token = sent.headers["authorization"].removeprefix("Ghost ")
    assert jwt.get_unverified_header(token)["kid"] == key_id
    claims = jwt.decode(token, bytes.fromhex(secret), algorithms=["HS256"], audience="/admin/")
    assert claims["exp"] - claims["iat"] <= 300


def test_a_production_site_url_must_be_plain_https():
    for bad in ("http://blog.example.com", "https://blog.example.com/?x=1", "https://user@blog.example.com"):
        ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="ghost", environment="production",
                               external_account_id=None, metadata={"admin_url": bad},
                               credentials=lambda: {"admin_api_key": "a" * 24 + ":" + "b" * 64})
        with pytest.raises(ProviderError):
            ghost._origin(ctx)
