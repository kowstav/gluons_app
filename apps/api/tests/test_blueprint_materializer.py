"""Stage 2: one transaction turns a finished discovery into a plan, a scoped setup and paused automations."""
from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from gluons import discovery_sessions, setup_sessions
from gluons.api.app import create_app
from gluons.archetypes import materializer
from gluons.archetypes.catalog import get_catalog
from gluons.core import GluonsError
from gluons.db.models import Automation, DiscoverySession, Job, LaunchPlan, Organization, Run
from gluons.db.session import system_tx, tenant_tx
from gluons.runtime import lifecycle, worker
from test_api_foundation import signed_in_org
from test_discovery_sessions import CLOTHING, FASHION_EXPLORE, clothing_ready, walk
from test_mcp_tools_contract import error_code, payload, session
from test_mcp_tools_contract import mcp_url as mcp_url


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _counts(world):
    with tenant_tx(world.tenant_id, world.user_id) as db:
        org = db.get(Organization, world.tenant_id)
        return (db.scalar(select(func.count()).select_from(LaunchPlan)), db.scalar(select(func.count()).select_from(Automation)),
                len(org.setup_sessions))


def test_materializing_creates_plan_setup_and_paused_automations_in_one_step(owner, world):
    state = clothing_ready(owner)
    result = materializer.materialize(owner, state["discovery_session_id"])
    archetype = get_catalog().get("clothing_streetwear_brand")
    assert result["archetype_id"] == archetype.id and result["stage"] == "BLUEPRINT_MATERIALIZED"
    with tenant_tx(world.tenant_id, world.user_id) as db:
        plan = db.get(LaunchPlan, result["launch_plan_id"])
        assert plan.archetype_id == archetype.id and plan.discovery_session_id == state["discovery_session_id"]
        assert plan.country == "US" and plan.fulfillment_model == "inventory" and float(plan.budget_usd) == 5000
        roadmap = [m.id for _, _, phase in archetype.thirty_day_roadmap.phases() for m in phase]
        assert [item["id"] for item in plan.checklist] == roadmap
        assert {item["status"] for item in plan.checklist} == {"pending"}
        guardrails = plan.state["guardrails"]
        # Answers tighten guardrails (4 launch designs) but never loosen them; the sample gate stays on.
        assert guardrails["max_launch_skus"] == 4 and guardrails["moq_sample_required"] is True
        assert guardrails["reserve_buffer_pct"] == 25
        assert plan.state["providers"]["receive_payments"]["primary"] == "stripe"
        assert plan.state["providers"]["receive_payments"]["source"] == "owner_answer"
        assert plan.state["providers"]["email_and_messages"]["primary"] == "klaviyo"
        assert [w["callout_id"] for w in plan.state["acknowledged_warnings"]] == ["preorder_reserve"]
        assert plan.state["evidence"]["measured"] is False
        automations = db.execute(select(Automation).where(Automation.id.in_(plan.state["automation_ids"]))).scalars().all()
        assert sorted(a.skill_id for a in automations) == sorted(archetype.skill_bundle)
        assert {a.status for a in automations} == {"ready"}
        assert {a.trigger["initial_state"] for a in automations} == {"paused_pending_owner_approval"}
        assert all(a.current_policy_id is None for a in automations)
        # Business rules read these server-side guardrails; a run's input can never supply its own.
        assert all(a.config["guardrails"] == guardrails for a in automations)
        assert db.scalar(select(func.count()).select_from(Run)) == 0
        row = db.get(DiscoverySession, state["discovery_session_id"])
        assert row.status == "materialized" and row.launch_plan_id == plan.id
    setup = setup_sessions.get(owner, result["setup_session_id"])
    assert setup["intent"] == "business_launch" and setup["launch_plan_id"] == result["launch_plan_id"]
    assert setup["setup_areas"] == list(archetype.required_setup_areas)
    assert setup["required_providers"]["web_and_storefront"] == "shopify"
    connections = {item["area"]: item for item in result["next_required_connections"]}
    assert list(connections) == list(archetype.required_setup_areas)
    assert connections["receive_payments"]["provider"] == "stripe" and connections["receive_payments"]["status"] == "not_connected"
    assert connections["web_and_storefront"]["kind"] == "native"
    assert result["owner_web_setup_urls"]["blueprint"].endswith(f"/blueprint/{result['launch_plan_id']}")
    assert result["owner_web_setup_urls"]["setup"].endswith(f"/setup?session={result['setup_session_id']}")
    dry_run = result["first_executable_dry_run"]
    assert dry_run["mode"] == "shadow" and dry_run["tool"] == "start_trial" and dry_run["environment"] == "simulator"
    assert dry_run["skill_id"] == archetype.skill_bundle[0]
    assert {a["activation_state"] for a in result["automations"]} == {"paused_pending_owner_approval"}
    assert "authorizes nothing" in result["notice"]
    # The plan cannot be pushed through the commerce launch state machine by mistake.
    from gluons import launch
    with pytest.raises(GluonsError, match="business blueprint"):
        launch.start(owner, result["launch_plan_id"], 1)


