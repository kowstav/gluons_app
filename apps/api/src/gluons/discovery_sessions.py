"""Business discovery: a server-held cursor through the question chains.

Assistants relay the exact question returned here. An answer is accepted only for the
question the cursor is on; anything else is refused with the question that must be asked
instead. Risky answers raise their warning before they are saved, and a warning that needs
acknowledgement keeps the answer unsaved until the owner acknowledges it.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from gluons import audit
from gluons.archetypes import recommender
from gluons.archetypes.catalog import get_catalog
from gluons.authz import Principal, Role
from gluons.core import GluonsError, conflict, forbidden, new_id, not_found, utcnow, validation_failed
from gluons.db.models import DiscoverySession, Organization
from gluons.db.session import tenant_tx
from gluons.question_chains import ChainError, Question, QuestionChain, get_chains
from gluons.runtime.state import check_version

SESSION_TTL = timedelta(days=30)
MAX_OPEN_SESSIONS = 20
OPEN = ("in_progress", "ready_to_materialize")
NOTICE = "Discovery answers are planning input. They grant no provider access, spending or business actions."


def _owner(principal: Principal, permission: str) -> None:
    """The business owner, in Gluons Web or through their own connected assistant."""
    if principal.kind == "user":
        if not principal.user_id or not principal.session_id:
            raise forbidden("Sign in to Gluons Web to plan a business.")
    elif principal.kind != "assistant" or not principal.user_id or not principal.binding_id:
        raise forbidden("Only the business owner can plan a new business.")
    if principal.role != Role.OWNER:
        raise forbidden("Only the business owner can plan a new business.")
    principal.require("plans:read")
    principal.require(permission)


def _load(session: Session, principal: Principal, discovery_id: str, *, lock: bool = False) -> DiscoverySession:
    row = session.get(DiscoverySession, discovery_id, with_for_update=lock)
    if row is None or row.principal_id != principal.user_id:
        raise not_found("Discovery session")
    return row


def _expired(row: DiscoverySession, now: datetime | None = None) -> bool:
    return row.status != "materialized" and row.expires_at <= (now or utcnow())


def facts(row: DiscoverySession) -> dict[str, Any]:
    return {answer["field"]: answer["value"] for answer in row.answers_json}


def _answered(row: DiscoverySession, chain_id: str) -> set[str]:
    return {answer["question_id"] for answer in row.answers_json if answer["chain_id"] == chain_id}


def _chain(row: DiscoverySession) -> QuestionChain:
    return get_chains().get(row.chain_id)


def _profile_values(row: DiscoverySession) -> dict[str, Any]:
    chains = get_chains()
    profile: dict[str, Any] = {}
    for answer in row.answers_json:
        question = chains.get(answer["chain_id"]).question(answer["question_id"])
        if question is None:
            continue
        for target, value in question.targets(answer["value"]).items():
            if target.startswith("profile."):
                profile[target.removeprefix("profile.")] = value
    return profile


def discovery_profile(row: DiscoverySession) -> recommender.DiscoveryProfile | None:
    """The owner's stated profile, when discovery asked enough to build one."""
    values = _profile_values(row)
    if not {"capital_band", "weekly_hours", "country"} <= values.keys():
        return None
    return recommender.DiscoveryProfile.model_validate(values)


def _choices(row: DiscoverySession, question: Question) -> list[dict[str, Any]]:
    static = [choice.view() for choice in question.choices]
    if question.dynamic_choices == "archetypes":
        catalog = get_catalog()
        dynamic = [{"id": a.id, "label": a.display_name, "description": a.tagline, "badge": a.category}
                   for a in sorted(catalog.all(), key=lambda item: item.display_name)]
        return dynamic + static
    if question.dynamic_choices == "recommendations":
        dynamic = []
        for item in row.recommended_archetypes_json.get("recommendations", []):
            days = item["time_to_first_revenue_days"]["typical"]
            dynamic.append({
                "id": item["archetype_id"], "label": f"#{item['rank']} {item['display_name']}",
                "description": (f"Fit {item['score']}/100. About ${item['capital_usd']['recommended']:,} to start; "
                                f"first revenue typically in {days} days."),
                "badge": "Best fit" if item["rank"] == 1 else None,
            })
        return dynamic + static
    return static


def _suggested(session: Session, principal: Principal, question: Question) -> str | None:
    if question.suggest_from != "passport_country":
        return None
    org = session.get(Organization, principal.tenant_id)
    country = getattr(org, "country", None)
    return country if isinstance(country, str) and len(country) == 2 and country.isalpha() else None


