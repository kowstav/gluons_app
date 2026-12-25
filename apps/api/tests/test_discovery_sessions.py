"""Server-controlled discovery: chain validation, cursor order, branches, risk callouts and RLS."""
from __future__ import annotations

import shutil
from dataclasses import replace

import pytest
import yaml
from sqlalchemy import select, text, update

from gluons import data_export, deletion, discovery_sessions
from gluons.archetypes.catalog import get_catalog
from gluons.archetypes.catalog import load as load_archetypes
from gluons.authz import Role
from gluons.core import GluonsError
from gluons.db.models import DiscoverySession, Organization
from gluons.db.session import tenant_tx
from gluons.question_chains import CHAINS_DIR, ChainError, get_chains, load
from gluons.question_chains.loader import json_schema
from helpers import World, add_member, make_user

FASHION_EXPLORE = {
    "q_primary_intent": "explore", "q_tax_country": "us", "q_country_and_market": "domestic",
    "q_starting_capital": "1000_5000", "q_weekly_hours": "10_25", "q_strengths": ["design", "visual_craft"],
    "q_business_model_preference": "physical_goods", "q_customer_type": "b2c", "q_risk_and_ops_style": "bulk_inventory",
    "q_select_archetype": "clothing_streetwear_brand",
}
CLOTHING = {
    "q_capsule_sku_count": 4, "q_launch_strategy": "preorder_drop", "q_bridge_capital": True,
    "q_manufacturing_source": "cut_and_sew", "q_tech_pack_ready": True, "q_sample_gate": True,
    "q_returns_policy": "exchange_first", "q_storefront": "shopify", "q_payment_processor": "stripe",
    "q_retention_channel": "klaviyo",
}


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def walk(owner, state, answers, acknowledge=None):
    """Answers whatever the server asks, in the server's order, until it stops asking."""
    acknowledge = acknowledge or {}
    asked = []
    while state["status"] == "in_progress" and state["question"] is not None:
        question = state["question"]
        if question["id"] not in answers:
            break
        asked.append(question["id"])
        state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id=question["id"],
                                          value=answers[question["id"]], expected_version=state["version"],
                                          acknowledge=acknowledge.get(question["id"]))
        assert state["status"] != "acknowledgement_required", (question["id"], state.get("callouts"))
    return state, asked


def clothing_ready(owner):
    state = discovery_sessions.start(owner)
    state, _ = walk(owner, state, {**FASHION_EXPLORE, **CLOTHING}, {"q_launch_strategy": ["preorder_reserve"]})
    assert state["status"] == "ready_to_materialize"
    return state


# --- Chain catalog -------------------------------------------------------------------------


def test_fifteen_chains_load_and_every_archetype_has_one():
    chains = get_chains()
    assert len(chains) == 15
    assert chains.discovery.stage == "discovery"
    for archetype in get_catalog().all():
        chain = chains.get(archetype.question_chain_id)
        assert chain.stage == "archetype_deep_dive" and chain.chain_id == archetype.id
        assert 5 <= len(chain.questions) <= 12
    # Archetype chains may branch only on discovery answers given on every path.
    assert chains.shared_facts() == {"primary_intent": True, "country": True, "target_market": True}


def test_committed_chain_schema_matches_the_models():
    committed = yaml.safe_load((CHAINS_DIR / "schema.yaml").read_text(encoding="utf-8"))
    assert committed == json_schema(), "Regenerate packages/question_chains/schema.yaml"


def _broken(tmp_path, name, mutate):
    target = tmp_path / "chains"
    shutil.copytree(CHAINS_DIR, target)
    path = target / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return target


def _question(data, question_id):
    return next(q for q in data["questions"] if q["id"] == question_id)


