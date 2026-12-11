"""Discovery end to end under stress: edits, stale and parallel clients, expiry, other businesses and other chats."""
from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from gluons import discovery_sessions
from gluons.api.app import create_app
from gluons.archetypes import materializer
from gluons.authz import Role
from gluons.core import GluonsError
from gluons.db.models import AuditEvent, Automation, DiscoverySession, LaunchPlan
from gluons.db.session import tenant_tx
from helpers import World, add_member, make_user
from test_api_foundation import signed_in_org
from test_discovery_sessions import CLOTHING, FASHION_EXPLORE, clothing_ready, walk
from test_mcp_tools_contract import error_code, payload, session
from test_mcp_tools_contract import mcp_url as mcp_url

PROFILE = {k: v for k, v in FASHION_EXPLORE.items() if k != "q_select_archetype"}


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _expire(world, discovery_id: str) -> None:
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.execute(update(DiscoverySession).where(DiscoverySession.id == discovery_id)
                   .values(expires_at=text("now() - interval '1 minute'")))


def _refused(call, status: int, code: str | None = None) -> GluonsError:
    with pytest.raises(GluonsError) as caught:
        call()
    assert caught.value.status == status, caught.value
    if code:
        assert caught.value.code == code
    return caught.value


# --- Changing an earlier answer ---------------------------------------------------------------


def test_changing_an_answer_clears_it_and_everything_after_then_asks_again(owner, world):
    state = discovery_sessions.start(owner)
    state, _ = walk(owner, state, {**FASHION_EXPLORE, **CLOTHING}, {"q_launch_strategy": ["preorder_reserve"]})
    assert state["status"] == "ready_to_materialize"
    assert [w["callout_id"] for w in state["warnings_acknowledged"]] == ["preorder_reserve"]
    total = len(state["answers"])

    state = discovery_sessions.revise(owner, state["discovery_session_id"], question_id="q_launch_strategy",
                                      expected_version=state["version"])
    assert state["status"] == "in_progress" and state["question"]["id"] == "q_launch_strategy"
    assert [a["question_id"] for a in state["answers"]][-1] == "q_capsule_sku_count"
    assert len(state["answers"]) == total - 9
    # The acknowledgement belonged to the cleared answer, so it is gone too.
    assert state["warnings_acknowledged"] == []
    assert state["archetype_id"] == "clothing_streetwear_brand" and state["stage"] == "archetype_deep_dive"

    # A different answer takes a different branch: an in-stock drop never asks about a cash bridge.
    state, asked = walk(owner, state, {**CLOTHING, "q_launch_strategy": "in_stock_drop"})
    assert state["status"] == "ready_to_materialize" and "q_bridge_capital" not in asked
    with tenant_tx(world.tenant_id, world.user_id) as db:
        events = db.scalars(select(AuditEvent.event_type).where(AuditEvent.resource_id == state["discovery_session_id"])).all()
    assert "discovery.revised" in events


def test_changing_a_profile_answer_ranks_the_businesses_again(owner):
    state = discovery_sessions.start(owner)
    state, _ = walk(owner, state, {**FASHION_EXPLORE, **CLOTHING}, {"q_launch_strategy": ["preorder_reserve"]})
    before = [r["archetype_id"] for r in discovery_sessions.get_state(owner, state["discovery_session_id"])
              ["recommendations"]["recommendations"]]

    state = discovery_sessions.revise(owner, state["discovery_session_id"], question_id="q_business_model_preference",
                                      expected_version=state["version"])
    # Back in Stage 0: no business type is chosen and the old ranking is not offered.
    assert state["stage"] == "discovery" and state["archetype_id"] is None and "recommendations" not in state
    assert state["question"]["id"] == "q_business_model_preference"
    state, _ = walk(owner, state, {**PROFILE, "q_business_model_preference": "digital_knowledge"})
    assert state["question"]["id"] == "q_select_archetype"
    after = [r["archetype_id"] for r in state["recommendations"]["recommendations"]]
    assert after != before
    assert [c["id"] for c in state["question"]["choices"]] == [*after, "choose_other"]


