"""The archetype catalog is reference data. These tests keep every file honest and linked."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from gluons.archetypes import catalog as archetypes
from gluons.conditions import Condition
from gluons.providers import catalog as providers
from gluons.setup_guidance import SETUP_AREA_PROVIDERS, SETUP_AREAS
from gluons.skills.registry import get_registry

EXPECTED = {
    "ecommerce_d2c_brand", "clothing_streetwear_brand", "dropshipping_branded", "print_on_demand_merch",
    "online_courses_community", "digital_products_templates", "paid_newsletter_media", "productized_service_agency",
    "retainer_b2b_agency", "local_home_service", "micro_saas_subscription", "multichannel_marketplace",
    "local_food_bakery_catering", "subscription_box_curated",
}


def _raw(name: str) -> dict:
    return yaml.safe_load((archetypes.CATALOG_DIR / f"{name}.yaml").read_text(encoding="utf-8"))


def test_all_fourteen_archetypes_load_with_real_references(database):
    catalog = archetypes.load(skill_ids=set(get_registry().ids()))
    assert set(catalog.ids()) == EXPECTED
    for item in catalog.all():
        assert item.question_chain_id == item.id
        assert all(t.initial_state == "paused_pending_owner_approval" for t in item.automation_triggers)
        assert set(item.required_setup_areas) <= set(SETUP_AREAS)
        assert item.risk_warnings[0].severity == "high", f"{item.id} must rank its most serious pitfall first"
        breakdown = sum(line.cost_usd for line in item.capital_tier_usd.breakdown)
        assert breakdown == item.capital_tier_usd.recommended


def test_committed_schema_matches_the_models():
    committed = yaml.safe_load((archetypes.CATALOG_DIR / "schema.yaml").read_text(encoding="utf-8"))
    assert committed == archetypes.json_schema(), "Regenerate packages/business_archetypes/schema.yaml"


def test_provider_catalog_matches_connectable_setup_areas():
    assert providers.check_consistency() == []
    for area, slugs in SETUP_AREA_PROVIDERS.items():
        assert area in SETUP_AREAS
        for slug in slugs:
            info = providers.get(slug)
            assert info is not None and info.kind != "recommendation_only", slug
            assert area in info.areas, (slug, area)
    # Recommendation-only tools can never be offered as a connection.
    connectable = {slug for slugs in SETUP_AREA_PROVIDERS.values() for slug in slugs}
    assert not {p.id for p in providers.PROVIDERS.values() if p.kind == "recommendation_only"} & connectable


def test_special_bridges_carry_their_limitation_labels():
    assert providers.get("skool_manual_bridge").notice.startswith("Skool: Zapier Bridge Only — No REST API")
    amazon = providers.get("amazon_sp_api")
    assert (amazon.kind, amazon.auth, amazon.webhooks) == ("simulator_only", "none", False)
    assert amazon.notice.startswith("Amazon: simulation only") and "AWS" in amazon.notice
    # Its stock action runs only in the offline simulator; no Amazon account can be connected.
    assert providers.connector_available("amazon_sp_api") and providers.simulator_available("amazon_sp_api")
    assert not providers.live_connection("amazon_sp_api")
    assert providers.connector_available("resend") is False


@pytest.mark.parametrize(("mutate", "message"), [
    (lambda d: d["capital_tier_usd"]["breakdown"].append({"item": "Extra", "cost_usd": 1}), "add up"),
    (lambda d: d["automation_triggers"][0].update(initial_state="active"), "initial_state"),
    (lambda d: d["required_setup_areas"].append("teleportation"), "unknown setup area"),
    (lambda d: d.update(question_chain_id="other_chain"), "question_chain_id"),
    (lambda d: d["skill_bundle"].append("not_a_registered_skill"), "unregistered skill"),
    (lambda d: d["recommended_providers"]["receive_payments"].update(primary="shopify"), "does not serve"),
    (lambda d: d["recommended_providers"]["receive_payments"].update(primary="madeup_pay"), "unknown provider"),
    (lambda d: d["automation_triggers"][0].update(skill="website_organic_growth"), "not in the skill bundle"),
    (lambda d: d.update(unexpected_field=True), "Extra inputs"),
])
def test_invalid_archetypes_are_rejected(tmp_path: Path, database, mutate, message):
    data = _raw("ecommerce_d2c_brand")
    mutate(data)
    (tmp_path / "ecommerce_d2c_brand.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(archetypes.CatalogError, match=message):
        archetypes.load(tmp_path, skill_ids=set(get_registry().ids()))


def test_file_name_must_match_the_id(tmp_path: Path):
    (tmp_path / "renamed.yaml").write_text(yaml.safe_dump(_raw("ecommerce_d2c_brand")), encoding="utf-8")
    with pytest.raises(archetypes.CatalogError, match="file name"):
        archetypes.load(tmp_path)


def test_conditions_are_a_closed_language():
    rule = Condition.model_validate({"all": [{"field": "country", "op": "eq", "value": "IN"},
                                             {"any": [{"field": "strengths", "op": "contains", "value": "coding"},
                                                      {"not": {"field": "capital_max_usd", "op": "gte", "value": 1000}}]}]})
    assert rule.evaluate({"country": "IN", "strengths": ["coding"], "capital_max_usd": 5000})
    assert rule.evaluate({"country": "IN", "strengths": [], "capital_max_usd": 249})
    assert not rule.evaluate({"country": "US", "strengths": ["coding"]})
    assert rule.fields() == {"country", "strengths", "capital_max_usd"}
    # Missing facts never satisfy a positive comparison, and booleans are not numbers.
    assert not Condition(field="capital_max_usd", op="gte", value=1).evaluate({"capital_max_usd": True})
    assert Condition(field="country", op="ne", value="IN").evaluate({})
    for bad in ({"field": "x"}, {"field": "x", "op": "in", "value": "IN"}, {"all": []},
                {"field": "x", "op": "eq", "value": 1, "all": [{"field": "y", "op": "exists", "value": True}]},
                {"field": "__import__", "op": "eq", "value": 1}):
        with pytest.raises(ValueError):
            Condition.model_validate(bad)