def _question_view(session: Session, principal: Principal, row: DiscoverySession, question: Question) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": question.id, "prompt": question.prompt, "help": question.help, "input_type": question.input_type,
        "choices": _choices(row, question),
    }
    if question.input_type == "multi_choice":
        view.update(min_selected=question.min_selected, max_selected=question.max_selected or len(view["choices"]))
    if question.input_type == "number":
        view.update(min=question.min, max=question.max, integer=question.integer, unit=question.unit)
    if question.input_type == "text":
        view.update(max_length=question.max_length, format=question.format)
        suggestion = _suggested(session, principal, question)
        if suggestion:
            view["suggested_value"] = suggestion
    return view


def _progress(row: DiscoverySession) -> dict[str, Any]:
    chain = _chain(row)
    known = facts(row)
    answered = _answered(row, chain.chain_id)
    remaining = 0 if row.current_question_id is None else chain.remaining_estimate(known, answered)
    return {"answered_count": len(row.answers_json), "stage_answered_count": len(answered),
            "remaining_estimate": remaining, "stage": row.stage}


def _next_step(row: DiscoverySession, status: str) -> dict[str, Any]:
    if status == "expired":
        return {"tool": "start_business_discovery", "instruction": "This discovery expired. Start a new one."}
    if status == "materialized":
        return {"tool": "get_business_launch_plan", "instruction": "Show the owner the launch plan and the setup links."}
    if status == "ready_to_materialize":
        return {"tool": "materialize_business_blueprint",
                "instruction": "Every question is answered. Ask the owner whether to create the launch plan now."}
    return {"tool": "answer_business_discovery",
            "instruction": "Ask the owner exactly question.prompt and offer only question.choices. Do not add, reword or skip options."}


def render(session: Session, principal: Principal, row: DiscoverySession) -> dict[str, Any]:
    chain = _chain(row)
    status = "expired" if _expired(row) else row.status
    question = chain.question(row.current_question_id) if row.current_question_id and status == "in_progress" else None
    known = facts(row)
    result: dict[str, Any] = {
        "discovery_session_id": row.id, "business": {"id": principal.tenant_id, "name": session.get(Organization, principal.tenant_id).name}, "status": status, "stage": row.stage, "version": row.version,
        "chain": {"id": chain.chain_id, "version": chain.version, "title": chain.title, "summary": chain.summary},
        "archetype_id": row.archetype_id,
        "question": _question_view(session, principal, row, question) if question is not None else None,
        "progress": _progress(row),
        "answers": [{"chain_id": a["chain_id"], "question_id": a["question_id"], "value": a["value"],
                     "prefilled": a.get("prefilled", False)} for a in row.answers_json],
        "warnings_acknowledged": list(row.warnings_acknowledged_json),
        "launch_plan_id": row.launch_plan_id,
        "expires_at": row.expires_at.isoformat(),
        "next_step": _next_step(row, status),
        "notice": NOTICE,
    }
    if row.recommended_archetypes_json:
        result["recommendations"] = row.recommended_archetypes_json
    if known.get("primary_intent") == "existing_business":
        result["existing_business"] = {
            "tool": "start_workflow_setup", "intent": "delegate_workflow",
            "instruction": "To hand an existing workflow to Gluons as well, start a delegate_workflow setup after this plan."}
    return result


def _ensure_recommendations(row: DiscoverySession, question: Question | None) -> None:
    if question is None or question.dynamic_choices != "recommendations" or row.recommended_archetypes_json:
        return
    profile = discovery_profile(row)
    if profile is None:
        raise conflict("Discovery needs capital, weekly hours and country before it can recommend a business.")
    row.recommended_archetypes_json = recommender.recommend(profile, get_catalog(), limit=3)


def _selected_archetype(row: DiscoverySession) -> str | None:
    chains = get_chains()
    catalog = get_catalog()
    selected = None
    for answer in row.answers_json:
        question = chains.get(answer["chain_id"]).question(answer["question_id"])
        if question is not None and question.selects_archetype and catalog.find(answer["value"]) is not None:
            selected = answer["value"]
    return selected


def _advance(row: DiscoverySession) -> None:
    """Moves the cursor to the next applicable question, crossing into the archetype chain when discovery ends."""
    known = facts(row)
    chain = _chain(row)
    question = chain.next_question(known, _answered(row, chain.chain_id))
    if question is None and row.stage == "discovery":
        archetype_id = _selected_archetype(row)
        if archetype_id is None:
            raise conflict("Discovery finished without a chosen business type. Start a new discovery.")
        archetype = get_catalog().get(archetype_id)
        deep_dive = get_chains().get(archetype.question_chain_id)
        row.stage, row.archetype_id = "archetype_deep_dive", archetype.id
        row.chain_id, row.chain_version = deep_dive.chain_id, deep_dive.version
        question = deep_dive.next_question(known, _answered(row, deep_dive.chain_id))
    if question is None:
        row.current_question_id, row.status = None, "ready_to_materialize"
        return
    row.current_question_id = question.id
    _ensure_recommendations(row, question)