def test_changes_are_refused_when_they_cannot_apply(owner, world):
    known = discovery_sessions.start(owner, archetype_id="paid_newsletter_media")
    # Answers prefilled from the chosen business type need a new discovery instead.
    _refused(lambda: discovery_sessions.revise(owner, known["discovery_session_id"], question_id="q_known_archetype",
                                               expected_version=known["version"]), 409)
    _refused(lambda: discovery_sessions.revise(owner, known["discovery_session_id"], question_id="q_cadence",
                                               expected_version=known["version"]), 422)
    _refused(lambda: discovery_sessions.revise(owner, known["discovery_session_id"], question_id="q_primary_intent",
                                               expected_version=known["version"] + 1), 409)

    ready = clothing_ready(owner)
    materializer.materialize(owner, ready["discovery_session_id"])
    done = discovery_sessions.get_state(owner, ready["discovery_session_id"])
    _refused(lambda: discovery_sessions.revise(owner, ready["discovery_session_id"], question_id="q_storefront",
                                               expected_version=done["version"]), 409)

    stale = discovery_sessions.start(owner)
    stale = discovery_sessions.answer(owner, stale["discovery_session_id"], question_id="q_primary_intent", value="explore",
                                      expected_version=stale["version"])
    _expire(world, stale["discovery_session_id"])
    _refused(lambda: discovery_sessions.revise(owner, stale["discovery_session_id"], question_id="q_primary_intent",
                                               expected_version=stale["version"]), 409)


# --- Superseded and parallel clients -----------------------------------------------------------


def test_a_superseded_answer_is_refused_and_the_current_question_survives(owner):
    state = discovery_sessions.start(owner)
    first = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent", value="explore",
                                      expected_version=state["version"])
    # A second window still showing the first question tries to answer it again.
    caught = _refused(lambda: discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent",
                                                        value="known_idea", expected_version=state["version"]),
                      409, "QUESTION_OUT_OF_ORDER")
    assert caught.details["expected_question_id"] == "q_tax_country"
    # The right question with a stale version is refused as well.
    _refused(lambda: discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_tax_country",
                                               value="US", expected_version=state["version"]), 409)
    current = discovery_sessions.get_state(owner, state["discovery_session_id"])
    assert current["version"] == first["version"] and [a["value"] for a in current["answers"]] == ["explore"]


def test_two_clients_answering_at_once_save_exactly_one_answer(owner):
    state = discovery_sessions.start(owner)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def submit(value: str) -> None:
        barrier.wait()
        try:
            discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent", value=value,
                                      expected_version=state["version"])
            outcomes.append("saved")
        except GluonsError as exc:
            outcomes.append(f"refused:{exc.status}")

    threads = [threading.Thread(target=submit, args=(value,)) for value in ("explore", "known_idea")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["refused:409", "saved"]
    current = discovery_sessions.get_state(owner, state["discovery_session_id"])
    assert len(current["answers"]) == 1 and current["version"] == state["version"] + 1


def test_parallel_materialization_creates_one_plan(owner, world):
    state = clothing_ready(owner)
    barrier = threading.Barrier(2)
    plans: list[str] = []
    failures: list[Exception] = []

    def make() -> None:
        barrier.wait()
        try:
            plans.append(materializer.materialize(owner, state["discovery_session_id"])["launch_plan_id"])
        except Exception as exc:  # noqa: BLE001 - recorded and asserted below
            failures.append(exc)

    threads = [threading.Thread(target=make) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures and len(plans) == 2 and plans[0] == plans[1]
    with tenant_tx(world.tenant_id, world.user_id) as db:
        assert db.scalar(select(func.count()).select_from(LaunchPlan)) == 1
        bundle = db.get(LaunchPlan, plans[0]).state["skill_bundle"]
        assert db.scalar(select(func.count()).select_from(Automation)) == len(bundle)


# --- Expiry, ownership and isolation ------------------------------------------------------------


def test_an_expired_discovery_refuses_answers_and_materialization(owner, world):
    state = discovery_sessions.start(owner)
    _expire(world, state["discovery_session_id"])
    assert discovery_sessions.get_state(owner, state["discovery_session_id"])["status"] == "expired"
    assert discovery_sessions.get_state(owner, state["discovery_session_id"])["next_step"]["tool"] == "start_business_discovery"
    _refused(lambda: discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent",
                                               value="explore", expected_version=state["version"]), 409)

    ready = clothing_ready(owner)
    _expire(world, ready["discovery_session_id"])
    _refused(lambda: materializer.materialize(owner, ready["discovery_session_id"]), 409)
    with tenant_tx(world.tenant_id, world.user_id) as db:
        assert db.scalar(select(func.count()).select_from(LaunchPlan)) == 0


def test_only_the_owner_materializes_and_other_businesses_see_nothing(owner, world):
    state = clothing_ready(owner)
    admin_id, _ = make_user()
    admin = replace(add_member(world.tenant_id, admin_id, Role.ADMIN.value), session_id="admin-browser")
    _refused(lambda: materializer.materialize(admin, state["discovery_session_id"]), 403)
    _refused(lambda: discovery_sessions.revise(admin, state["discovery_session_id"], question_id="q_storefront",
                                               expected_version=state["version"]), 403)

    other = World.create("Other Fictional Business")
    other_owner = replace(other.owner, session_id="other-browser")
    for call in (lambda: discovery_sessions.get_state(other_owner, state["discovery_session_id"]),
                 lambda: discovery_sessions.revise(other_owner, state["discovery_session_id"], question_id="q_storefront",
                                                   expected_version=state["version"]),
                 lambda: materializer.materialize(other_owner, state["discovery_session_id"])):
        _refused(call, 404)
    assert discovery_sessions.list_sessions(other_owner) == []
    assert discovery_sessions.get_state(owner, state["discovery_session_id"])["status"] == "ready_to_materialize"


# --- Other clients -----------------------------------------------------------------------------


def test_a_discovery_started_on_the_web_resumes_in_another_chat(owner, world, mcp_url):
    state = discovery_sessions.start(owner)
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent", value="explore",
                                      expected_version=state["version"])
    _, (current,) = session(mcp_url, world, ("get_business_discovery_state", {}))
    resumed = payload(current)["discovery"]
    assert resumed["discovery_session_id"] == state["discovery_session_id"]
    assert resumed["question"]["id"] == "q_tax_country" and resumed["version"] == state["version"]
    # A second chat changes an answer; the web sees the server's cursor, not its own stale copy.
    _, (revised,) = session(mcp_url, world, ("revise_business_discovery_answer", {
        "discovery_session_id": state["discovery_session_id"], "question_id": "q_primary_intent",
        "expected_version": state["version"]}))
    assert payload(revised)["question"]["id"] == "q_primary_intent"
    _refused(lambda: discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_tax_country",
                                               value="US", expected_version=state["version"]), 409, "QUESTION_OUT_OF_ORDER")
    _, (denied,) = session(mcp_url, world, ("revise_business_discovery_answer", {
        "discovery_session_id": state["discovery_session_id"], "question_id": "q_primary_intent",
        "expected_version": state["version"] + 1}), scopes="gluons.read")
    assert error_code(denied) == "FORBIDDEN"


