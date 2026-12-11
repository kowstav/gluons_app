"""The reusable reorder calculation and its pinned, provider-free runtime inputs."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from gluons import data_export, policy
from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Automation, Run, RunEvent
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle, worker
from gluons.skills.domain import reorder
from gluons.skills.domain.reorder import SKILL_ID, ReorderRules, StockSnapshot, evaluate
from gluons.skills.registry import get_registry

FIXTURES = json.loads(
    (Path(__file__).resolve().parents[3] / "packages" / "skills" / SKILL_ID / "evals.json").read_text(encoding="utf-8")
)
RULES = ReorderRules.model_validate(FIXTURES["rules"])


def snapshot(case) -> StockSnapshot:
    return StockSnapshot.model_validate({"stock_location": case.get("stock_location", RULES.stock_location),
                                         "observed_at": "2026-11-21T08:00:00Z", "basis": "synthetic", "counts": case["counts"]})


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda case: case["id"])
def test_reorder_reference_case(case):
    [line] = evaluate(RULES, snapshot(case))["rows"]
    assert line == {"sku": "BEANS", "supplier": "Supply Co", **case["expected"]}


def test_reorder_run_keeps_the_rules_captured_at_submission(world):
    automation = lifecycle.create(world.owner, skill_id=SKILL_ID, config={"inventory_rules": RULES.model_dump(mode="json")})
    lifecycle.start_trial(world.owner, automation["id"], "historical_replay", automation["version"])
    submitted = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="inventory-snapshot",
                                       payload=snapshot(FIXTURES["cases"][0]).model_dump(mode="json"))
    with tenant_tx(world.tenant_id) as db:
        # A later edit must not change how an already accepted snapshot is evaluated.
        changed = RULES.model_copy(update={"items": [RULES.items[0].model_copy(update={"unit_cost_minor": 999})]})
        db.get(Automation, automation["id"]).config = {"inventory_rules": changed.model_dump(mode="json")}
    worker.drain()
    with tenant_tx(world.tenant_id) as db:
        run = db.get(Run, submitted["run_id"])
        assert run.mode == "historical_replay" and run.status == "completed"
        assert run.outcome["reorder_review"]["drafts"][0]["estimated_total_minor"] == 8100
        completed = db.execute(select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.event_type == "run.completed")).scalar_one()
        assert "reorder_review" not in completed.data

    owner = replace(world.owner, session_id="inventory-export-owner")
    [record] = data_export.export_page(owner, "runs")["records"]
    assert record["inventory_rules"]["items"][0]["unit_cost_minor"] == 450
    assert record["inventory_snapshot"]["basis"] == "synthetic"
    assert record["reorder_review"]["drafts"][0]["estimated_total_minor"] == 8100
    [current] = data_export.export_page(owner, "automations")["records"]
    assert current["inventory_rules"]["items"][0]["unit_cost_minor"] == 999


# 1.1.0: stock read from the connected ERP through the gateway. The ERP here is apps/sandbox_erp,
# a labelled simulator serving Frappe's Bin listing; no real ERPNext site is involved.
ERP_RULES = RULES.model_copy(update={"stock_source": "erpnext"})
READ_CASE = {"stock_location": "Warehouse", "observed_at": "2026-12-11T08:00:00Z", "basis": "provider_read"}


@pytest.mark.parametrize("case", FIXTURES["provider_read_cases"], ids=lambda case: case["id"])
def test_reorder_reference_case_from_an_erp_read(case):
    review = evaluate(ERP_RULES, StockSnapshot.model_validate(READ_CASE), case["read"])
    [line] = review["rows"]
    assert line == {"sku": "BEANS", "supplier": "Supply Co", **case["expected"]}
    assert review["basis"] == "provider_read_unverified" and review["stock_source"] == "erpnext"


def test_rules_saved_before_1_1_keep_supplied_counts_and_cases_must_match_the_source():
    legacy = {key: value for key, value in RULES.model_dump(mode="json").items() if key != "stock_source"}
    assert ReorderRules.model_validate(legacy).stock_source == "supplied"
    with pytest.raises(ValueError):
        StockSnapshot.model_validate({**READ_CASE, "counts": [{"sku": "BEANS", "available": 1, "on_order": 0}]})
    with pytest.raises(ValueError):
        StockSnapshot.model_validate({**READ_CASE, "basis": "synthetic"})
    with pytest.raises(Exception, match="basis provider_read"):
        reorder.pin_case({"inventory_rules": ERP_RULES.model_dump(mode="json")}, snapshot(FIXTURES["cases"][0]).model_dump(mode="json"))
    with pytest.raises(Exception, match="Name the ERP"):
        reorder.pin_case({"inventory_rules": legacy}, READ_CASE)


def _erp_automation(world, erp, **bins) -> dict:
    erp.bins(*[{"item_code": sku, "warehouse": "Warehouse", **quantities} for sku, quantities in bins.items()])
    connection_id = world.connect_erp(erp.base)
    return lifecycle.create(world.owner, skill_id=SKILL_ID, config={
        "inventory_rules": ERP_RULES.model_dump(mode="json"), "connections": {"erp": connection_id}})


def _review(world, run_id: str) -> tuple[Run, dict]:
    with tenant_tx(world.tenant_id) as db:
        run = db.get(Run, run_id)
        return run, (run.outcome or {}).get("reorder_review") or {}


def test_a_shadow_trial_reads_erp_stock_once_and_labels_it_unverified(world, erp):
    automation = _erp_automation(world, erp, BEANS={"actual_qty": 12, "ordered_qty": 0, "reserved_qty": 5})
    lifecycle.start_trial(world.owner, automation["id"], "shadow", automation["version"])
    submitted = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="shadow-read",
                                       payload=READ_CASE)
    worker.drain()
    run, review = _review(world, submitted["run_id"])
    assert run.status == "completed", run.error
    assert review["basis"] == "provider_read_unverified" and review["external_actions_performed"] == 0
    assert review["rows"][0] | {"supplier": "Supply Co"} == {"sku": "BEANS", "supplier": "Supply Co", "stock_position": 7,
                                                            "status": "draft", "quantity": 18, "estimated_cost_minor": 8100}
    assert erp.orders() == []


def _supervised(world, automation: dict) -> None:
    with tenant_tx(world.tenant_id, world.user_id) as db:
        proposed = policy.propose(db, world.owner, automation["id"], {"mode": "supervised", "allowed_actions": ["erp.stock.read"]})
        policy.sign(db, world.owner, proposed.id)
    current = lifecycle.get(world.owner, automation["id"])
    lifecycle.activate(world.owner, automation["id"], "supervised", current["version"])


def test_a_supervised_run_confirms_the_read_with_a_second_independent_read(world, erp):
    automation = _erp_automation(world, erp, BEANS={"actual_qty": 4, "ordered_qty": 6, "reserved_qty": 0})
    _supervised(world, automation)
    submitted = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="live-read",
                                       payload=READ_CASE)
    worker.drain()
    run, review = _review(world, submitted["run_id"])
    assert run.status == "completed", run.error
    assert review["basis"] == "provider_read_verified"
    assert review["rows"][0]["status"] == "stock_sufficient" and review["drafts"] == []
    with tenant_tx(world.tenant_id) as db:
        receipt = db.execute(select(ActionReceipt).where(ActionReceipt.run_id == run.id)).scalar_one()
        assert receipt.action == "erp.stock.read" and receipt.verified and receipt.environment == "simulator"
    assert erp.orders() == []


def test_stock_that_moves_between_reads_stops_for_review(world, erp):
    automation = _erp_automation(world, erp, BEANS={"actual_qty": 9, "ordered_qty": 0, "reserved_qty": 0})
    _supervised(world, automation)
    erp.fault(move_stock_after_read={"item_code": "BEANS", "delta": -4})
    submitted = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="moving-read",
                                       payload=READ_CASE)
    worker.drain()
    run, review = _review(world, submitted["run_id"])
    assert run.status != "completed" and review == {}
    with tenant_tx(world.tenant_id) as db:
        receipt = db.execute(select(ActionReceipt).where(ActionReceipt.run_id == run.id)).scalar_one()
        assert not receipt.verified and "BEANS changed between reads" in receipt.warnings


def test_a_draft_saved_on_1_0_still_runs_on_the_compatible_1_1_contract(world):
    automation = lifecycle.create(world.owner, skill_id=SKILL_ID, config={"inventory_rules": RULES.model_dump(mode="json")})
    with tenant_tx(world.tenant_id) as db:
        db.get(Automation, automation["id"]).skill_version = "1.0.0"
    lifecycle.start_trial(world.owner, automation["id"], "historical_replay", lifecycle.get(world.owner, automation["id"])["version"])
    submitted = lifecycle.submit_event(world.tenant_id, automation["id"], source="fixture", source_event_id="legacy-draft",
                                       payload=snapshot(FIXTURES["cases"][0]).model_dump(mode="json"))
    worker.drain()
    run, review = _review(world, submitted["run_id"])
    assert run.status == "completed" and run.skill_version == "1.0.0"
    assert review["basis"] == "synthetic" and review["drafts"][0]["estimated_total_minor"] == 8100
    assert get_registry().get(SKILL_ID, "1.0.0").version == "1.1.0"
    with pytest.raises(GluonsError):
        get_registry().get(SKILL_ID, "0.9.0")
