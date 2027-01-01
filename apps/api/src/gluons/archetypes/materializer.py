"""Turns a finished discovery into a launch plan, a scoped setup session and paused automations.

All of it happens in one tenant transaction, so an owner never sees half a blueprint. Nothing
here contacts a provider or authorizes an action: automations are created ready but not
running, and each one still needs its own signed owner policy before it can act.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import audit, setup_sessions
from gluons.archetypes import recommender, storefront
from gluons.archetypes.catalog import Archetype, DomainConstraints, get_catalog
from gluons.authz import Principal
from gluons.config import get_settings
from gluons.core import GluonsError, conflict, new_id, utcnow
from gluons.db.models import Automation, Connection, DiscoverySession, LaunchPlan, Organization
from gluons.db.session import tenant_tx
from gluons.discovery_sessions import _load, _owner, discovery_profile, render
from gluons.launch import FULFILLMENT_MODELS
from gluons.providers import catalog as providers
from gluons.question_chains import get_chains
from gluons.runtime import lifecycle

# How an owner's answer combines with an archetype's own guardrail. Answers can tighten a
# protective limit but never loosen it; owner-set targets simply replace the default.
FLOORS = frozenset({"min_gross_margin_pct", "min_net_margin_pct", "inventory_safety_buffer", "reserve_buffer_pct", "deposit_pct_min"})
CEILINGS = frozenset({"max_supplier_cost_drift_pct", "max_inventory_sync_lag_minutes", "refund_approval_threshold_usd",
                      "max_launch_skus", "speed_to_lead_minutes", "deposit_pct_max"})
REQUIRED_FLAGS = frozenset({"moq_sample_required", "daily_capacity_required", "access_revocation_readback_required",
                            "separate_bom_required"})
INVENTORY_TO_FULFILLMENT = {"bulk_inventory": "inventory", "pod_or_dropship": "dropship"}
ACTIVATION_STATE = "paused_pending_owner_approval"
NOTICE = ("This blueprint authorizes nothing. Connecting a provider grants no permission to act; each automation stays "
          "off until you sign a policy for it, and shadow or replay trials never write to a provider.")


def merge_guardrails(archetype: Archetype, answered: dict[str, Any]) -> dict[str, Any]:
    base = archetype.domain_constraints.model_dump(exclude_none=True)
    merged = dict(base)
    for name, value in answered.items():
        current = base.get(name)
        if current is None:
            merged[name] = value
        elif name in FLOORS:
            merged[name] = max(current, value)
        elif name in CEILINGS:
            merged[name] = min(current, value)
        elif name in REQUIRED_FLAGS:
            merged[name] = bool(current) or bool(value)
        else:
            merged[name] = value
    return DomainConstraints.model_validate(merged).model_dump(exclude_none=True)


def _targets(row: DiscoverySession) -> dict[str, Any]:
    """Every plan field the owner's answers set, in answer order; a later answer wins."""
    chains = get_chains()
    resolved: dict[str, Any] = {}
    for answer in row.answers_json:
        question = chains.get(answer["chain_id"]).question(answer["question_id"])
        if question is not None:
            resolved.update(question.targets(answer["value"]))
    return resolved


def choose_providers(archetype: Archetype, profile: recommender.DiscoveryProfile | None,
                     targets: dict[str, Any]) -> dict[str, dict[str, Any]]:
    stack = {area: {"primary": choice.primary, "alternatives": list(choice.alternatives), "also_uses": list(choice.also_uses),
                    "source": "archetype_default", "why": choice.why}
             for area, choice in archetype.recommended_providers.items()}
    if profile is not None:
        for slug in recommender.score(profile, archetype)["reroute_providers"]:
            info = providers.get(slug)
            for area in info.areas if info else ():
                if area in stack:
                    stack[area].update(primary=slug, source="regional_guidance")
    for target, value in targets.items():
        if not target.startswith("providers."):
            continue
        area = target.removeprefix("providers.")
        chosen = list(value) if isinstance(value, list) else [value]
        entry = stack.setdefault(area, {"primary": chosen[0], "alternatives": [], "also_uses": [], "why": None})
        entry.update(primary=chosen[0], source="owner_answer")
        entry["also_uses"] = [*chosen[1:], *(slug for slug in entry["also_uses"] if slug not in chosen)]
    for entry in stack.values():
        entry["alternatives"] = [slug for slug in entry["alternatives"] if slug != entry["primary"] and slug not in entry["also_uses"]]
        entry["also_uses"] = [slug for slug in entry["also_uses"] if slug != entry["primary"]]
    return stack