def test_http_revise_and_materialize_retry_return_the_same_plan(world):
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    state = client.post("/v1/discovery/sessions", json={"archetype_id": "paid_newsletter_media"},
                        headers={**headers, "Idempotency-Key": "verify-start-1"}).json()
    url = f"/v1/discovery/sessions/{state['discovery_session_id']}"
    answers = {"q_tax_country": "GB", "q_country_and_market": "us_eu_global", "q_publishing_engine": "ghost",
               "q_monetization": "hybrid", "q_cross_sell": "none", "q_cadence": "weekly", "q_editorial_approval": True}
    while state["question"]:
        state = client.post(f"{url}/answers", json={"question_id": state["question"]["id"], "expected_version": state["version"],
                                                      "value": answers[state["question"]["id"]]}, headers=headers).json()
    revised = client.post(f"{url}/revise", json={"question_id": "q_cadence", "expected_version": state["version"]}, headers=headers)
    assert revised.status_code == 200, revised.text
    state = revised.json()
    assert state["question"]["id"] == "q_cadence" and state["status"] == "in_progress"
    unknown = client.post(f"{url}/revise", json={"question_id": "q_cadence", "expected_version": state["version"], "extra": 1},
                          headers=headers)
    assert unknown.status_code == 422
    while state["question"]:
        state = client.post(f"{url}/answers", json={"question_id": state["question"]["id"], "expected_version": state["version"],
                                                      "value": answers[state["question"]["id"]]}, headers=headers).json()
    first = client.post(f"{url}/materialize", headers={**headers, "Idempotency-Key": "verify-materialize-1"})
    retry = client.post(f"{url}/materialize", headers={**headers, "Idempotency-Key": "verify-materialize-1"})
    fresh_key = client.post(f"{url}/materialize", headers={**headers, "Idempotency-Key": "verify-materialize-2"})
    assert first.status_code == retry.status_code == fresh_key.status_code == 200
    plan = first.json()["launch_plan_id"]
    assert retry.json()["launch_plan_id"] == fresh_key.json()["launch_plan_id"] == plan
    # The blueprint's automations wait for the owner and its plan reads back over REST.
    blueprint = client.get(f"/v1/business-launch/plans/{plan}", headers=headers).json()
    assert blueprint["stage"] == "BLUEPRINT_MATERIALIZED" and blueprint["state"]["setup_session_id"]
    assert {a["activation_state"] for a in first.json()["automations"]} == {"paused_pending_owner_approval"}
    catalog = client.get("/v1/providers", headers=headers).json()
    assert {"id", "label", "description"} <= set(catalog["areas"][0])
    assert {area["id"] for area in catalog["areas"]} >= {"receive_payments", "courses_and_community", "marketplaces"}