def _prune_expired(session: Session, principal: Principal) -> None:
    """Retention: unfinished discovery is kept for 30 days, then removed the next time the owner starts again."""
    session.execute(delete(DiscoverySession).where(
        DiscoverySession.principal_id == principal.user_id, DiscoverySession.status != "materialized",
        DiscoverySession.expires_at <= utcnow()))


def start(principal: Principal, *, archetype_id: str | None = None) -> dict[str, Any]:
    _owner(principal, "launch:write")
    chains = get_chains()
    discovery = chains.discovery
    if archetype_id is not None:
        get_catalog().get(archetype_id)
    now = utcnow()
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _prune_expired(session, principal)
        open_count = session.scalar(select(func.count()).select_from(DiscoverySession).where(
            DiscoverySession.principal_id == principal.user_id, DiscoverySession.status.in_(OPEN)))
        if (open_count or 0) >= MAX_OPEN_SESSIONS:
            raise conflict("You have many unfinished plans. Finish one, or drop one you no longer want, before starting another.")
        row = DiscoverySession(
            id=new_id("dis"), tenant_id=principal.tenant_id, principal_id=principal.user_id, created_via=principal.via,
            stage="discovery", chain_id=discovery.chain_id, chain_version=discovery.version, status="in_progress",
            answers_json=[], warnings_acknowledged_json=[], recommended_archetypes_json={}, materialization={},
            expires_at=now + SESSION_TTL, created_at=now, updated_at=now, version=1,
        )
        if archetype_id is not None:
            # Choosing a business type from the catalog answers the first two questions for the owner.
            row.answers_json = [
                {"chain_id": discovery.chain_id, "question_id": "q_primary_intent", "field": "primary_intent",
                 "value": "known_idea", "answered_at": now.isoformat(), "callouts": [], "prefilled": True},
                {"chain_id": discovery.chain_id, "question_id": "q_known_archetype", "field": "known_archetype",
                 "value": archetype_id, "answered_at": now.isoformat(), "callouts": [], "prefilled": True},
            ]
        _advance(row)
        session.add(row)
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="launch", event_type="discovery.started", actor=principal,
                     resource_type="discovery_session", resource_id=row.id,
                     data={"chain_id": discovery.chain_id, "chain_version": discovery.version, "archetype_id": archetype_id})
        return render(session, principal, row)