@pytest.mark.parametrize(("chain", "mutate", "message"), [
    ("clothing_streetwear_brand", lambda d: _question(d, "q_storefront")["sets_plan_fields"].update(
        {"providers.web_and_storefront": "$answer"}) or _question(d, "q_storefront")["choices"].append(
        {"id": "wix", "label": "Wix"}), "'wix' is not a provider"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_retention_channel")["sets_plan_fields"].update(
        {"providers.receive_payments": "$answer"}), "is not a provider for receive_payments"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_capsule_sku_count").update(
        when={"field": "launch_strategy", "op": "eq", "value": "preorder_drop"}), "not an earlier non-text answer"),
    ("productized_service_agency", lambda d: _question(d, "q_price_usd").update(
        when={"field": "core_deliverable", "op": "eq", "value": "x"}), "not an earlier non-text answer"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_capsule_sku_count").update(max=900),
     "outside the guardrail's allowed range"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_capsule_sku_count").update(field="country"),
     "already a discovery answer"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_returns_policy")["sets_plan_fields"].update(
        {"guardrails.not_a_guardrail": 1}), "unknown guardrail"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_returns_policy")["sets_plan_fields"].update(
        {"profile.country": "US"}), "only discovery questions fill the discovery profile"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_returns_policy").update(dynamic_choices="archetypes"),
     "archetype chains use fixed choices"),
    ("clothing_streetwear_brand", lambda d: d.update(chain_id="ecommerce_d2c_brand"), "file name must match"),
    ("new_user_discovery", lambda d: [q.update(selects_archetype=False) for q in d["questions"] if q.get("selects_archetype")],
     "never selects an archetype"),
    ("clothing_streetwear_brand", lambda d: _question(d, "q_returns_policy")["sets_plan_fields"].update(
        {"plan.fulfillment_model": "teleport"}), "fulfillment model must be one of"),
])
def test_invalid_chains_are_refused(tmp_path, chain, mutate, message):
    with pytest.raises(ChainError) as caught:
        load(_broken(tmp_path, chain, mutate), archetypes=load_archetypes())
    assert message in str(caught.value)


def test_missing_archetype_chain_is_refused(tmp_path):
    target = tmp_path / "chains"
    shutil.copytree(CHAINS_DIR, target)
    (target / "subscription_box_curated.yaml").unlink()
    with pytest.raises(ChainError, match="archetype subscription_box_curated has no question chain"):
        load(target, archetypes=load_archetypes())


# --- Cursor --------------------------------------------------------------------------------


def test_explore_path_ranks_three_fits_then_enters_the_chosen_archetype_chain(owner):
    state = discovery_sessions.start(owner)
    assert state["question"]["id"] == "q_primary_intent" and state["stage"] == "discovery"
    assert [c["id"] for c in state["question"]["choices"]] == ["known_idea", "explore", "existing_business"]
    assert state["next_step"]["tool"] == "answer_business_discovery"
    state, asked = walk(owner, state, {k: v for k, v in FASHION_EXPLORE.items() if k != "q_select_archetype"})
    assert asked == ["q_primary_intent", "q_tax_country", "q_country_and_market", "q_starting_capital", "q_weekly_hours",
                     "q_strengths", "q_business_model_preference", "q_customer_type", "q_risk_and_ops_style"]
    assert "q_known_archetype" not in asked
    question = state["question"]
    assert question["id"] == "q_select_archetype"
    ranked = state["recommendations"]["recommendations"]
    assert len(ranked) == 3 and "clothing_streetwear_brand" in [r["archetype_id"] for r in ranked]
    assert [r["rank"] for r in ranked] == [1, 2, 3] and ranked[0]["score"] >= ranked[1]["score"] >= ranked[2]["score"]
    assert [c["id"] for c in question["choices"]] == [r["archetype_id"] for r in ranked] + ["choose_other"]
    assert question["choices"][0]["label"].startswith("#1 ") and question["choices"][0]["badge"] == "Best fit"
    assert state["recommendations"]["evidence"]["measured"] is False
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_select_archetype",
                                      value="clothing_streetwear_brand", expected_version=state["version"])
    assert state["stage"] == "archetype_deep_dive" and state["archetype_id"] == "clothing_streetwear_brand"
    assert state["chain"]["id"] == "clothing_streetwear_brand"
    assert state["question"]["id"] == "q_capsule_sku_count"
    assert state["question"]["min"] == 1 and state["question"]["max"] == 12
    assert state["progress"]["answered_count"] == 10 and state["progress"]["remaining_estimate"] >= 7
    # The country answer was normalized before it was saved.
    assert next(a for a in state["answers"] if a["question_id"] == "q_tax_country")["value"] == "US"


