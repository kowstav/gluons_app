"""The 13 expert packages: graph shape, deterministic evaluations and the durable runtime agreeing with them.

Evaluations here are local and provider-free. They certify the rule graph, never a provider integration:
every package stays draft-only and its planned provider operations are recorded as `not_executed`.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from gluons.archetypes.catalog import get_catalog
from gluons.db.models import ActionReceipt, Automation, Run
from gluons.db.session import tenant_tx
from gluons.providers import catalog as providers
from gluons.runtime import lifecycle, worker
from gluons.skills.domain.verdicts import RULES
from gluons.skills.evaluations import resolve_times, rule_suite, walk
from gluons.skills.registry import get_registry

EXPERT_SLUGS = {
    "apparel_techpack_and_sample_gate", "dropship_margin_and_fraud_guard", "pod_seasonal_cutoff_and_compliance",
    "course_cohort_lifecycle_ops", "digital_product_mor_and_license_ops", "agency_single_link_intake_and_retainer",
    "local_service_dispatch_and_quote", "micro_saas_onboarding_and_dunning", "newsletter_flywheel_and_sponsorship_ops",
    "marketplace_inventory_sync_and_killswitch", "food_catering_triage_and_cutoff", "subscription_box_bom_and_churn",
    "india_crossborder_export_compliance",
}
SKILLS_DIR = Path(__file__).resolve().parents[3] / "packages" / "skills"


def fixtures(slug: str) -> dict:
    return json.loads((SKILLS_DIR / slug / "evals.json").read_text(encoding="utf-8"))


def test_every_expert_package_is_a_reviewable_draft_only_graph():
    registry = get_registry()
    assert EXPERT_SLUGS <= set(registry.ids())
    for slug in sorted(EXPERT_SLUGS):
        contract = registry.loaded(slug).contract
        nodes = contract.graph.nodes
        assert contract.execution_scope == "draft_only" and not contract.actions
        assert set(contract.activation_modes) == {"historical_replay", "shadow"}
        assert contract.default_policy["allowed_actions"] == [] and contract.default_policy["budget"]["provider_spend_usd"] == 0
        assert nodes[contract.graph.entry].params["fn"] == "expert.screen"
        assert nodes["decide"].branches == {"blocked": "stop_blocked", "needs_review": "review"}
        assert nodes["stop_blocked"].primitive == "escalate" and nodes["review"].primitive == "human_review"
        declared = contract.inputs["properties"]["facts"]["properties"]
        rules = [n for n in nodes.values() if n.params.get("fn") in RULES]
        assert rules, slug
        for node in rules:
            assert node.params["facts_from"] in declared and node.params["optional"] is True
        for op in nodes["decide"].params["planned_operations"]:
            assert op["action_registered"] is False
        for requirement in contract.connectors:
            assert all(providers.get(p) is not None for p in requirement.providers), (slug, requirement.providers)
        assert contract.declared_status == "blocked_by_external_dependency" and contract.blockers


@pytest.mark.parametrize("slug", sorted(EXPERT_SLUGS))
def test_expert_evaluations_pass_without_providers(slug):
    report = rule_suite(slug)
    assert report["passed"], [c for c in report["cases"] if not c["passed"]]
    assert report["provider_calls"] == 0 and report["provider_certification"] is False
    assert len(report["cases"]) >= 4
    statuses = {c["status"] for c in report["cases"]}
    assert "blocked" in statuses and ({"pass", "needs_review"} & statuses)


def test_each_archetype_bundle_carries_its_expert_package():
    bundled = {slug for archetype in get_catalog().all() for slug in archetype.skill_bundle}
    # The India package applies to Indian sellers in any archetype, so no bundle carries it by default.
    assert EXPERT_SLUGS - bundled == {"india_crossborder_export_compliance"}


def run_case(world, slug: str, payload: dict, guardrails: dict) -> Run:
    automation = lifecycle.create(world.owner, skill_id=slug)
    with tenant_tx(world.tenant_id) as session:
        row = session.get(Automation, automation["id"])
        row.config = {**row.config, "guardrails": guardrails}  # As the blueprint materializer writes it.
    automation = lifecycle.get(world.owner, automation["id"])
    lifecycle.start_trial(world.owner, automation["id"], "shadow", automation["version"])
    event = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="expert-case",
                                   payload=payload)
    worker.drain()
    with tenant_tx(world.tenant_id) as session:
        run = session.get(Run, event["run_id"])
        assert not session.scalars(select(ActionReceipt).where(ActionReceipt.run_id == run.id)).all()
        session.expunge(run)
        return run


def codes(decision: dict, kind: str) -> set[str]:
    return {r["code"] for r in decision[f"{kind}_reasons"]}


@pytest.mark.parametrize("slug", sorted(EXPERT_SLUGS))
def test_the_durable_runtime_reaches_the_same_decision_as_the_evaluation(world, slug):
    """Each fixture runs through the real engine in shadow; the outcome and every reason code must match."""
    pack = fixtures(slug)
    skill = get_registry().loaded(slug)
    for fixture in pack["cases"]:
        guardrails = {**pack.get("guardrails", {}), **fixture.get("guardrails", {})}
        now = datetime.now(UTC)
        payload = resolve_times(fixture["input"], now)
        expected = walk(skill, payload, {"guardrails": guardrails}, now)
        run = run_case(world, slug, payload, guardrails)
        assert run.status == "completed", (fixture["id"], run.error)
        assert run.outcome["outcome"] == expected["outcome"], fixture["id"]
        decision = run.state["decision"]
        assert decision["status"] == expected["decision"]["status"], fixture["id"]
        for kind in ("blocked", "review"):
            assert codes(decision, kind) == codes(expected["decision"], kind), (fixture["id"], kind)
        assert decision["external_actions_performed"] == 0 and decision["verified_external_outcome"] is False
        assert {op["status"] for op in decision["planned_operations"]} == {"not_executed"}


def test_a_case_cannot_carry_guardrails_that_loosen_the_blueprint(world):
    case = fixtures("dropship_margin_and_fraud_guard")["cases"][1]["input"]
    low_margin = resolve_times(case["facts"]["margin"], datetime.now(UTC))
    # At the top of the facts it is an undeclared field and is ignored by every rule.
    run = run_case(world, "dropship_margin_and_fraud_guard",
                   {"facts": {"margin": low_margin, "guardrails": {"min_net_margin_pct": 0}}, "source_evidence": ["x"]},
                   {"min_net_margin_pct": 30})
    assert run.state["decision"]["status"] == "blocked"
    assert "margin_below_floor" in codes(run.state["decision"], "blocked")
    assert "screen_review" in codes(run.state["decision"], "review")
    # Inside the case part it is refused outright, and the run fails where the owner can see it.
    run = run_case(world, "dropship_margin_and_fraud_guard",
                   {"facts": {"margin": {**low_margin, "guardrails": {"min_net_margin_pct": 0}}}, "source_evidence": ["x"]},
                   {"min_net_margin_pct": 30})
    assert run.status == "failed" and "marketplaces.detect_supplier_margin_drift" in run.error


def test_acceptance_gates_hold_in_the_runtime(world):
    """Sample gate, margin floor, stock-out pause and refund revocation, as the task list names them."""
    expected = {
        ("apparel_techpack_and_sample_gate", "bulk-without-sample"): ("blocked", "sample_not_approved"),
        ("dropship_margin_and_fraud_guard", "low-margin-blocks-publication"): ("blocked", "margin_below_floor"),
        ("course_cohort_lifecycle_ops", "revocation-claimed-by-hand"): ("blocked", "revocation_unverified"),
        ("course_cohort_lifecycle_ops", "refunded-student-still-enrolled"): ("blocked", "access_after_refund"),
    }
    for (slug, case_id), (status, code) in expected.items():
        pack = fixtures(slug)
        fixture = next(c for c in pack["cases"] if c["id"] == case_id)
        run = run_case(world, slug, resolve_times(fixture["input"], datetime.now(UTC)), pack.get("guardrails", {}))
        assert run.state["decision"]["status"] == status and code in codes(run.state["decision"], "blocked")
        assert run.outcome["outcome"] == "escalated_to_human" and run.outcome["simulated"] is True
    pack = fixtures("marketplace_inventory_sync_and_killswitch")
    fixture = next(c for c in pack["cases"] if c["id"] == "stockout-pauses-channels")
    run = run_case(world, "marketplace_inventory_sync_and_killswitch", resolve_times(fixture["input"], datetime.now(UTC)),
                   pack["guardrails"])
    pauses = run.state["decision"]["results"]["marketplaces.trigger_cross_channel_stockout_pause"]["pauses"]
    assert {(p["channel"], p["quantity"]) for p in pauses} == {("shopify", 0), ("etsy", 0)}