def drop(principal: Principal, discovery_id: str, *, expected_version: int) -> dict[str, Any]:
    """Forget a plan the owner never finished, so the next one starts clean. A finished plan is kept."""
    _owner(principal, "launch:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _load(session, principal, discovery_id, lock=True)
        if row.status not in OPEN:
            raise conflict("This plan was already created, so it stays. Pause or cancel its automations instead.")
        check_version(row.version, expected_version)
        session.delete(row)
        audit.record(session, tenant_id=principal.tenant_id, category="launch", event_type="discovery.dropped", actor=principal,
                     resource_type="discovery_session", resource_id=row.id, data={"answers": len(row.answers_json or [])})
    return {"discovery_session_id": discovery_id, "dropped": True, "notice": "The unfinished plan and its answers were removed. Nothing else changed."}


def revise(principal: Principal, discovery_id: str, *, question_id: str, expected_version: int) -> dict[str, Any]:
    """Reopens one earlier answer. It and every later answer are cleared and asked again in the server's order.

    Answers are never edited in place, so later questions, callouts and recommendations always follow
    from the answers actually kept.
    """
    _owner(principal, "launch:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _load(session, principal, discovery_id, lock=True)
        if _expired(row):
            raise conflict("This discovery expired. Start a new one.")
        if row.status not in OPEN:
            raise conflict("The launch plan was already created. Start a new discovery to change these answers.")
        check_version(row.version, expected_version)
        index = next((i for i, item in enumerate(row.answers_json) if item["question_id"] == question_id), None)
        if index is None:
            raise validation_failed("That question has no saved answer to change.", question_id=question_id)
        if row.answers_json[index].get("prefilled"):
            raise conflict("This answer came from the business type you chose. Start a new discovery to choose another.")
        discovery = get_chains().discovery
        removed = row.answers_json[index:]
        kept = row.answers_json[:index]
        kept_keys = {(item["chain_id"], item["question_id"]) for item in kept}
        row.answers_json = kept
        row.warnings_acknowledged_json = [item for item in row.warnings_acknowledged_json
                                          if (item["chain_id"], item["question_id"]) in kept_keys]
        if any(item["chain_id"] == discovery.chain_id for item in removed):
            # Profile answers changed, so the ranking and the chosen business type are worked out again.
            row.recommended_archetypes_json = {}
            row.stage, row.archetype_id = "discovery", None
            row.chain_id, row.chain_version = discovery.chain_id, discovery.version
        row.status, row.current_question_id = "in_progress", None
        _advance(row)
        row.version += 1
        row.updated_at = utcnow()
        audit.record(session, tenant_id=principal.tenant_id, category="launch", event_type="discovery.revised", actor=principal,
                     resource_type="discovery_session", resource_id=row.id,
                     data={"question_id": question_id, "answers_cleared": len(removed)})
        return render(session, principal, row)


def get_state(principal: Principal, discovery_id: str) -> dict[str, Any]:
    _owner(principal, "plans:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return render(session, principal, _load(session, principal, discovery_id))


def list_sessions(principal: Principal) -> list[dict[str, Any]]:
    _owner(principal, "plans:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(select(DiscoverySession).where(DiscoverySession.principal_id == principal.user_id)
                               .order_by(DiscoverySession.updated_at.desc()).limit(50)).scalars().all()
        return [render(session, principal, row) for row in rows]


def latest_open(principal: Principal) -> dict[str, Any] | None:
    _owner(principal, "plans:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.execute(select(DiscoverySession).where(
            DiscoverySession.principal_id == principal.user_id, DiscoverySession.status.in_(OPEN),
            DiscoverySession.expires_at > utcnow()).order_by(DiscoverySession.updated_at.desc()).limit(1)).scalar_one_or_none()
        return render(session, principal, row) if row is not None else None


def out_of_order(session: Session, principal: Principal, row: DiscoverySession) -> GluonsError:
    view = render(session, principal, row)
    return GluonsError(
        "QUESTION_OUT_OF_ORDER",
        "That is not the current question. Ask the owner the question returned here instead.",
        status=409,
        details={"expected_question_id": row.current_question_id, "question": view["question"],
                 "status": view["status"], "version": row.version},
    )


def answer(principal: Principal, discovery_id: str, *, question_id: str, value: Any, expected_version: int,
           acknowledge: list[str] | None = None) -> dict[str, Any]:
    _owner(principal, "launch:write")
    acknowledged = list(acknowledge or [])
    if len(acknowledged) > 6 or not all(isinstance(item, str) and 1 <= len(item) <= 64 for item in acknowledged):
        raise validation_failed("Acknowledge at most six warnings, by id.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _load(session, principal, discovery_id, lock=True)
        if _expired(row):
            raise conflict("This discovery expired. Start a new one.")
        if row.status != "in_progress" or row.current_question_id is None:
            raise out_of_order(session, principal, row)
        if question_id != row.current_question_id:
            raise out_of_order(session, principal, row)
        check_version(row.version, expected_version)
        chain = _chain(row)
        question = chain.question(question_id)
        assert question is not None
        allowed = [choice["id"] for choice in _choices(row, question)]
        try:
            normalized = question.validate_answer(value, allowed)
        except ChainError as exc:
            raise validation_failed(str(exc), question_id=question_id) from exc
        known = {**facts(row), question.field: normalized}
        triggered = question.triggered(known)
        triggered_ids = {callout.id for callout in triggered}
        unknown = [item for item in acknowledged if item not in triggered_ids]
        if unknown:
            raise validation_failed("Acknowledge only the warnings this answer raised.", callout_ids=unknown)
        pending = [c for c in triggered if c.requires_acknowledgement and c.id not in acknowledged]
        if pending:
            view = render(session, principal, row)
            view.update(status="acknowledgement_required", callouts=[c.view() for c in triggered],
                        pending_acknowledgement=[c.id for c in pending], pending_answer=normalized,
                        next_step={"tool": "answer_business_discovery",
                                   "instruction": ("Show the owner each callout's title and message. Resubmit the same answer with "
                                                   "acknowledge set to the callout ids only if the owner accepts the risk, or ask "
                                                   "the question again so they can choose differently.")})
            return view
        now = utcnow().isoformat()
        row.answers_json = [*row.answers_json, {
            "chain_id": chain.chain_id, "question_id": question.id, "field": question.field, "value": normalized,
            "answered_at": now, "callouts": sorted(triggered_ids), "prefilled": False}]
        row.warnings_acknowledged_json = [*row.warnings_acknowledged_json, *[
            {"chain_id": chain.chain_id, "question_id": question.id, "callout_id": c.id, "severity": c.severity,
             "title": c.title, "acknowledged_at": now} for c in triggered if c.requires_acknowledgement]]
        _advance(row)
        row.version += 1
        row.updated_at = utcnow()
        audit.record(session, tenant_id=principal.tenant_id, category="launch", event_type="discovery.answered", actor=principal,
                     resource_type="discovery_session", resource_id=row.id,
                     data={"chain_id": chain.chain_id, "question_id": question.id,
                           "callouts_acknowledged": sorted(c.id for c in triggered if c.requires_acknowledgement)})
        view = render(session, principal, row)
        view["callouts"] = [c.view() for c in triggered]
        return view