def test_materializing_twice_returns_the_same_blueprint(owner, world):
    state = clothing_ready(owner)
    first = materializer.materialize(owner, state["discovery_session_id"])
    counts = _counts(world)
    second = materializer.materialize(owner, state["discovery_session_id"])
    assert second["launch_plan_id"] == first["launch_plan_id"] and second["setup_session_id"] == first["setup_session_id"]
    assert [a["id"] for a in second["automations"]] == [a["id"] for a in first["automations"]]
    assert _counts(world) == counts


def test_a_failure_part_way_leaves_nothing_behind(owner, world, monkeypatch):
    state = clothing_ready(owner)
    before = _counts(world)
    real = lifecycle.create_in_session
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise GluonsError("INTERNAL", "simulated failure", status=500)
        return real(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "create_in_session", flaky)
    with pytest.raises(GluonsError, match="simulated failure"):
        materializer.materialize(owner, state["discovery_session_id"])
    assert _counts(world) == before
    assert discovery_sessions.get_state(owner, state["discovery_session_id"])["status"] == "ready_to_materialize"
    monkeypatch.setattr(lifecycle, "create_in_session", real)
    assert materializer.materialize(owner, state["discovery_session_id"])["launch_plan_id"]


def test_an_unfinished_discovery_cannot_be_materialized(owner):
    state = discovery_sessions.start(owner)
    with pytest.raises(GluonsError) as caught:
        materializer.materialize(owner, state["discovery_session_id"])
    assert caught.value.code == "DISCOVERY_INCOMPLETE" and caught.value.details["question"]["id"] == "q_primary_intent"


def test_paused_automations_are_never_scheduled(owner, world):
    state = discovery_sessions.start(owner, archetype_id="local_home_service")
    state, _ = walk(owner, state, {
        "q_tax_country": "US", "q_country_and_market": "domestic", "q_trade_category": "cleaning", "q_service_radius_km": 20,
        "q_booking_deposit_pct": 10, "q_dispatch_mode": "solo", "q_messaging_channel": "whatsapp_business",
        "q_payment_processor": "stripe", "q_review_prompt": True}, {"q_booking_deposit_pct": ["low_deposit"]})
    result = materializer.materialize(owner, state["discovery_session_id"])
    scheduled = [a for a in result["automations"] if a["trigger"]["kind"] == "interval"]
    assert scheduled and scheduled[0]["trigger"]["seconds"] >= 900
    # A 10% answer cannot lower the archetype's 20% deposit floor.
    assert result["guardrails"]["deposit_pct_min"] == 20
    worker.scheduler_tick()
    with system_tx() as db:
        queued = db.execute(select(Job).where(Job.tenant_id == world.tenant_id)).scalars().all()
    assert queued == []


def test_guardrail_merge_tightens_but_never_loosens():
    archetype = get_catalog().get("dropshipping_branded")
    base = archetype.domain_constraints
    merged = materializer.merge_guardrails(archetype, {"min_net_margin_pct": 5, "max_supplier_cost_drift_pct": 50,
                                                       "inventory_safety_buffer": 40})
    assert merged["min_net_margin_pct"] == base.min_net_margin_pct
    assert merged["max_supplier_cost_drift_pct"] == base.max_supplier_cost_drift_pct
    assert merged["inventory_safety_buffer"] == 40
    clothing = get_catalog().get("clothing_streetwear_brand")
    assert materializer.merge_guardrails(clothing, {"moq_sample_required": False})["moq_sample_required"] is True


def test_india_owner_gets_regional_providers_and_paperwork(owner):
    state = discovery_sessions.start(owner)
    answers = {**FASHION_EXPLORE, "q_tax_country": "IN", "q_country_and_market": "both", **CLOTHING,
               "q_payment_processor": "razorpay"}
    state, _ = walk(owner, state, answers, {"q_launch_strategy": ["preorder_reserve"]})
    result = materializer.materialize(owner, state["discovery_session_id"])
    with tenant_tx(owner.tenant_id, owner.user_id) as db:
        plan = db.get(LaunchPlan, result["launch_plan_id"])
        assert plan.country == "IN"
        assert plan.state["providers"]["receive_payments"]["primary"] == "razorpay"
        advisory = plan.state["india_global_advisory"]
        assert advisory["basis"] == "general_guidance_not_tax_advice"
        assert any("LUT" in item for item in advisory["obligations"])