def test_choose_other_branches_to_the_full_catalog(owner):
    state = discovery_sessions.start(owner)
    answers = {**FASHION_EXPLORE, "q_select_archetype": "choose_other"}
    state, _ = walk(owner, state, answers)
    assert state["question"]["id"] == "q_pick_other_archetype"
    assert {c["id"] for c in state["question"]["choices"]} == set(get_catalog().ids())
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_pick_other_archetype",
                                      value="paid_newsletter_media", expected_version=state["version"])
    assert state["archetype_id"] == "paid_newsletter_media" and state["question"]["id"] == "q_publishing_engine"


def test_known_idea_skips_the_profile_and_suggests_the_passport_country(owner, world):
    with tenant_tx(world.tenant_id) as session:
        session.execute(update(Organization).where(Organization.id == world.tenant_id).values(country="IN"))
    state = discovery_sessions.start(owner, archetype_id="local_food_bakery_catering")
    assert [a["prefilled"] for a in state["answers"]] == [True, True]
    assert state["question"]["id"] == "q_tax_country"
    assert state["question"]["suggested_value"] == "IN" and state["question"]["format"] == "country_code"
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_tax_country", value="IN",
                                      expected_version=state["version"])
    # Selling abroad from India raises an informational callout that needs no acknowledgement.
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_country_and_market",
                                      value="both", expected_version=state["version"])
    assert [c["id"] for c in state["callouts"]] == ["india_cross_border_paperwork"]
    assert state["callouts"][0]["requires_acknowledgement"] is False
    assert state["warnings_acknowledged"] == []
    assert state["stage"] == "archetype_deep_dive" and state["question"]["id"] == "q_offer_lines"


def test_existing_business_points_to_the_workflow_handoff(owner):
    state = discovery_sessions.start(owner)
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent",
                                      value="existing_business", expected_version=state["version"])
    assert state["question"]["id"] == "q_known_archetype"
    assert state["existing_business"]["tool"] == "start_workflow_setup"


def test_out_of_order_answers_are_refused_with_the_question_to_ask(owner):
    state = discovery_sessions.start(owner)
    with pytest.raises(GluonsError) as caught:
        discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_weekly_hours", value="10_25",
                                  expected_version=state["version"])
    assert caught.value.status == 409 and caught.value.code == "QUESTION_OUT_OF_ORDER"
    assert caught.value.details["expected_question_id"] == "q_primary_intent"
    assert caught.value.details["question"]["prompt"].startswith("Do you already have a specific business")
    unchanged = discovery_sessions.get_state(owner, state["discovery_session_id"])
    assert unchanged["version"] == state["version"] and unchanged["answers"] == []
    # A question that exists in another chain is still out of order.
    with pytest.raises(GluonsError) as foreign:
        discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_capsule_sku_count", value=3,
                                  expected_version=state["version"])
    assert foreign.value.code == "QUESTION_OUT_OF_ORDER"
    # A stale version on the right question is a version conflict.
    state = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_primary_intent", value="explore",
                                      expected_version=state["version"])
    with pytest.raises(GluonsError) as stale:
        discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_tax_country", value="US",
                                  expected_version=state["version"] - 1)
    assert stale.value.code == "CONFLICT_VERSION"