def setup_areas(archetype: Archetype, stack: dict[str, dict[str, Any]]) -> list[str]:
    """The archetype's required areas, plus any area the owner chose a provider for."""
    areas = list(archetype.required_setup_areas)
    areas.extend(area for area, entry in stack.items() if entry.get("source") == "owner_answer" and area not in areas)
    return areas


def _checklist(archetype: Archetype) -> list[dict[str, Any]]:
    items = []
    for phase, label, milestones in archetype.thirty_day_roadmap.phases():
        for milestone in milestones:
            requires = (f"setup_area:{milestone.setup_area}" if milestone.setup_area
                        else f"skill:{milestone.skill}" if milestone.skill else "owner_action")
            items.append({"id": milestone.id, "title": milestone.title, "requires": requires, "status": "pending",
                          "phase": phase, "phase_label": label, "setup_area": milestone.setup_area, "skill": milestone.skill})
    return items


def _trigger(archetype: Archetype, skill_id: str, plan_id: str) -> dict[str, Any]:
    trigger = next((t for t in archetype.automation_triggers if t.skill == skill_id), None)
    base = {"initial_state": ACTIVATION_STATE, "launch_plan_id": plan_id, "archetype_id": archetype.id}
    if trigger is None:
        return {"kind": "manual", **base}
    if trigger.kind == "schedule":
        return {"kind": "interval", "seconds": trigger.interval_seconds, "trigger_id": trigger.id, **base}
    if trigger.kind == "provider_webhook":
        return {"kind": "provider_event", "provider": trigger.provider, "event_types": list(trigger.event_types),
                "trigger_id": trigger.id, **base}
    return {"kind": "manual", "trigger_id": trigger.id, **base}


def _connected(session: Session) -> set[str]:
    rows = session.execute(select(Connection.provider).where(Connection.status == "connected",
                                                             Connection.disconnected_at.is_(None))).scalars()
    return set(rows)


def _origin() -> str:
    return get_settings().public_web_url.rstrip("/")


def _connections(session: Session, areas: list[str], stack: dict[str, dict[str, Any]], setup_id: str) -> list[dict[str, Any]]:
    connected = _connected(session)
    result = []
    for area in areas:
        entry = stack.get(area)
        if entry is None:
            continue
        info = providers.get(entry["primary"])
        assert info is not None
        if entry["primary"] in connected:
            status = "connected"
        elif info.kind == "recommendation_only":
            status = "manual_setup"
        elif info.kind == "bridge":
            status = "manual_bridge"
        elif info.kind == "simulator_only":
            status = "simulation_only"
        else:
            status = "not_connected"
        result.append({
            "area": area, "provider": info.id, "display_name": info.display_name, "kind": info.kind, "auth": info.auth,
            "status": status, "connector_available": providers.connector_available(info.id),
            "simulator_available": providers.simulator_available(info.id), "notice": info.notice,
            "alternatives": entry["alternatives"], "also_uses": entry["also_uses"], "source": entry.get("source"),
            "owner_url": f"{_origin()}/providers/{info.id}?setup={setup_id}",
        })
    return result


