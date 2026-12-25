"""Deterministic business-engine rules: apparel, creator, marketplace, regional and growth decisions.

Pure functions over structured facts, so these tests need no database. Each rule is checked for its
pass, review and block paths, and for the source checks it repeats independently: stale,
future-dated, synthetic and hand-supplied facts where a provider readback is required.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from gluons.runtime.step import StepContext
from gluons.skills.contract import Node
from gluons.skills.domain import constraints
from gluons.skills.domain.verdicts import RULES, evaluate
from gluons.skills.primitives import DOMAIN_FUNCTIONS, load_domain

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def src(age=timedelta(minutes=5), basis="provider_readback"):
    return {"observed_at": (NOW - age).isoformat(), "basis": basis, "evidence_refs": ["evidence:1"]}


def run(name, facts, **guardrails):
    return evaluate(name, facts, guardrails=guardrails, now=NOW)


def codes(result, kind="blocked"):
    return [r["code"] for r in result[f"{kind}_reasons"]]


def test_all_rules_register_as_graph_steps():
    load_domain()
    expected = {
        "apparel": {"validate_tech_pack", "generate_laid_flat_size_chart", "check_sample_approval_gate",
                    "evaluate_preorder_reserve_risk", "evaluate_exchange_first_return"},
        "creator": {"verify_course_refund_revocation", "mint_and_verify_license_key", "check_zap_or_webhook_drift",
                    "build_newsletter_flywheel_plan", "verify_course_access_grant", "check_sponsored_issue_release"},
        "marketplaces": {"compute_channel_safe_quantities", "trigger_cross_channel_stockout_pause",
                         "detect_supplier_margin_drift", "check_seasonal_pod_cutoff", "review_order_fraud_and_tracking",
                         "check_listing_release"},
        "compliance": {"select_india_payment_rail", "generate_custom_goods_return_policy", "validate_stripe_descriptor_and_3ds"},
        "growth": {"build_single_link_agency_intake", "check_saas_ttv_and_dunning_state", "score_retainer_health_and_roi",
                   "triage_food_or_catering_intent", "allocate_box_bom_stock", "reconcile_booking_deposit",
                   "check_service_quote_and_deposit", "reconcile_box_cycle"},
    }
    names = {f"{module}.{fn}" for module, fns in expected.items() for fn in fns}
    assert names == set(RULES) and names <= set(DOMAIN_FUNCTIONS) and len(names) == 28


# --- Apparel -----------------------------------------------------------------------------------

def tech_pack(**overrides):
    pack = {
        "style_code": "TEE-01", "version": 3, "garment_type": "T-shirt", "sizes": ["S", "M", "L"],
        "composition": [{"fibre": "cotton", "percent": 95}, {"fibre": "elastane", "percent": 5}], "fabric_gsm": 220,
        "colourways": ["black"],
        "measurements": [
            {"point": "chest", "method": "circumference", "tolerance_cm": 1, "values_cm": {"S": 96, "M": 102, "L": 108}},
            {"point": "body length", "method": "length", "tolerance_cm": 1, "values_cm": {"S": 68, "M": 70, "L": 72}},
        ],
        "care_label": {"fibre_content_shown": True, "care_instructions": "30C wash", "country_of_origin": "PT"},
        "source": src(timedelta(days=3), "owner_supplied"),
    }
    return {**pack, **overrides}


def test_a_complete_tech_pack_passes_and_gaps_block():
    assert run("apparel.validate_tech_pack", tech_pack())["status"] == "pass"
    broken = tech_pack(composition=[{"fibre": "cotton", "percent": 90}], care_label=None,
                       measurements=[{"point": "chest", "method": "circumference", "tolerance_cm": 3, "values_cm": {"S": 96}}])
    result = run("apparel.validate_tech_pack", broken)
    assert set(codes(result)) == {"composition_not_100", "measurement_missing_sizes", "care_label_missing"}
    assert codes(result, "review") == ["wide_tolerance"]


def test_the_size_chart_halves_circumferences_and_flags_shrinking_grades():
    result = run("apparel.generate_laid_flat_size_chart", tech_pack())
    chest = result["chart"][0]
    assert chest["point"] == "chest (half)" and chest["values"]["M"] == {"cm": 51.0, "in": 20.1}
    assert result["chart"][1]["values"]["L"]["cm"] == 72.0 and result["status"] == "pass"
    shrinking = tech_pack(measurements=[{"point": "chest", "method": "laid_flat", "tolerance_cm": 1,
                                         "values_cm": {"S": 50, "M": 49, "L": 52}}])
    assert codes(run("apparel.generate_laid_flat_size_chart", shrinking), "review") == ["grading_not_monotonic"]


def bulk(sample, quantity=300, **extra):
    return {"style_code": "TEE-01", "current_tech_pack_version": 3, "order_quantity": quantity, "supplier_moq": 300,
            "sample": sample, "source": src(timedelta(days=1), "owner_supplied"), **extra}


APPROVED = {"status": "approved", "tech_pack_version": 3, "approved_by_owner": True,
            "approved_at": (NOW - timedelta(days=10)).isoformat(), "evidence_refs": ["photo:fit-1"]}


@pytest.mark.parametrize(("sample", "code"), [
    ({"status": "none"}, "sample_not_approved"),
    ({**APPROVED, "approved_by_owner": False}, "sample_not_approved"),
    ({**APPROVED, "tech_pack_version": 2}, "sample_for_old_tech_pack"),
    ({**APPROVED, "evidence_refs": []}, "sample_evidence_missing"),
])
def test_bulk_orders_need_an_owner_approved_sample_of_the_current_pack(sample, code):
    assert codes(run("apparel.check_sample_approval_gate", bulk(sample))) == [code]


def test_an_approved_sample_releases_bulk_and_samples_need_no_gate():
    assert run("apparel.check_sample_approval_gate", bulk(APPROVED))["status"] == "pass"
    assert run("apparel.check_sample_approval_gate", bulk({"status": "none"}, quantity=3))["status"] == "needs_review"
    old = {**APPROVED, "approved_at": (NOW - timedelta(days=200)).isoformat()}
    assert codes(run("apparel.check_sample_approval_gate", bulk(old)), "review") == ["sample_approval_old"]


def test_preorder_cash_keeps_its_reserve_and_late_dates_are_flagged():
    case = {"currency": "USD", "preorders": 40, "collected_minor": 200_000, "cash_reserved_minor": 50_000,
            "promised_ship_date": (NOW + timedelta(days=20)).isoformat(), "production_start": NOW.isoformat(),
            "production_days": 21, "transit_days": 5, "source": src(timedelta(hours=2), "owner_supplied")}
    result = run("apparel.evaluate_preorder_reserve_risk", case, reserve_buffer_pct=30)
    assert result["required_reserve_minor"] == 60_000 and codes(result) == ["reserve_shortfall"]
    assert codes(result, "review") == ["ship_date_at_risk"] and result["measured"] is False
    assert run("apparel.evaluate_preorder_reserve_risk", {**case, "cash_reserved_minor": 60_000},
               reserve_buffer_pct=30)["blocked_reasons"] == []


def return_case(**overrides):
    case = {"order_ref": "ord_1", "region": "EU", "reason": "wrong_size", "delivered_at": (NOW - timedelta(days=5)).isoformat(),
            "requested_at": NOW.isoformat(), "item_unworn_with_tags": True, "exchange_size_in_stock": True,
            "refund_minor": 4000, "currency": "USD"}
    return {**case, **overrides}


def test_exchange_comes_first_without_removing_a_refund_the_customer_is_owed():
    result = run("apparel.evaluate_exchange_first_return", return_case())
    assert result["options"] == ["exchange", "refund"] and result["exchange_offered_first"]
    assert result["refund_cannot_be_withheld"] is True
    personalised = run("apparel.evaluate_exchange_first_return", return_case(personalised=True, reason="changed_mind",
                                                                              item_unworn_with_tags=False))
    assert personalised["options"] == [] and personalised["status"] == "needs_review"
    faulty = run("apparel.evaluate_exchange_first_return", return_case(personalised=True, reason="defective"))
    assert faulty["options"] == ["repair_or_replace", "refund"] and faulty["refund_cannot_be_withheld"]


def test_large_or_foreign_currency_refunds_go_to_the_owner():
    big = run("apparel.evaluate_exchange_first_return", return_case(refund_minor=30_000), refund_approval_threshold_usd=200)
    assert "refund_above_threshold" in codes(big, "review")
    eur = run("apparel.evaluate_exchange_first_return", return_case(currency="EUR"), refund_approval_threshold_usd=200)
    assert "refund_threshold_currency" in codes(eur, "review")


# --- Creator operations ------------------------------------------------------------------------

def revocation(refund_status="succeeded", access="revoked", access_basis="provider_readback", amount=9900):
    return {"order_ref": "ord_7", "paid_minor": 9900, "currency": "USD",
            "refund": {"refund_ref": "re_1", "status": refund_status, "amount_minor": amount, "currency": "USD",
                       "refunded_at": (NOW - timedelta(minutes=10)).isoformat(), "source": src()},
            "access": {"enrolment_ref": "enr_1", "status": access, "changed_at": (NOW - timedelta(minutes=5)).isoformat(),
                       "source": src(basis=access_basis)}}


def test_refunded_course_access_passes_only_when_both_readbacks_agree():
    assert run("creator.verify_course_refund_revocation", revocation())["status"] == "pass"
    still_active = run("creator.verify_course_refund_revocation", revocation(access="active"))
    assert codes(still_active) == ["access_still_active"] and still_active["next_action"] == "revoke_access"
    delayed = run("creator.verify_course_refund_revocation", revocation(refund_status="pending", access="active"))
    assert delayed["status"] == "needs_review" and "refund_not_settled" in codes(delayed, "review")
    by_hand = run("creator.verify_course_refund_revocation", revocation(access_basis="owner_supplied"))
    assert "readback_required" in codes(by_hand, "review")
    partial = run("creator.verify_course_refund_revocation", revocation(access="active", amount=2000))
    assert codes(partial, "review") == ["partial_refund"]


def licence_case(order_status="paid", licence=None):
    return {"order_ref": "ord_9", "product_ref": "prod_1", "order_status": order_status, "order_source": src(),
            "expected_activation_limit": 3, "licence": licence}


LICENCE = {"status": "active", "order_ref": "ord_9", "product_ref": "prod_1", "activation_limit": 3, "key_last4": "AB12",
           "source": src()}


def test_licences_are_issued_by_the_provider_and_verified_on_readback():
    assert run("creator.mint_and_verify_license_key", licence_case())["decision"] == "issue"
    verified = run("creator.mint_and_verify_license_key", licence_case(licence=LICENCE))
    assert verified["status"] == "pass" and verified["key_last4"] == "AB12"
    wrong = run("creator.mint_and_verify_license_key", licence_case(licence={**LICENCE, "order_ref": "ord_other"}))
    assert codes(wrong) == ["licence_mismatch"]
    refunded = run("creator.mint_and_verify_license_key", licence_case("refunded", LICENCE))
    assert refunded["decision"] == "revoke" and codes(refunded) == ["licence_active_after_refund"]
    with pytest.raises(ValidationError):
        run("creator.mint_and_verify_license_key", licence_case(licence={**LICENCE, "key_last4": "FULL-KEY-1234"}))


def test_webhook_drift_names_missing_disabled_and_quiet_subscriptions():
    want = [{"provider": "stripe", "endpoint_ref": "pwe_a", "event_types": ["charge.refunded", "invoice.paid"]},
            {"provider": "calcom", "endpoint_ref": "pwe_b", "event_types": ["BOOKING_CREATED"]},
            {"provider": "paddle", "endpoint_ref": "pwe_c", "event_types": ["transaction.completed"]}]
    seen = [{"provider": "stripe", "endpoint_ref": "pwe_a", "event_types": ["invoice.paid"], "enabled": True,
             "last_delivery_at": NOW.isoformat()},
            {"provider": "calcom", "endpoint_ref": "pwe_b", "event_types": ["BOOKING_CREATED"], "enabled": True,
             "last_delivery_at": (NOW - timedelta(days=3)).isoformat()}]
    result = run("creator.check_zap_or_webhook_drift", {"expected": want, "observed": seen, "source": src()})
    assert sorted(codes(result)) == ["events_missing", "subscription_missing"]
    assert codes(result, "review") == ["quiet_subscription"]
    assert [row["state"] for row in result["subscriptions"]] == ["drifted", "quiet", "missing"]


def test_newsletter_growth_needs_consent_and_disclosure_and_labels_estimates():
    case = {"subscribers": 10_000, "consent_basis": "double_opt_in", "open_rate_pct": 45, "click_rate_pct": 4,
            "issues_per_week": 1, "sponsor_slots_per_issue": 1, "sponsor_cpm_minor": 3000, "currency": "USD",
            "sponsorship_disclosed": True, "referral_rewards": [5, 1], "source": src(timedelta(days=1), "owner_supplied")}
    result = run("creator.build_newsletter_flywheel_plan", case)
    assert result["status"] == "pass" and result["sponsorship"]["per_issue_minor"] == 13_500
    assert result["sponsorship"]["measured"] is False and [m["referrals"] for m in result["referral_milestones"]] == [1, 5]
    bad = run("creator.build_newsletter_flywheel_plan", {**case, "consent_basis": "purchased", "sponsorship_disclosed": False})
    assert set(codes(bad)) == {"consent_unproven", "sponsorship_undisclosed"}


# --- Marketplaces ------------------------------------------------------------------------------

def sync_case(age=timedelta(minutes=5), changes=()):
    return {"stock": [{"sku": "MUG-1", "on_hand": 12, "committed": 2}, {"sku": "MUG-2", "on_hand": 1}],
            "listings": [{"channel": "shopify", "sku": "MUG-1", "listed_quantity": 10, "share_pct": 60},
                         {"channel": "etsy", "sku": "MUG-1", "listed_quantity": 10, "share_pct": 40},
                         {"channel": "shopify", "sku": "MUG-2", "listed_quantity": 3}],
            "requested_changes": list(changes), "source": src(age)}


def test_channel_quantities_respect_the_buffer_and_never_go_negative():
    result = run("marketplaces.compute_channel_safe_quantities", sync_case(), inventory_safety_buffer=2)
    assert result["status"] == "pass" and result["update_fields"] == ["channel", "quantity", "sku"]
    assert result["updates"] == [{"sku": "MUG-1", "channel": "shopify", "quantity": 4},
                                 {"sku": "MUG-1", "channel": "etsy", "quantity": 3},
                                 {"sku": "MUG-2", "channel": "shopify", "quantity": 0}]


def test_stale_counts_and_non_quantity_changes_block_the_sync():
    stale = run("marketplaces.compute_channel_safe_quantities", sync_case(age=timedelta(minutes=30)),
                max_inventory_sync_lag_minutes=15)
    assert codes(stale) == ["stale_input"]
    sneaky = run("marketplaces.compute_channel_safe_quantities",
                 sync_case(changes=[{"sku": "MUG-1", "channel": "etsy", "quantity": 3, "price": 100}]))
    assert codes(sneaky) == ["not_quantity_only"]
    by_hand = run("marketplaces.compute_channel_safe_quantities", {**sync_case(), "source": src(basis="owner_supplied")})
    assert codes(by_hand, "review") == ["readback_required"]


def test_stockouts_pause_every_channel_including_listings_without_a_count():
    case = {"stock": [{"sku": "MUG-1", "on_hand": 2}],
            "listings": [{"channel": "shopify", "sku": "MUG-1", "listed_quantity": 2},
                         {"channel": "etsy", "sku": "MUG-1", "listed_quantity": 1},
                         {"channel": "etsy", "sku": "MUG-9", "listed_quantity": 4}],
            "source": src()}
    result = run("marketplaces.trigger_cross_channel_stockout_pause", case, inventory_safety_buffer=2)
    assert [(p["channel"], p["sku"], p["reason"]) for p in result["pauses"]] == [
        ("shopify", "MUG-1", "stocked_out"), ("etsy", "MUG-1", "stocked_out"), ("etsy", "MUG-9", "no_count")]
    assert all(p["quantity"] == 0 for p in result["pauses"]) and codes(result, "review") == ["paused_without_count"]


def margin_case(**overrides):
    case = {"sku": "LAMP-1", "currency": "USD", "price_minor": 5000, "baseline_supplier_cost_minor": 1500,
            "current_supplier_cost_minor": 1800, "shipping_minor": 700, "duties_minor": 100, "payment_fee_pct": 3,
            "payment_fee_fixed_minor": 30, "ad_cost_per_order_minor": 900, "supplier_quote_source": src(timedelta(days=1)),
            "action": "publish"}
    return {**case, **overrides}


def test_landed_margin_counts_every_cost_and_blocks_below_the_floor():
    result = run("marketplaces.detect_supplier_margin_drift", margin_case(), min_net_margin_pct=30, max_supplier_cost_drift_pct=15)
    assert result["landed_cost_minor"] == 1800 + 700 + 100 + 150 + 30 + 900
    assert result["landed_margin_pct"] == 26.4 and codes(result) == ["margin_below_floor"]
    assert result["supplier_drift_pct"] == 20.0 and codes(result, "review") == ["supplier_cost_drift"]
    review_only = run("marketplaces.detect_supplier_margin_drift", margin_case(action="review_only"), min_net_margin_pct=30)
    assert review_only["status"] == "needs_review"
    stale = run("marketplaces.detect_supplier_margin_drift", margin_case(supplier_quote_source=src(timedelta(days=30))))
    assert codes(stale, "review") == ["stale_input"]


def test_pod_orders_respect_the_slowest_route_sample_and_policy():
    case = {"product_ref": "pod_1", "order_at": NOW.isoformat(), "deliver_by": (NOW + timedelta(days=10)).isoformat(),
            "production_days": 4, "transit_days_max": 8, "design_sample_approved": False, "policy_signed_off": True,
            "source": src(timedelta(days=1), "owner_supplied")}
    result = run("marketplaces.check_seasonal_pod_cutoff", case)
    assert set(codes(result)) == {"misses_deliver_by", "design_sample_not_approved"} and result["slack_days"] == -2
    ok = run("marketplaces.check_seasonal_pod_cutoff", {**case, "transit_days_max": 3, "design_sample_approved": True})
    assert ok["status"] == "pass"
    past = run("marketplaces.check_seasonal_pod_cutoff", {**case, "transit_days_max": 3, "design_sample_approved": True},
               seasonal_cutoff_month_day="12-01")
    assert codes(past) == ["past_seasonal_cutoff"]


# --- Regional rules ----------------------------------------------------------------------------

def india(**overrides):
    case = {"business_model": "digital_knowledge", "target_market": "international", "has_gstin": False,
            "ships_physical_goods": False, "source": src(timedelta(days=2), "owner_supplied")}
    return {**case, **overrides}


def test_india_rails_match_the_recommender_and_list_export_paperwork():
    from gluons.archetypes.recommender import payment_rail

    digital = run("compliance.select_india_payment_rail", india())
    assert digital["rail"] == payment_rail("IN", "digital_knowledge", "international", "no_preference")["rail"] == "merchant_of_record"
    assert [f["id"] for f in digital["paperwork"]] == ["e_fira"] and digital["review"] == "qualified_review_required"
    assert digital["status"] == "needs_review" and codes(digital, "review") == ["qualified_review_required"]
    goods = run("compliance.select_india_payment_rail", india(business_model="physical_goods", ships_physical_goods=True))
    assert {f["id"] for f in goods["paperwork"]} == {"e_fira", "gst_registration", "lut", "iec"}
    assert {"gst_registration_missing", "lut_missing", "iec_missing"} <= set(codes(goods, "review"))
    assert goods["basis"] == "general_guidance_not_tax_advice"
    stripe = run("compliance.select_india_payment_rail", india(target_market="domestic", payment_preference="stripe_direct"))
    assert stripe["rail"] == "india_psp" and "stripe_direct_unconfirmed" in codes(stripe, "review")
    with pytest.raises(ValidationError):
        run("compliance.select_india_payment_rail", india(business_model="digital_products"))


def test_return_policy_drafts_keep_faulty_goods_rights_and_need_legal_review():
    result = run("compliance.generate_custom_goods_return_policy",
                 {"markets": ["EU", "UK"], "sells_personalised_goods": True, "sells_standard_goods": True,
                  "store_return_window_days": 7, "contact_email_ref": "returns@example.com"})
    ids = [c["id"] for c in result["clauses"]]
    assert ids == ["personalised_eu", "personalised_uk", "withdrawal_eu_uk", "faulty_eu", "faulty_uk", "store_window"]
    assert "Art. 16(c)" in result["clauses"][0]["text"] and "reg. 28(1)(b)" in result["clauses"][1]["text"]
    assert "faulty" in result["clauses"][0]["text"] and "s. 22" in result["clauses"][4]["text"]
    assert result["status"] == "needs_review" and result["status_label"] == "draft_requires_legal_review"
    assert {"window_below_statutory", "legal_review_required"} <= set(codes(result, "review"))


@pytest.mark.parametrize(("descriptor", "ok"), [("ACME STUDIO", True), ("ACME", False), ("12345", False),
                                                ("ACME*STORE", False), ("ACMÉ STUDIO", False), ("A" * 23, False)])
def test_stripe_descriptors_follow_the_documented_format(descriptor, ok):
    result = run("compliance.validate_stripe_descriptor_and_3ds",
                 {"statement_descriptor": descriptor, "customer_regions": ["US"], "integration": "payment_intents"})
    assert (result["status"] == "pass") is ok


def test_strong_authentication_regions_need_a_3ds_capable_integration():
    result = run("compliance.validate_stripe_descriptor_and_3ds",
                 {"statement_descriptor": "ACME STUDIO", "prefix": "A", "customer_regions": ["EEA", "IN"],
                  "integration": "legacy_charges", "three_d_secure": "disabled"})
    assert set(codes(result)) == {"prefix_invalid", "no_3ds_support", "3ds_disabled"}
    assert result["strong_authentication_regions"] == ["EEA", "IN"]


# --- Growth and retention ----------------------------------------------------------------------

def test_agency_intake_keeps_deposits_in_range_and_takes_no_payment():
    case = {"currency": "USD", "lead_response_minutes": 30, "cancellation_policy_ref": "policy:cancel",
            "scope_template_ref": "doc:scope",
            "services": [{"name": "Audit", "price_minor": 200_000, "deposit_pct": 50, "booking_event_ref": "cal:audit",
                          "checkout_price_ref": "price_audit"}]}
    result = run("growth.build_single_link_agency_intake", case, deposit_pct_min=25, deposit_pct_max=50, speed_to_lead_minutes=15)
    assert result["intake"][0]["deposit_minor"] == 100_000 and result["payments_taken"] == 0
    assert result["status"] == "needs_review" and codes(result, "review") == ["slow_lead_response"]
    high = {**case, "services": [{**case["services"][0], "deposit_pct": 80}]}
    assert codes(run("growth.build_single_link_agency_intake", high, deposit_pct_max=50)) == ["deposit_out_of_range"]


def saas(**overrides):
    case = {"account_ref": "acct_1", "signed_up_at": (NOW - timedelta(days=20)).isoformat(),
            "first_value_at": (NOW - timedelta(days=20) + timedelta(minutes=30)).isoformat(),
            "subscription_status": "active", "access": "full", "subscription_source": src(), "access_source": src()}
    return {**case, **overrides}


def test_saas_access_follows_billing_after_the_grace_period():
    assert run("growth.check_saas_ttv_and_dunning_state", saas(), ttv_target_minutes=60)["activation"] == "on_target"
    paid_locked = run("growth.check_saas_ttv_and_dunning_state", saas(access="restricted"))
    assert codes(paid_locked) == ["paid_without_access"] and paid_locked["dunning_action"] == "restore_access"
    early = run("growth.check_saas_ttv_and_dunning_state",
                saas(subscription_status="past_due", payment_failed_at=(NOW - timedelta(days=2)).isoformat()), dunning_grace_days=7)
    assert early["dunning_action"] == "remind" and early["status"] == "pass"
    late = run("growth.check_saas_ttv_and_dunning_state",
               saas(subscription_status="past_due", payment_failed_at=(NOW - timedelta(days=9)).isoformat()), dunning_grace_days=7)
    assert late["dunning_action"] == "propose_restriction" and codes(late, "review") == ["grace_period_over"]
    stale = run("growth.check_saas_ttv_and_dunning_state", saas(access_source=src(timedelta(hours=3))))
    assert codes(stale, "review") == ["stale_input"]


def test_retainer_health_is_deterministic_and_roi_says_how_it_was_attributed():
    case = {"client_ref": "client_1", "currency": "USD", "monthly_fee_minor": 300_000, "hours_budget": 40, "hours_used": 44,
            "deliverables_planned": 10, "deliverables_done": 6, "median_response_hours": 12, "attributed_value_minor": 900_000,
            "attribution_basis": "owner_estimate", "source": src(timedelta(days=3), "owner_supplied")}
    result = run("growth.score_retainer_health_and_roi", case)
    assert result["health_score"] == 30 + 27 + 15
    assert result["roi"] == {"multiple": 3.0, "basis": "owner_estimate", "measured": False}
    assert {"over_hours", "roi_estimated"} <= set(codes(result, "review"))


def catering(**overrides):
    case = {"request_ref": "req_1", "requested_at": NOW.isoformat(), "event_at": (NOW + timedelta(days=5)).isoformat(),
            "guests": 40, "remaining_capacity_guests": 60}
    return {**case, **overrides}


def test_catering_checks_lead_time_capacity_and_sends_allergens_to_a_person():
    assert run("growth.triage_food_or_catering_intent", catering(), advance_cutoff_hours=48)["status"] == "pass"
    rushed = run("growth.triage_food_or_catering_intent", catering(event_at=(NOW + timedelta(hours=20)).isoformat(), guests=80),
                 advance_cutoff_hours=48)
    assert set(codes(rushed)) == {"inside_cutoff", "over_capacity"}
    allergy = run("growth.triage_food_or_catering_intent", catering(dietary_notes="Two guests have a severe nut allergy"))
    assert codes(allergy, "review") == ["allergen_mentioned"]


def box(**overrides):
    case = {"cycle_ref": "2026-12", "cutoff_at": (NOW + timedelta(days=2)).isoformat(),
            "variants": [{"variant": "classic", "components": {"BEAN-250": 1, "MUG-C": 1}},
                         {"variant": "double", "components": {"BEAN-250": 2}}],
            "subscribers": [{"subscriber_ref": "s1", "variant": "classic", "state": "active"},
                            {"subscriber_ref": "s2", "variant": "classic", "state": "active", "swap_to": "double"},
                            {"subscriber_ref": "s3", "variant": "double", "state": "skipped"},
                            {"subscriber_ref": "s4", "variant": "double", "state": "paused"}],
            "component_stock": {"BEAN-250": 3, "MUG-C": 0}, "retail_skus": ["MUG-RETAIL"], "stock_source": src()}
    return {**case, **overrides}


def test_box_allocation_honours_skips_swaps_and_conserves_components():
    result = run("growth.allocate_box_bom_stock", box())
    assert result["boxes"] == {"classic": 1, "double": 1} and result["components_required"] == {"BEAN-250": 3, "MUG-C": 1}
    assert result["shortages"] == {"MUG-C": 1} and codes(result) == ["component_short"]
    assert result["conserved"] is True and result["skipped_or_paused"] == 2
    shared = run("growth.allocate_box_bom_stock", box(retail_skus=["MUG-C"], component_stock={"BEAN-250": 3, "MUG-C": 1}))
    assert codes(shared) == ["bom_not_separated"]


# --- Rules added for the expert packages ------------------------------------------------------

def order_risk(**overrides):
    case = {"order_ref": "ord_1", "currency": "USD", "total_minor": 4000, "placed_at": (NOW - timedelta(hours=1)).isoformat(),
            "payment_risk": "normal", "billing_country": "US", "shipping_country": "US", "first_order": False,
            "payment_source": src()}
    return {**case, **overrides}


def test_risky_payments_hold_the_supplier_order_and_stalled_tracking_is_reviewed():
    assert run("marketplaces.review_order_fraud_and_tracking", order_risk())["fulfilment_decision"] == "proceed"
    held = run("marketplaces.review_order_fraud_and_tracking", order_risk(payment_risk="highest"))
    assert codes(held) == ["fraud_risk_highest"] and held["fulfilment_decision"] == "hold"
    odd = run("marketplaces.review_order_fraud_and_tracking", order_risk(first_order=True, shipping_country="GB", cvc_check="fail"))
    assert set(codes(odd, "review")) == {"cvc_check_failed", "first_order_country_mismatch"}
    late = order_risk(placed_at=(NOW - timedelta(days=9)).isoformat(), promised_delivery_by=(NOW - timedelta(days=1)).isoformat(),
                      supplier_order_placed=True)
    assert set(codes(run("marketplaces.review_order_fraud_and_tracking", late), "review")) == {"tracking_missing", "past_promised_date"}
    stalled = {**late, "promised_delivery_by": None,
               "tracking": {"status": "in_transit", "last_scan_at": (NOW - timedelta(days=6)).isoformat(), "source": src()}}
    assert codes(run("marketplaces.review_order_fraud_and_tracking", stalled), "review") == ["tracking_stalled"]
    by_hand = run("marketplaces.review_order_fraud_and_tracking", order_risk(payment_source=src(basis="owner_supplied")))
    assert codes(by_hand, "review") == ["readback_required"]


def release_case(reason="stocked_out", on_hand=12, age=timedelta(minutes=5)):
    return {"stock": [{"sku": "MUG-1", "on_hand": on_hand, "committed": 2}],
            "listings": [{"channel": "etsy", "sku": "MUG-1", "state": "paused", "paused_reason": reason},
                         {"channel": "shopify", "sku": "MUG-1", "state": "active"}],
            "release": [{"channel": "etsy", "sku": "MUG-1"}], "source": src(age)}


def test_paused_listings_resume_only_on_stock_and_the_owner_releases_kill_switches():
    result = run("marketplaces.check_listing_release", release_case(), inventory_safety_buffer=2)
    assert result["status"] == "pass" and result["resumes"] == [{"sku": "MUG-1", "channel": "etsy", "quantity": 4}]
    assert codes(run("marketplaces.check_listing_release", release_case("kill_switch")), "review") == ["owner_release_required"]
    assert codes(run("marketplaces.check_listing_release", release_case(on_hand=3), inventory_safety_buffer=2)) == [
        "release_without_stock"]
    assert codes(run("marketplaces.check_listing_release", release_case(age=timedelta(hours=1)))) == ["stale_input"]


def grant_case(pay="succeeded", access="none", amount=9900, **extra):
    enrolment = {"status": access, "source": src()}
    if access != "none":
        enrolment.update(enrolment_ref="enr_1", order_ref="ord_7")
    return {"order_ref": "ord_7", "price_minor": 9900, "currency": "USD",
            "payment": {"payment_ref": "pi_1", "order_ref": "ord_7", "status": pay, "amount_minor": amount, "currency": "USD",
                        "source": src()}, "enrolment": enrolment, **extra}


def test_course_access_follows_the_payment_readback_in_any_event_order():
    assert run("creator.verify_course_access_grant", grant_case())["next_action"] == "grant_access"
    assert run("creator.verify_course_access_grant", grant_case("refunded"))["next_action"] == "none"
    refunded = run("creator.verify_course_access_grant", grant_case("refunded", "active"))
    assert codes(refunded) == ["access_after_refund"] and refunded["next_action"] == "revoke_access"
    assert codes(run("creator.verify_course_access_grant", grant_case(amount=5000))) == ["underpaid"]
    full = grant_case(cohort={"cohort_ref": "c1", "starts_at": (NOW + timedelta(days=3)).isoformat(), "capacity": 20, "enrolled": 20})
    assert codes(run("creator.verify_course_access_grant", full), "review") == ["cohort_full"]
    other = grant_case()
    other["payment"]["order_ref"] = "ord_other"
    assert codes(run("creator.verify_course_access_grant", other)) == ["payment_mismatch"]


def issue_case(**overrides):
    case = {"issue_ref": "iss_1", "scheduled_for": (NOW + timedelta(days=1)).isoformat(), "content_review": "approved",
            "consent_basis": "double_opt_in", "audience_count": 5000, "audience_source": src(), "sponsored": True,
            "sponsor_ref": "sp_1", "disclosure_label": "Sponsored by Acme", "sponsor_copy_approved": True,
            "sponsor_invoice": {"invoice_ref": "in_1", "status": "paid", "amount_minor": 20_000, "currency": "USD",
                                "source": src()}}
    return {**case, **overrides}


def test_issues_release_only_with_approval_consent_disclosure_and_sponsor_terms():
    result = run("creator.check_sponsored_issue_release", issue_case())
    assert result["status"] == "pass" and result["send_requires_owner_approval"] is True
    held = run("creator.check_sponsored_issue_release", issue_case(content_review="pending", disclosure_label=None))
    assert set(codes(held)) == {"content_not_approved", "sponsorship_undisclosed"} and held["next_action"] == "hold"
    unpaid = run("creator.check_sponsored_issue_release", issue_case(sponsor_invoice=None, sponsor_copy_approved=False))
    assert set(codes(unpaid, "review")) == {"sponsor_unpaid", "sponsor_copy_unapproved"}
    assert run("creator.check_sponsored_issue_release", issue_case(sponsored=False, sponsor_invoice=None))["status"] == "pass"


def booking_case(deposit_status="paid", amount=100_000, booking_ref="bk_1", booking_status="accepted", scope=True):
    return {"service": "Audit", "currency": "USD", "price_minor": 200_000, "deposit_pct": 50, "scope_accepted": scope,
            "booking": {"booking_ref": "bk_1", "status": booking_status, "event_ref": "cal:audit",
                        "start_at": (NOW + timedelta(days=3)).isoformat(), "source": src()},
            "deposit": {"payment_ref": "cs_1", "status": deposit_status, "amount_minor": amount, "currency": "USD",
                        "booking_ref": booking_ref, "source": src()}}


def test_a_booking_is_confirmed_only_by_its_own_paid_deposit():
    confirmed = run("growth.reconcile_booking_deposit", booking_case())
    assert confirmed["decision"] == "confirmed" and confirmed["status"] == "pass" and confirmed["payments_taken"] == 0
    assert codes(run("growth.reconcile_booking_deposit", booking_case("open"))) == ["booking_without_deposit"]
    assert codes(run("growth.reconcile_booking_deposit", booking_case(amount=50_000))) == ["deposit_amount_mismatch"]
    assert codes(run("growth.reconcile_booking_deposit", booking_case(booking_ref="bk_9"))) == ["deposit_booking_mismatch"]
    cancelled = run("growth.reconcile_booking_deposit", booking_case(booking_status="cancelled"))
    assert cancelled["decision"] == "closed" and codes(cancelled, "review") == ["refund_decision_required"]
    assert codes(run("growth.reconcile_booking_deposit", booking_case(scope=False)), "review") == ["scope_not_confirmed"]
    assert codes(run("growth.reconcile_booking_deposit", booking_case(), deposit_pct_max=40)) == ["deposit_out_of_range"]


def quote_case(**overrides):
    case = {"quote_ref": "q_1", "currency": "USD", "tax_pct": "7.5", "quoted_total_minor": 10_696, "deposit_pct": 25,
            "valid_until": (NOW + timedelta(days=7)).isoformat(), "site_evidence_refs": ["photo:1"],
            "lines": [{"kind": "labour", "description": "Fit", "quantity": "1.5", "unit_minor": 5333},
                      {"kind": "materials", "description": "Valve", "quantity": 1, "unit_minor": 2000}]}
    return {**case, **overrides}


def test_quotes_are_recomputed_from_their_lines_and_final_invoices_need_evidence():
    wrong = run("growth.check_service_quote_and_deposit", quote_case())
    # 1.5 h at 53.33 rounds half up to 80.00; tax at 7.5% on 100.00 is 7.50.
    assert wrong["lines"][0]["amount_minor"] == 8000 and wrong["subtotal_minor"] == 10_000
    assert wrong["tax_minor"] == 750 and wrong["total_minor"] == 10_750 and codes(wrong) == ["quote_total_mismatch"]
    exact = run("growth.check_service_quote_and_deposit", quote_case(quoted_total_minor=10_750))
    assert exact["status"] == "pass" and exact["deposit_minor"] == 2687 and exact["balance_minor"] == 8063
    done = run("growth.check_service_quote_and_deposit", quote_case(quoted_total_minor=10_750, job_status="completed"))
    assert codes(done) == ["completion_evidence_missing"]
    expired = quote_case(quoted_total_minor=10_750, valid_until=(NOW - timedelta(days=1)).isoformat(), site_evidence_refs=[])
    assert set(codes(run("growth.check_service_quote_and_deposit", expired), "review")) == {"quote_expired", "site_evidence_missing"}


def test_box_cycles_never_ship_unpaid_and_list_credits_and_churn_for_review():
    def member(ref, state="active", pay="paid", ship="unfulfilled", skips=0):
        return {"subscriber_ref": ref, "state": state, "payment_status": pay, "fulfilment_status": ship, "consecutive_skips": skips}

    case = {"cycle_ref": "2026-12", "ship_by": (NOW - timedelta(days=1)).isoformat(), "payment_source": src(),
            "fulfilment_source": src(),
            "subscribers": [member("a"), member("b", pay="failed"), member("c", ship="shipped", pay="failed"),
                            member("d", state="skipped", skips=3), member("e", ship="delivered")]}
    result = run("growth.reconcile_box_cycle", case)
    assert result["lists"]["ship"] == ["a"] and result["lists"]["hold_payment"] == ["b"]
    assert result["lists"]["shipped_unpaid"] == ["c"] and result["lists"]["credit_due"] == ["d"]
    assert codes(result) == ["shipped_unpaid"] and result["contacted"] == 0
    assert set(codes(result, "review")) == {"credit_or_refund_due", "late_fulfilment", "churn_risk"}
    with pytest.raises(ValidationError):
        run("growth.reconcile_box_cycle", {**case, "subscribers": [member("a"), member("a")]})


# --- Shared source checks and the graph step ---------------------------------------------------

def test_future_dated_and_synthetic_facts_never_pass():
    future = run("apparel.check_sample_approval_gate", {**bulk(APPROVED), "source": {**src(), "observed_at": (NOW + timedelta(hours=2)).isoformat()}})
    assert codes(future, "review") == ["future_dated_input"]
    synthetic = run("apparel.check_sample_approval_gate", {**bulk(APPROVED), "source": src(basis="synthetic")})
    assert codes(synthetic, "review") == ["synthetic_input"]


def test_unknown_fields_and_bad_values_are_refused():
    with pytest.raises(ValidationError):
        run("apparel.check_sample_approval_gate", {**bulk(APPROVED), "override": True})
    with pytest.raises(ValidationError):
        run("growth.allocate_box_bom_stock", box(subscribers=[{"subscriber_ref": "s1", "variant": "ghost", "state": "active"}]))


def context(facts, config):
    return StepContext(tenant_id="org_x", run_id="run_x", automation_id="aut_x", skill_id="s", skill_version="1",
                       skill_actions=(), mode="shadow", node_id="n", step_id="st", policy_id=None, source_event_id="e",
                       input={"facts": facts}, state={}, config=config, connections={})


def test_the_graph_step_reads_guardrails_from_server_config_never_the_case():
    load_domain()
    step = DOMAIN_FUNCTIONS["marketplaces.detect_supplier_margin_drift"]
    node = Node(id="n", primitive="domain", params={"fn": "marketplaces.detect_supplier_margin_drift"})
    blocked = step(context(margin_case(supplier_quote_source=src(timedelta(minutes=1))), {"guardrails": {"min_net_margin_pct": 30}}), node)
    assert blocked.branch == "blocked" and blocked.model_identifier.startswith("deterministic:")
    smuggled = step(context({**margin_case(), "guardrails": {"min_net_margin_pct": 0}}, {"guardrails": {"min_net_margin_pct": 30}}), node)
    assert smuggled.kind == "fail" and "guardrails" in smuggled.error
    bad_config = step(context(margin_case(), {"guardrails": {"min_net_margin_pct": 500}}), node)
    assert bad_config.kind == "fail"


# --- Hard constraints for the expert skills ----------------------------------------------------

def stops(slug, facts):
    return [s["code"] for s in constraints.evaluate(slug, regulated=False, text="", facts=facts).stops]


def test_bulk_orders_without_a_sample_are_stopped_whatever_the_draft_says():
    facts = {"action": "purchase_order_submit", "archetype": "clothing_streetwear_brand", "sample_approved": "yes"}
    assert stops("apparel_techpack_and_sample_gate", facts) == ["bulk_moq_without_sample"]
    assert stops("apparel_techpack_and_sample_gate", {**facts, "sample_approved": True}) == []


def test_margin_floor_and_unknown_margins_stop_publication():
    base = {"action": "product_publish", "margin_floor_pct": 25}
    assert stops("dropship_margin_and_fraud_guard", {**base, "net_margin_pct": "18.5"}) == ["margin_below_floor"]
    assert stops("dropship_margin_and_fraud_guard", base) == ["margin_unknown"]
    assert stops("dropship_margin_and_fraud_guard", {**base, "net_margin_pct": 31}) == []
    assert stops("dropship_margin_and_fraud_guard", {**base, "net_margin_pct": True}) == ["margin_unknown"]


def test_inventory_updates_keep_the_buffer_and_change_quantity_only():
    updates = [{"sku": "A", "channel": "etsy", "quantity": 9, "available": 10, "buffer": 2},
               {"sku": "B", "channel": "etsy", "quantity": 1, "available": 5, "buffer": 2, "price": 1},
               {"sku": "C", "channel": "etsy", "quantity": 1}]
    assert stops("marketplace_inventory_sync_and_killswitch", {"inventory_updates": updates}) == [
        "safety_stock_floor", "not_quantity_only", "inventory_update_unchecked"]


def test_refunds_campaigns_bulk_edits_and_big_orders_need_the_owner():
    facts = {"refund_minor": 50_000, "refund_threshold_minor": 20_000, "live_campaign_send": True, "price_edit_count": 12,
             "live_order_total_minor": 90_000}
    found = constraints.evaluate("subscription_box_bom_and_churn", regulated=False, text="", facts=facts)
    assert found.preserved["approval_gates"] == ["refund_above_threshold", "live_campaign_send", "bulk_price_edit",
                                                 "live_order_above_budget"]
    assert stops("subscription_box_bom_and_churn", {"refund_minor": 100, "refund_threshold_minor": 20_000}) == []


def test_access_counts_as_revoked_only_after_a_provider_readback():
    assert stops("course_cohort_lifecycle_ops", {"access_revocation": {"status": "revoked", "basis": "owner_supplied"}}) == [
        "revocation_unverified"]
    assert stops("course_cohort_lifecycle_ops", {"access_revocation": {"status": "active", "refund_status": "succeeded"}}) == [
        "revocation_pending"]
    assert stops("course_cohort_lifecycle_ops", {"access_revocation": {"status": "revoked", "basis": "provider_readback"}}) == []