@pytest.mark.parametrize(("question", "value", "message"), [
    ("q_primary_intent", "make_money_fast", "Choose one of the listed options"),
    ("q_primary_intent", ["explore"], "Choose one of the listed options"),
    ("q_tax_country", "USA", "two-letter country code"),
    ("q_tax_country", "password: hunter2", "Leave out passwords"),
    ("q_strengths", ["design", "design"], "at most once"),
    ("q_strengths", ["design", "writing", "coding", "operations", "community"], "between 1 and 4"),
    ("q_strengths", [], "between 1 and 4"),
])
def test_answers_are_validated_against_the_question(owner, question, value, message):
    state = discovery_sessions.start(owner)
    order = ["q_primary_intent", "q_tax_country", "q_country_and_market", "q_starting_capital", "q_weekly_hours", "q_strengths"]
    state, _ = walk(owner, state, {k: FASHION_EXPLORE[k] for k in order[:order.index(question)]})
    assert state["question"]["id"] == question
    with pytest.raises(GluonsError) as caught:
        discovery_sessions.answer(owner, state["discovery_session_id"], question_id=question, value=value,
                                  expected_version=state["version"])
    assert caught.value.status == 422 and message in caught.value.message


def test_risk_callout_holds_the_answer_until_acknowledged_and_branches(owner):
    state = discovery_sessions.start(owner, archetype_id="clothing_streetwear_brand")
    state, _ = walk(owner, state, {"q_tax_country": "US", "q_country_and_market": "domestic", "q_capsule_sku_count": 4})
    assert state["question"]["id"] == "q_launch_strategy"
    held = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_launch_strategy",
                                     value="preorder_drop", expected_version=state["version"])
    assert held["status"] == "acknowledgement_required" and held["pending_acknowledgement"] == ["preorder_reserve"]
    assert held["pending_answer"] is not None  # A card opened later can still submit the same answer
    assert held["callouts"][0]["severity"] == "warning" and "25%" in held["callouts"][0]["message"]
    assert held["version"] == state["version"] and held["question"]["id"] == "q_launch_strategy"
    with pytest.raises(GluonsError, match="only the warnings this answer raised"):
        discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_launch_strategy",
                                  value="in_stock_drop", expected_version=state["version"], acknowledge=["preorder_reserve"])
    saved = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_launch_strategy",
                                      value="preorder_drop", expected_version=state["version"], acknowledge=["preorder_reserve"])
    assert saved["version"] == state["version"] + 1
    assert [w["callout_id"] for w in saved["warnings_acknowledged"]] == ["preorder_reserve"]
    # Pre-orders open the cash-bridge follow-up; a critical callout fires when there is no bridge.
    assert saved["question"]["id"] == "q_bridge_capital"
    critical = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_bridge_capital", value=False,
                                         expected_version=saved["version"])
    assert critical["callouts"][0]["severity"] == "critical"


def test_in_stock_drop_skips_the_cash_bridge_question(owner):
    state = discovery_sessions.start(owner, archetype_id="clothing_streetwear_brand")
    answers = {"q_tax_country": "US", "q_country_and_market": "domestic", **CLOTHING, "q_launch_strategy": "in_stock_drop",
               "q_manufacturing_source": "pod_blanks"}
    state, asked = walk(owner, state, answers)
    assert state["status"] == "ready_to_materialize" and state["question"] is None
    assert "q_bridge_capital" not in asked and "q_sample_gate" not in asked and "q_tech_pack_ready" not in asked
    assert state["next_step"]["tool"] == "materialize_business_blueprint"


def test_skool_warning_offers_a_verified_platform(owner):
    state = discovery_sessions.start(owner, archetype_id="online_courses_community")
    state, _ = walk(owner, state, {"q_tax_country": "GB", "q_country_and_market": "us_eu_global", "q_course_format": "cohort_live"})
    held = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_platform",
                                     value="skool_manual_bridge", expected_version=state["version"])
    assert held["callouts"][0]["title"] == "Skool: Zapier bridge only, no public API"
    saved = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_platform",
                                      value="skool_manual_bridge", expected_version=state["version"], acknowledge=["skool_no_api"])
    assert saved["question"]["id"] == "q_skool_bridge_acceptance"
    assert [c["id"] for c in saved["question"]["choices"]] == ["accept_zapier_bridge", "switch_teachable", "switch_circle"]