def _result(session: Session, principal: Principal, row: DiscoverySession) -> dict[str, Any]:
    stored = row.materialization
    plan = session.get(LaunchPlan, row.launch_plan_id)
    if plan is None:
        raise conflict("The launch plan for this discovery no longer exists.")
    automations = session.execute(select(Automation).where(Automation.id.in_(stored["automation_ids"]))).scalars().all()
    by_id = {a.id: a for a in automations}
    origin = _origin()
    first = stored.get("first_dry_run_automation_id")
    first_run = None
    if first and first in by_id:
        automation = by_id[first]
        first_run = {
            "automation_id": automation.id, "skill_id": automation.skill_id, "mode": "shadow", "environment": "simulator",
            "tool": "start_trial", "expected_version": automation.version,
            "instruction": "Run a shadow trial first. It performs zero external writes and needs no provider permission.",
        }
    return {
        "discovery_session_id": row.id, "launch_plan_id": plan.id, "setup_session_id": stored["setup_session_id"],
        "archetype_id": plan.archetype_id, "stage": plan.stage, "goal": plan.goal,
        "owner_web_setup_urls": {
            "blueprint": f"{origin}/blueprint/{plan.id}",
            "storefront": f"{origin}/store/{plan.id}",
            "setup": f"{origin}/setup?session={stored['setup_session_id']}",
            "providers": {item["area"]: item["owner_url"] for item in stored["connections"]},
        },
        "next_required_connections": stored["connections"],
        "first_executable_dry_run": first_run,
        "automations": [{"id": a.id, "skill_id": a.skill_id, "name": a.name, "status": a.status, "version": a.version,
                         "trigger": {k: v for k, v in a.trigger.items() if k not in {"launch_plan_id", "archetype_id"}},
                         "activation_state": ACTIVATION_STATE if a.status in {"draft", "configuring", "ready"} else a.status}
                        for a in (by_id[i] for i in stored["automation_ids"] if i in by_id)],
        "checklist": plan.checklist,
        "guardrails": plan.state.get("guardrails", {}),
        "providers": plan.state.get("providers", {}),
        "setup_areas": stored["setup_areas"],
        "storefront": storefront.preview(plan, session.get(Organization, principal.tenant_id).name),
        "evidence": {"basis": "owner_answers_and_catalog_guidance", "measured": False, "environment": "planning_only"},
        "notice": NOTICE,
    }


