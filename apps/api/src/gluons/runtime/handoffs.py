"""Hands finished work to a separate review draft in another workflow.

The destination writes nothing: its contract has no write action and it runs in a trial mode. So a link can never carry
authority from one step to the next. The source must have finished cleanly. A stopped, refused, duplicate or unconfirmed
order passes nothing on.
"""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from gluons import audit
from gluons.actions import get_action
from gluons.authz import Principal
from gluons.connectors.erpnext import CreateErpOrder
from gluons.core import GluonsError, conflict, validation_failed
from gluons.db.models import Automation, Organization, Run
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle
from gluons.runtime.state import check_version
from gluons.skills.domain.reorder import SKILL_ID as INVENTORY
from gluons.skills.registry import get_registry

PROCUREMENT = "hardware_procurement"
ORDER_INTAKE = "multichannel_order_entry"
SHIPPING = "outbound_shipping_management"
TARGET_SKILLS = {INVENTORY: PROCUREMENT, ORDER_INTAKE: SHIPPING}
LINKABLE = frozenset({"ready", "trial_shadow", "trial_replay", "paused"})


def _draft_skill(automation: Automation, skill_id: str) -> bool:
    if automation.skill_id != skill_id:
        return False
    try:
        contract = get_registry().get(automation.skill_id, automation.skill_version)
    except GluonsError as error:
        if error.code == "NOT_FOUND":
            return False
        raise
    # A linked trial must write nothing. Reads (inventory_reorder 1.1 reads ERP stock) are allowed.
    return all((spec := get_action(name)) is not None and not spec.is_write for name in contract.actions)


def configure(principal: Principal, automation_id: str, target_id: str | None, expected_version: int) -> dict[str, Any]:
    principal.require("automations:write")
    principal.require("tasks:read")
    principal.require("trials:write")
    from gluons.assist import require_active

    require_active(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        source = lifecycle._load(session, automation_id, lock=True)
        check_version(source.version, expected_version)
        target_skill = TARGET_SKILLS.get(source.skill_id)
        if target_skill is None or (source.skill_id == INVENTORY and not _draft_skill(source, INVENTORY)):
            raise validation_failed("A trial handoff must start from inventory reorder or multichannel order intake.")
        if target_id is not None:
            target = lifecycle._load(session, target_id)
            if not _draft_skill(target, target_skill):
                raise validation_failed(f"Select a {target_skill.replace('_', ' ')} draft automation for this handoff.")
            # Working automations may hand on what they finished. The destination has to be a draft or a trial.
            if source.status not in LINKABLE | {"active"} or target.status not in LINKABLE:
                raise conflict("Link automations that are ready, in trial, or paused.")
        if source.trial_handoff_target_id != target_id:
            source.trial_handoff_target_id = target_id
            source.version += 1
            audit.record(session, tenant_id=principal.tenant_id, category="automation",
                         event_type="automation.trial_handoff_changed", actor=principal, resource_type="automation",
                         resource_id=source.id, data={"trial_handoff_target_id": target_id})
        return lifecycle.serialize(source)


def on_completed(session: Session, run: Run, outcome: dict[str, Any]) -> dict[str, Any] | None:
    """Enqueue at most one destination run in the source completion transaction."""
    target_skill = TARGET_SKILLS.get(run.skill_id)
    if target_skill is None:
        return None
    working = run.mode in lifecycle.LIVE_MODES
    source = session.get(Automation, run.automation_id)
    if source is None or source.trial_handoff_target_id is None:
        return None
    result: dict[str, Any] = {"target_automation_id": source.trial_handoff_target_id, "status": "skipped"}
    if source.skill_id != run.skill_id or source.mode != run.mode or source.status != ("active" if working else lifecycle.TRIAL_MODES[run.mode]):
        return {**result, "reason": "source_inactive" if working else "source_trial_inactive"}
    org = session.get(Organization, run.tenant_id)
    if org is None or org.emergency_stop_at is not None or org.deleted_at is not None:
        return {**result, "reason": "business_stopped"}
    facts = _inventory_facts(outcome) if run.skill_id == INVENTORY else _written_order_facts(run) if working else _shipping_facts(run, outcome)
    if isinstance(facts, str):
        return {**result, "reason": facts}
    target = session.get(Automation, source.trial_handoff_target_id, with_for_update=True)
    if target is None or not _draft_skill(target, target_skill):
        return {**result, "reason": "target_unavailable"}
    # Confirmed work goes to a shadow draft. A trial goes to a trial in the same mode.
    wanted = "shadow" if working else run.mode
    if target.mode != wanted or target.status != lifecycle.TRIAL_MODES[wanted]:
        return {**result, "reason": "target_trial_inactive_or_mode_mismatch"}
    payload = {"facts": facts, "source_evidence": [run.id]}
    queued = lifecycle._insert_run(session, target, source=lifecycle.TRIAL_HANDOFF_SOURCE,
                                   source_event_id=f"{lifecycle.TRIAL_HANDOFF_EVENT_PREFIX}{run.id}",
                                   payload=payload, state={"source_trial_run_id": run.id},
                                   actor=lifecycle.TRIAL_HANDOFF_SOURCE, exact_retry=True)
    return {**result, "status": "queued", "run_id": queued["run_id"]}


def _inventory_facts(outcome: dict[str, Any]) -> dict[str, Any] | str:
    review = outcome.get("reorder_review")
    if not isinstance(review, dict) or review.get("items_needing_review") != 0:
        return "inventory_review_required"
    if not review["drafts"]:
        return "no_reorder_drafts"
    bom = [{"part_number": line["sku"], "quantity": line["quantity"], "supplier": draft["supplier"],
            "estimated_total_minor": line["estimated_cost_minor"]}
           for draft in review["drafts"] for line in draft["lines"]]
    return {"bom": bom, "currency": review["currency"], "inventory_basis": review["basis"],
            "cost_basis": "configured_unit_estimates"}


def _written_order_facts(run: Run) -> dict[str, Any] | str:
    """Only an order that was read back from the ERP counts as one to ship."""
    written = run.state.get("erp_order") or {}
    if not written.get("verified") or not written.get("provider_object_id"):
        return "order_not_confirmed"
    try:
        order = CreateErpOrder.model_validate(run.state.get("erp_payload"))
    except ValidationError:
        return "order_draft_unavailable"
    return {"order_basis": "confirmed_order_record", "order_record": written["provider_object_id"], "currency": order.currency,
            "requested_delivery_date": order.delivery_date, "order_lines": [{"sku": item.sku, "quantity": item.quantity} for item in order.items]}


def _shipping_facts(run: Run, outcome: dict[str, Any]) -> dict[str, Any] | str:
    if outcome.get("outcome") != "shadow_would_create_order" or outcome.get("simulated") is not True:
        return "order_review_required"
    try:
        order = CreateErpOrder.model_validate(run.state.get("erp_payload"))
    except ValidationError:
        return "order_draft_unavailable"
    return {"order_basis": "order_trial_draft", "currency": order.currency, "requested_delivery_date": None if run.state.get("delivery_assumed") else order.delivery_date,
            "order_lines": [{"sku": item.sku, "quantity": item.quantity} for item in order.items]}