def test_multichannel_amazon_is_acknowledged_as_simulation_only(owner):
    state = discovery_sessions.start(owner, archetype_id="multichannel_marketplace")
    state, _ = walk(owner, state, {"q_tax_country": "US", "q_country_and_market": "domestic"})
    held = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_channels",
                                     value=["amazon_sp_api", "shopify"], expected_version=state["version"])
    assert held["pending_acknowledgement"] == ["amazon_simulation_only"]
    saved = discovery_sessions.answer(owner, state["discovery_session_id"], question_id="q_channels",
                                      value=["amazon_sp_api", "shopify"], expected_version=state["version"],
                                      acknowledge=["amazon_simulation_only"])
    # Multi-select answers keep the chain's order, so the owner's store stays the primary channel.
    assert saved["answers"][-1]["value"] == ["shopify", "amazon_sp_api"]


# --- Access and isolation ------------------------------------------------------------------


def test_only_the_owner_can_run_discovery(world, owner):
    with pytest.raises(GluonsError) as no_browser:
        discovery_sessions.start(world.owner)
    assert no_browser.value.status == 403
    operator_id, _ = make_user()
    operator = replace(add_member(world.tenant_id, operator_id, Role.OPERATOR.value), session_id="operator-browser")
    with pytest.raises(GluonsError) as not_owner:
        discovery_sessions.start(operator)
    assert not_owner.value.status == 403
    state = discovery_sessions.start(owner)
    with pytest.raises(GluonsError) as hidden:
        discovery_sessions.get_state(operator, state["discovery_session_id"])
    assert hidden.value.status in {403, 404}


def test_discovery_sessions_are_isolated_by_row_level_security(owner, world):
    state = discovery_sessions.start(owner)
    other = World.create("Other Business")
    other_owner = replace(other.owner, session_id="other-browser")
    with pytest.raises(GluonsError) as missing:
        discovery_sessions.get_state(other_owner, state["discovery_session_id"])
    assert missing.value.status == 404
    with tenant_tx(other.tenant_id, other.user_id) as session:
        assert session.execute(select(DiscoverySession.id)).scalars().all() == []
        # The policy also refuses writing a row into another tenant.
        with pytest.raises(Exception, match="row-level security"):
            session.execute(text(
                "INSERT INTO discovery_sessions (id, tenant_id, principal_id, chain_id, chain_version, expires_at) "
                "VALUES ('dis_forged', :tenant, :user, 'new_user_discovery', '1.0.0', now())"),
                {"tenant": world.tenant_id, "user": other.user_id})
    with tenant_tx(world.tenant_id, world.user_id) as session:
        assert session.execute(select(DiscoverySession.id)).scalars().all() == [state["discovery_session_id"]]


def test_discovery_is_exported_and_purged_with_the_business(owner, world):
    state = discovery_sessions.start(owner)
    assert "discovery_sessions" in {d["name"] for d in data_export.manifest(owner)["datasets"]}
    page = data_export.export_page(owner, "discovery_sessions")
    assert [r["id"] for r in page["records"]] == [state["discovery_session_id"]]
    assert "discovery_sessions" in deletion.PURGED
    assert deletion.PURGED.index("discovery_sessions") < deletion.PURGED.index("launch_plans")


def test_expired_unfinished_discovery_is_pruned_on_the_next_start(owner, world):
    old = discovery_sessions.start(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.execute(update(DiscoverySession).where(DiscoverySession.id == old["discovery_session_id"])
                        .values(expires_at=text("now() - interval '1 day'")))
    assert discovery_sessions.get_state(owner, old["discovery_session_id"])["status"] == "expired"
    discovery_sessions.start(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        assert session.get(DiscoverySession, old["discovery_session_id"]) is None


def test_tenant_and_owner_come_from_the_principal(owner, world):
    state = discovery_sessions.start(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        row = session.get(DiscoverySession, state["discovery_session_id"])
        assert row.tenant_id == world.tenant_id and row.principal_id == world.user_id