def _plan_fields(archetype: Archetype, targets: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {"fulfillment_model": INVENTORY_TO_FULFILLMENT.get(archetype.inventory_profile),
                              "product_category": archetype.display_name}
    for target, value in targets.items():
        if target.startswith("plan."):
            fields[target.removeprefix("plan.")] = value
    if fields.get("fulfillment_model") not in FULFILLMENT_MODELS:
        fields["fulfillment_model"] = None
    if fields.get("budget_usd") is not None:
        fields["budget_usd"] = Decimal(str(fields["budget_usd"]))
    if isinstance(fields.get("product_category"), str):
        fields["product_category"] = fields["product_category"][:200]
    return fields


def materialize(principal: Principal, discovery_id: str) -> dict[str, Any]:
    _owner(principal, "launch:write")
    principal.require("automations:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _load(session, principal, discovery_id, lock=True)
        if row.status == "materialized":
            return _result(session, principal, row)
        if row.status != "ready_to_materialize":
            view = render(session, principal, row)
            raise GluonsError("DISCOVERY_INCOMPLETE", "Answer the remaining discovery questions before creating the plan.",
                              status=409, details={"status": view["status"], "question": view["question"]})
        if row.expires_at <= utcnow():
            raise conflict("This discovery expired. Start a new one.")
        archetype = get_catalog().get(row.archetype_id or "")
        targets = _targets(row)
        profile = discovery_profile(row)
        guardrails = merge_guardrails(archetype, {k.removeprefix("guardrails."): v for k, v in targets.items()
                                                  if k.startswith("guardrails.")})
        stack = choose_providers(archetype, profile, targets)
        areas = setup_areas(archetype, stack)
        fields = _plan_fields(archetype, targets)
        preferences = {k.removeprefix("preferences."): v for k, v in targets.items() if k.startswith("preferences.")}
        country = fields.get("country")
        target_market = targets.get("profile.target_market", "domestic")
        payment_preference = profile.payment_preference if profile is not None else "undecided"
        advisory = recommender.advisory(country, target_market, payment_preference, [archetype]) if country else None
        now = utcnow()
        plan = session.execute(select(LaunchPlan).where(LaunchPlan.discovery_session_id == row.id)).scalar_one_or_none()
        if plan is None:
            plan = LaunchPlan(id=new_id("lpl"), tenant_id=principal.tenant_id, created_by=principal.actor_id,
                              created_via=principal.via, created_at=now, version=1, discovery_session_id=row.id)
            session.add(plan)
        else:
            plan.version += 1
        plan.goal = f"Launch a {archetype.display_name.lower()}" + (
            f": {preferences['core_deliverable']}" if isinstance(preferences.get("core_deliverable"), str) else "")
        plan.archetype_id = archetype.id
        plan.country = fields.get("country")
        plan.product_category = fields.get("product_category")
        plan.budget_usd = fields.get("budget_usd")
        plan.fulfillment_model = fields.get("fulfillment_model")
        plan.stage = "BLUEPRINT_MATERIALIZED"
        plan.checklist = _checklist(archetype)
        plan.updated_at = now
        session.flush()
        setup = setup_sessions.create_blueprint_setup(
            session, principal, launch_plan_id=plan.id, archetype_id=archetype.id, setup_areas=areas,
            required_providers={area: stack[area]["primary"] for area in areas if area in stack})
        automations = []
        for skill_id in archetype.skill_bundle:
            automations.append(lifecycle.create_in_session(
                session, principal, skill_id=skill_id, name=None, trigger=_trigger(archetype, skill_id, plan.id),
                config={"guardrails": guardrails}))
        connections = _connections(session, areas, stack, setup["id"])
        plan.state = {
            "archetype": {"id": archetype.id, "version": archetype.version, "display_name": archetype.display_name},
            "discovery_session_id": row.id,
            "question_chains": sorted({(a["chain_id"]) for a in row.answers_json}),
            "preferences": preferences,
            "guardrails": guardrails,
            "providers": stack,
            "setup_areas": areas,
            "skill_bundle": list(archetype.skill_bundle),
            "automation_ids": [a.id for a in automations],
            "setup_session_id": setup["id"],
            "risk_warnings": [w.model_dump() for w in archetype.risk_warnings],
            "acknowledged_warnings": list(row.warnings_acknowledged_json),
            "budget_basis": "owner_capital_band" if fields.get("budget_usd") is not None else None,
            "payment_rail": (recommender.payment_rail(country, archetype.business_model, target_market, payment_preference)
                             if country else None),
            "india_global_advisory": advisory,
            "evidence": {"basis": "owner_answers_and_catalog_guidance", "measured": False},
        }
        row.status, row.launch_plan_id = "materialized", plan.id
        row.materialization = {
            "setup_session_id": setup["id"], "automation_ids": [a.id for a in automations], "setup_areas": areas,
            "connections": connections, "first_dry_run_automation_id": automations[0].id if automations else None,
            "materialized_at": now.isoformat(),
        }
        row.version += 1
        row.updated_at = now
        audit.record(session, tenant_id=principal.tenant_id, category="launch", event_type="blueprint.materialized", actor=principal,
                     resource_type="launch_plan", resource_id=plan.id,
                     data={"archetype_id": archetype.id, "discovery_session_id": row.id, "setup_session_id": setup["id"],
                           "automation_ids": [a.id for a in automations], "activation_state": ACTIVATION_STATE})
        session.flush()
        return _result(session, principal, row)
