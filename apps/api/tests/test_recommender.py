"""Deterministic archetype scoring, hard compatibility checks and regional advisories."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from gluons.api.app import create_app
from gluons.archetypes.catalog import get_catalog
from gluons.archetypes.recommender import WEIGHTS, DiscoveryProfile, payment_rail, recommend
from helpers import World
from test_api_foundation import signed_in_org
from test_mcp_tools_contract import mcp_url, payload, session  # noqa: F401

BULK = {"ecommerce_d2c_brand", "clothing_streetwear_brand", "multichannel_marketplace", "subscription_box_curated"}


def run(**fields):
    return recommend(DiscoveryProfile.model_validate({"capital_band": "1000_5000", "weekly_hours": "10_25", "country": "US", **fields}),
                     get_catalog())


def ids(result):
    return [r["archetype_id"] for r in result["recommendations"]]


def test_weights_are_published_and_total_one_hundred(database):
    result = run()
    assert sum(WEIGHTS.values()) == 100 == result["scoring"]["max_score"]
    assert result["scoring"]["method"] == "deterministic_weighted"
    assert result["evidence"]["measured"] is False
    for rec in result["recommendations"]:
        assert 0 <= rec["score"] <= 100
        assert rec["score"] == round(sum(rec["score_breakdown"].values()))


def test_same_profile_always_ranks_the_same(database):
    first = run(strengths=["design", "visual_craft"], interest_tags=["Streetwear", "fashion"])
    second = run(strengths=["visual_craft", "design", "design"], interest_tags=["fashion", "streetwear"])
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert len(first["recommendations"]) == 3 and [r["rank"] for r in first["recommendations"]] == [1, 2, 3]


def test_fashion_designer_with_capital_gets_the_clothing_brand_first(database):
    result = run(capital_band="5000_plus", weekly_hours="25_plus", strengths=["design", "visual_craft", "community"],
                 business_model_preference="physical_goods", inventory_appetite="bulk_inventory", interest_tags=["streetwear"])
    top = result["recommendations"][0]
    assert top["archetype_id"] == "clothing_streetwear_brand"
    assert top["guardrails"]["moq_sample_required"] is True
    assert top["top_pitfalls"][0]["id"] == "no_sample_before_moq"
    assert {row["archetype_id"] for row in result["comparison"]["rows"]} == set(ids(result))


def test_cost_and_time_figures_are_explained_and_labelled_as_estimates(database):
    result = run(capital_band="1000_5000", weekly_hours="10_25")
    for rec in result["recommendations"]:
        assert rec["estimates"]["kind"] == "estimated" and rec["estimates"]["measured"] is False
        assert "not a quote" in rec["estimates"]["notice"]
        breakdown = rec["capital_usd"]["breakdown"]
        assert breakdown and sum(item["cost_usd"] for item in breakdown) == rec["capital_usd"]["recommended"]
        assert rec["time_to_first_revenue_days"]["min"] <= rec["time_to_first_revenue_days"]["typical"]
    assert set(result["comparison"]["estimated_metrics"]) <= set(result["comparison"]["metrics"])
    assert result["evidence"]["measured"] is False


def test_small_budget_and_zero_inventory_remove_incompatible_archetypes(database):
    result = run(capital_band="under_250", inventory_appetite="none")
    excluded = {row["archetype_id"]: row["blocked_reasons"] for row in result["excluded"]}
    assert BULK <= set(excluded)
    assert any("Needs at least" in reason for reason in excluded["clothing_streetwear_brand"])
    assert not BULK & set(ids(result))


def test_b2c_only_audience_blocks_the_retainer_agency(database):
    excluded = {row["archetype_id"] for row in run(audience="b2c")["excluded"]}
    assert "retainer_b2b_agency" in excluded


def test_india_stripe_preference_warns_and_reroutes_to_razorpay(database):
    result = run(country="in", capital_band="5000_plus", inventory_appetite="bulk_inventory", payment_preference="stripe_direct",
                 business_model_preference="physical_goods", strengths=["operations", "design"])
    d2c = next(r for r in result["recommendations"] if r["archetype_id"] == "ecommerce_d2c_brand")
    assert any("invite-only" in w for w in d2c["warnings"])
    assert d2c["recommended_stack"]["receive_payments"] == "razorpay"
    assert result["profile"]["country"] == "IN"


def test_india_global_digital_seller_gets_merchant_of_record_and_export_duties(database):
    result = run(country="IN", target_market="us_eu_global", capital_band="under_250", strengths=["coding", "writing"])
    advisory = result["india_global_advisory"]
    assert advisory["country"] == "IN" and advisory["cross_border"] is True
    assert advisory["basis"] == "general_guidance_not_tax_advice"
    rails = advisory["payment_rails"]
    assert rails["digital_products_templates"]["rail"] == "merchant_of_record"
    assert set(rails["digital_products_templates"]["providers"]) == {"paddle", "lemon_squeezy"}
    assert any("LUT" in o and "e-FIRA" in o for o in advisory["obligations"])


def test_india_physical_exporter_is_told_about_iec(database):
    result = run(country="IN", target_market="both", capital_band="5000_plus", inventory_appetite="bulk_inventory",
                 business_model_preference="physical_goods")
    assert any("IEC" in o for o in result["india_global_advisory"]["obligations"])


def test_domestic_india_seller_is_routed_to_razorpay():
    assert payment_rail("IN", "physical_goods", "domestic")["providers"] == ["razorpay"]
    assert payment_rail("IN", "software_tools", "us_eu_global", "stripe_direct")["rail"] == "merchant_of_record"


def test_us_and_eu_sellers(database):
    assert run(country="US")["india_global_advisory"] is None
    eu = run(country="DE", target_market="us_eu_global", business_model_preference="software_tools", strengths=["coding"])
    rails = eu["india_global_advisory"]["payment_rails"]
    assert eu["india_global_advisory"]["country"] == "DE"
    assert rails["micro_saas_subscription"]["rail"] == "merchant_of_record_or_stripe_tax"


def test_profile_rejects_unknown_fields_and_sensitive_tags():
    with pytest.raises(ValueError):
        DiscoveryProfile.model_validate({"capital_band": "lots", "weekly_hours": "10_25", "country": "US"})
    with pytest.raises(ValueError):
        DiscoveryProfile.model_validate({"capital_band": "under_250", "weekly_hours": "10_25", "country": "US", "tenant_id": "x"})


def test_http_routes_require_a_signed_in_member(database):
    client = TestClient(create_app())
    assert client.get("/v1/archetypes").status_code == 401
    world = World.create()
    headers = signed_in_org(client, world)
    listing = client.get("/v1/archetypes", headers=headers).json()
    assert listing["count"] == 14 and listing["evidence"]["measured"] is False
    detail = client.get("/v1/archetypes/local_home_service", headers=headers).json()
    assert detail["provider_details"]["calcom"]["areas"] == ["bookings_and_scheduling"]
    assert detail["automation_triggers"][0]["initial_state"] == "paused_pending_owner_approval"
    assert client.get("/v1/archetypes/unknown_thing", headers=headers).status_code == 404
    bad = client.post("/v1/discovery/recommend", headers=headers, json={"capital_band": "x", "weekly_hours": "10_25", "country": "US"})
    assert bad.status_code == 422
    good = client.post("/v1/discovery/recommend", headers=headers,
                       json={"capital_band": "under_250", "weekly_hours": "under_10", "country": "GB",
                             "strengths": ["writing"], "business_model_preference": "digital_knowledge"})
    assert good.status_code == 200 and good.json()["recommendations"][0]["archetype_id"] == "paid_newsletter_media"


def test_mcp_tools_list_and_recommend(mcp_url, world):  # noqa: F811
    tools, (listing, ranked) = session(mcp_url, world, ("list_business_archetypes", {}),
                                       ("recommend_businesses", {"capital_band": "250_1000", "weekly_hours": "25_plus",
                                                                 "country": "us", "audience": "b2b",
                                                                 "strengths": ["sales_outreach", "operations"]}))
    names = {tool.name for tool in tools.tools}
    assert {"list_business_archetypes", "recommend_businesses"} <= names
    assert payload(listing)["count"] == 14
    assert payload(ranked)["recommendations"][0]["archetype_id"] == "retainer_b2b_agency"
