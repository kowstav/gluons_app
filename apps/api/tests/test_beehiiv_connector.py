"""beehiiv drafts and publishing through the real gateway against the offline simulator.

Simulator evidence only: no beehiiv account, key or network call is involved. The simulator answers
beehiiv's documented post paths, shapes and status rules, so these tests prove connector, gateway
and readback behaviour, not that beehiiv accepted or emailed anything.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx

from gluons import gateway
from gluons.actions import ConnectorContext
from gluons.connectors import beehiiv
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [beehiiv.DRAFT, beehiiv.PUBLISH]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "beehiiv")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _draft(publication_id: str, title: str = "Weekly drop", **extra) -> dict:
    return {"publication_id": publication_id, "title": title, "subtitle": "What is new", "body_html": "<p>Hello</p>",
            "content_tags": ["drops"], **extra}


def _post(world, post_id: str) -> dict:
    return simulator.state("beehiiv", world.tenant_id).objects[f"post:{post_id}"]


def _posts(world) -> list[dict]:
    return [row for key, row in simulator.state("beehiiv", world.tenant_id).objects.items() if key.startswith("post:")]


def _patches(world) -> list[str]:
    return [path for method, path in simulator.state("beehiiv", world.tenant_id).requests if method == "PATCH"]


def _make_draft(world, connection_id: str, automation_id: str, publication_id: str, key: str = "draft-1") -> str:
    result = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id), key))
    assert result.verified and result.status == "success", result.reasons
    return _posts(world)[-1]["id"]


def test_the_catalog_reports_beehiiv_actions_and_simulator_but_no_live_connection():
    view = catalog.get("beehiiv").view()
    assert view["connector_available"] and view["simulator_available"] and view["live_connection"] is False
    assert accounts.simulator_scopes("beehiiv") == ["posts:read", "posts:write", "subscriptions:read"]


def test_a_draft_is_saved_unsent_then_published_under_its_own_approval(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    draft = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id), "d"))
    assert draft.verified and draft.status == "success", draft.reasons
    assert receipt_environment(world, draft.receipt_id) == "simulator"
    post_id = _posts(world)[0]["id"]
    assert _post(world, post_id)["status"] == "draft" and "_sent" not in _post(world, post_id)
    published = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.PUBLISH,
                                               {"publication_id": publication_id, "post_id": post_id,
                                                "title": "Weekly drop"}, "publish"))
    assert published.verified and published.status == "success", published.reasons
    assert _post(world, post_id)["status"] == "confirmed" and _post(world, post_id)["_sent"] == 120
    assert len(_patches(world)) == 1


def test_shadow_publish_reads_the_draft_and_changes_nothing(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    post_id = _make_draft(world, connection_id, automation_id, publication_id)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, beehiiv.PUBLISH,
                                              {"publication_id": publication_id, "post_id": post_id, "title": "Weekly drop"},
                                              "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["post"]["problems"] == []
    assert _patches(world) == [] and _post(world, post_id)["status"] == "draft"


def test_a_changed_title_or_an_already_published_post_is_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    post_id = _make_draft(world, connection_id, automation_id, publication_id)
    _post(world, post_id)["title"] = "Edited after review"
    changed = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.PUBLISH,
                                             {"publication_id": publication_id, "post_id": post_id, "title": "Weekly drop"},
                                             "changed"))
    assert changed.status == "failed" and "title_changed" in changed.warnings[0]
    _post(world, post_id)["status"] = "confirmed"
    again = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.PUBLISH,
                                           {"publication_id": publication_id, "post_id": post_id,
                                            "title": "Edited after review"}, "again"))
    assert again.status == "failed" and "post_not_draft" in again.warnings[0]
    assert _patches(world) == []


def test_a_scheduled_publish_is_read_back_at_its_time(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    post_id = _make_draft(world, connection_id, automation_id, publication_id)
    when = (datetime.now(UTC) + timedelta(days=2)).replace(microsecond=0)
    scheduled = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.PUBLISH,
                                               {"publication_id": publication_id, "post_id": post_id, "title": "Weekly drop",
                                                "scheduled_at": when.isoformat()}, "scheduled"))
    assert scheduled.verified and scheduled.status == "success", scheduled.reasons
    assert _post(world, post_id)["publish_date"] == int(when.timestamp()) and "_sent" not in _post(world, post_id)


def test_readback_waits_while_beehiiv_builds_the_post(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id, slow=True)
    action = request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id), "slow")
    pending = approve_and_run(world, action)
    assert pending.status == "retry" and "VERIFICATION_PENDING" in pending.reasons
    assert beehiiv.finish_building(world.tenant_id) == 1
    done = gateway.execute(action)
    assert done.verified and done.status == "success", done.reasons
    assert len(posted("beehiiv", world.tenant_id, f"/v2/publications/{publication_id}/posts")) == 1


def test_a_lost_create_response_adopts_the_one_matching_recent_draft(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    action = request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id), "lost")
    simulator.inject_fault("beehiiv", world.tenant_id, "POST", r"/v2/publications/.+/posts", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_posts(world)) == 1


def test_a_lost_create_response_with_two_lookalike_drafts_stops_for_the_owner(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id)
    _make_draft(world, connection_id, automation_id, publication_id, key="first")
    action = request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id, reference="second"), "lost-2")
    simulator.inject_fault("beehiiv", world.tenant_id, "POST", r"/v2/publications/.+/posts", 0)
    assert approve_and_run(world, action).status == "retry"
    stuck = gateway.execute(action)
    assert stuck.status == "retry" and not stuck.verified
    assert len(_posts(world)) == 2


def test_a_publication_below_the_pro_plan_is_refused_by_beehiiv(world):
    connection_id, automation_id = _setup(world)
    publication_id = beehiiv.seed_publication(world.tenant_id, plan="launch")
    refused = approve_and_run(world, request(world, automation_id, connection_id, beehiiv.DRAFT, _draft(publication_id), "plan"))
    assert refused.status == "waiting_external" and _posts(world) == []


def test_a_production_key_reaches_beehiiv_as_bearer():
    """Provider double, not beehiiv: checks the request Gluons would send in production."""
    seen: list[httpx.Request] = []

    def double(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"data": {"id": "post_1", "status": "draft", "title": "T"}})

    ctx = ConnectorContext(tenant_id="org_double", connection_id=None, provider="beehiiv", environment="production",
                           external_account_id=None, metadata={}, transport=httpx.MockTransport(double),
                           credentials=lambda: {"api_key": "bh-key-" + "0" * 20})
    check = beehiiv.PublishPostConnector()._check(ctx, beehiiv.PublishPost(publication_id="pub_1", post_id="post_1", title="T"))
    assert check["problems"] == []
    assert seen[0].url.host == "api.beehiiv.com" and seen[0].url.path == "/v2/publications/pub_1/posts/post_1"
    assert seen[0].headers["authorization"] == "Bearer bh-key-" + "0" * 20