def test_http_discovery_flow_with_out_of_order_refusal(world):
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    started = client.post("/v1/discovery/sessions", json={"archetype_id": "paid_newsletter_media"},
                          headers={**headers, "Idempotency-Key": "discovery-start-1"})
    assert started.status_code == 201, started.text
    state = started.json()
    replay = client.post("/v1/discovery/sessions", json={"archetype_id": "paid_newsletter_media"},
                         headers={**headers, "Idempotency-Key": "discovery-start-1"})
    assert replay.json()["discovery_session_id"] == state["discovery_session_id"]
    url = f"/v1/discovery/sessions/{state['discovery_session_id']}"
    wrong = client.post(f"{url}/answers", json={"question_id": "q_cadence", "value": "weekly", "expected_version": state["version"]},
                        headers=headers)
    assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "QUESTION_OUT_OF_ORDER"
    assert wrong.json()["error"]["details"]["question"]["id"] == "q_tax_country"
    answers = {"q_tax_country": "GB", "q_country_and_market": "us_eu_global", "q_publishing_engine": "ghost",
               "q_monetization": "hybrid", "q_cross_sell": "none", "q_cadence": "weekly", "q_editorial_approval": True}
    while state["question"]:
        response = client.post(f"{url}/answers", json={"question_id": state["question"]["id"],
                                                        "value": answers[state["question"]["id"]],
                                                        "expected_version": state["version"]}, headers=headers)
        assert response.status_code == 200, response.text
        state = response.json()
    assert state["status"] == "ready_to_materialize"
    assert client.get("/v1/discovery/sessions", headers=headers).json()["sessions"][0]["discovery_session_id"] == state["discovery_session_id"]
    made = client.post(f"{url}/materialize", headers={**headers, "Idempotency-Key": "discovery-materialize-1"})
    assert made.status_code == 200, made.text
    body = made.json()
    providers = {item["area"]: item["provider"] for item in body["next_required_connections"]}
    assert providers["email_and_messages"] == "ghost"
    assert client.get(url, headers=headers).json()["status"] == "materialized"
    assert TestClient(create_app()).get(url).status_code == 401


def test_assistants_follow_the_server_cursor_over_mcp(mcp_url, world):
    _, (started,) = session(mcp_url, world, ("start_business_discovery", {"idempotency_key": "mcp-discovery-1",
                                                                          "archetype_id": "micro_saas_subscription"}))
    state = payload(started)
    sid = state["discovery_session_id"]
    assert state["question"]["id"] == "q_tax_country"
    _, (wrong,) = session(mcp_url, world, ("answer_business_discovery", {
        "discovery_session_id": sid, "question_id": "q_billing_layer", "answer": "paddle", "expected_version": state["version"]}))
    assert error_code(wrong) == "QUESTION_OUT_OF_ORDER"
    answers = {"q_tax_country": "DE", "q_country_and_market": "us_eu_global", "q_pricing_tiers": "single_plan",
               "q_billing_layer": "paddle", "q_activation_metric": "creates the first project", "q_ttv_minutes": 4,
               "q_dunning_policy": "grace_7_then_downgrade", "q_cancel_flow": True}
    while state["question"]:
        _, (answered,) = session(mcp_url, world, ("answer_business_discovery", {
            "discovery_session_id": sid, "question_id": state["question"]["id"], "answer": answers[state["question"]["id"]],
            "expected_version": state["version"]}))
        state = payload(answered)
    assert state["status"] == "ready_to_materialize"
    listed, (current, made, again) = session(
        mcp_url, world, ("get_business_discovery_state", {}),
        ("materialize_business_blueprint", {"discovery_session_id": sid, "idempotency_key": "mcp-materialize-1"}),
        ("materialize_business_blueprint", {"discovery_session_id": sid, "idempotency_key": "mcp-materialize-1"}))
    tools = {tool.name: tool for tool in listed.tools}
    assert tools["get_business_discovery_state"].annotations.read_only_hint is True
    assert tools["answer_business_discovery"].annotations.read_only_hint is False
    assert tools["materialize_business_blueprint"].annotations.read_only_hint is False
    assert payload(current)["discovery"]["discovery_session_id"] == sid
    result = payload(made)
    assert payload(again)["launch_plan_id"] == result["launch_plan_id"]
    assert result["owner_web_setup_urls"]["blueprint"].startswith("http")
    assert {item["provider"] for item in result["next_required_connections"]} >= {"paddle"}
    _, (denied,) = session(mcp_url, world, ("start_business_discovery", {"idempotency_key": "mcp-discovery-2"}),
                           scopes="gluons.read")
    assert error_code(denied) == "FORBIDDEN"


def test_guardrails_cannot_be_set_on_an_automation_directly(owner, world):
    """Only the blueprint's one-way merge writes guardrails, so no owner, assistant or event can loosen them later."""
    state = clothing_ready(owner)
    result = materializer.materialize(owner, state["discovery_session_id"])
    automation = lifecycle.get(owner, result["automations"][0]["id"])
    with pytest.raises(GluonsError) as caught:
        lifecycle.configure(owner, automation["id"], {"guardrails": {"min_net_margin_pct": 0}}, automation["version"])
    assert caught.value.code == "VALIDATION_FAILED"
    with pytest.raises(GluonsError) as caught:
        lifecycle.create(owner, skill_id="property_maintenance", config={"guardrails": {}})
    assert caught.value.code == "VALIDATION_FAILED"
    assert lifecycle.get(owner, automation["id"])["config"]["guardrails"]["moq_sample_required"] is True
