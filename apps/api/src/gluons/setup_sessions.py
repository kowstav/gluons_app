"""Durable owner setup state; provider authority stays with connection sessions."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from gluons import audit, setup_guidance
from gluons.authz import Principal, Role
from gluons.config import get_settings
from gluons.connections import gmail_sync, google
from gluons.connections import service as connection_service
from gluons.core import (
    conflict,
    conflict_version,
    constant_time_equals,
    fingerprint,
    forbidden,
    new_id,
    new_secret_token,
    not_found,
    token_hash,
    utcnow,
    validation_failed,
)
from gluons.db.models import Automation, Connection, ConnectionSession, LaunchPlan, Organization
from gluons.db.session import tenant_tx
from gluons.runtime.state import check_version

MAX_SESSIONS = 50


def _required_scopes(connection: ConnectionSession) -> set[str]:
    if connection.provider == "gmail":
        return {scope for scope in connection.requested_scopes if scope.startswith("https://www.googleapis.com/auth/gmail.")}
    return set(connection.requested_scopes)


def _gmail_account_action(account: Connection | None, required_scopes: set[str]) -> str | None:
    if (account is None or account.provider != "gmail" or not account.external_account_id
            or account.status != "connected" or account.disconnected_at is not None or not account.credential_ref
            or account.metadata_json.get("account_email") != account.account_display
            or (account.token_expires_at is not None and account.token_expires_at <= utcnow())):
        return "reconnect_account"
    if account.account_confirmed_at is None:
        return "confirm_account"
    if (account.last_checked_at is None or account.last_checked_at < utcnow() - timedelta(hours=24)
            or not required_scopes.issubset(set(account.granted_scopes))):
        return "verify_account"
    return None


def _owner(principal: Principal) -> None:
    principal.require("org:manage")
    if principal.kind != "user" or principal.role != Role.OWNER or not principal.user_id or not principal.session_id:
        raise forbidden("An authenticated business owner must manage setup in Gluons Web.")


def _guided_owner(principal: Principal, permission: str) -> None:
    if principal.kind == "user":
        _owner(principal)
    elif principal.kind != "assistant" or principal.role != Role.OWNER or not principal.user_id or not principal.binding_id:
        raise forbidden("An authenticated business owner must guide this setup.")
    principal.require("plans:read")
    principal.require(permission)


def _org(session, principal: Principal, *, lock: bool = False) -> Organization:
    org = session.get(Organization, principal.tenant_id, with_for_update=lock)
    if org is None:
        raise not_found("Organization")
    return org


def _expiry(item: dict[str, Any]) -> datetime:
    # Earlier development records did not persist a deadline.
    if item.get("expires_at"):
        return datetime.fromisoformat(item["expires_at"])
    return datetime.fromisoformat(item["created_at"]) + timedelta(days=30)


def _item(org: Organization, setup_id: str, principal: Principal, *, active: bool = False) -> dict[str, Any]:
    item = org.setup_sessions.get(setup_id)
    if item is None or item["created_by"] != principal.user_id:
        raise not_found("Setup session")
    if active and _expiry(item) <= utcnow():
        raise conflict("This setup expired. Start a new setup for the existing plan.")
    return deepcopy(item)


def _guided_item(org: Organization, setup_id: str, principal: Principal, *, active: bool = False) -> dict[str, Any]:
    item = _item(org, setup_id, principal)
    if item["intent"] not in setup_guidance.GUIDED_INTENTS:
        raise not_found("Workflow setup")
    if active and _expiry(item) <= utcnow():
        raise conflict("This workflow setup expired. Start a new setup.")
    return item


def _view(item: dict[str, Any], connection: ConnectionSession | None = None, account: Connection | None = None) -> dict[str, Any]:
    view = {key: item.get(key) for key in ("id", "intent", "launch_plan_id", "status", "version", "created_at", "expires_at", "connection_session_id")}
    if item.get("archetype_id"):
        # A blueprint setup is limited to the archetype's own setup areas and chosen providers.
        view.update(archetype_id=item["archetype_id"], setup_areas=list(item.get("setup_areas", [])),
                    required_providers=dict(item.get("required_providers", {})))
    if connection is not None:
        status = "expired" if connection.expires_at <= utcnow() and connection.consumed_at is None else connection.status
        view["connection"] = {"id": connection.id, "provider": connection.provider, "status": status,
                              "connection_id": connection.connection_id, "requested_scopes": connection.requested_scopes,
                              "owner_url": f"/setup/{connection.id}"}
        if status == "needs_configuration":
            actions = [{"code": "configure_provider", "label": "Configure the provider integration"}]
        elif status in {"expired", "cancelled", "failed"}:
            actions = [{"code": "restart_connection", "label": "Restart the connection"}]
        elif status == "authorized":
            if (account is None or account.provider != connection.provider or not account.external_account_id
                    or account.status != "connected" or account.disconnected_at is not None or not account.credential_ref
                    or (account.provider == "gmail" and account.metadata_json.get("account_email") != account.account_display)
                    or (account.token_expires_at is not None and account.token_expires_at <= utcnow())):
                actions = [{"code": "reconnect_account", "label": "Reconnect the account", "owner_url": "/connections"}]
            elif account.account_confirmed_at is None:
                actions = [{"code": "confirm_account", "label": "Review and confirm the connected account", "owner_url": "/connections"}]
            elif (account.last_checked_at is None or account.last_checked_at < utcnow() - timedelta(hours=24)
                  or not _required_scopes(connection).issubset(set(account.granted_scopes))):
                actions = [{"code": "verify_account", "label": "Verify the account and required access", "owner_url": "/connections"}]
            else:
                actions = []
        else:
            actions = [{"code": "continue_connection", "label": "Continue connecting the account", "owner_url": f"/setup/{connection.id}"}]
    else:
        view["connection"] = None
        actions = [{"code": "connect_provider", "label": "Choose a provider to connect"}]
    view["expires_at"] = _expiry(item).isoformat()
    if _expiry(item) <= utcnow():
        view["status"] = "expired"
        actions = [{"code": "restart_setup", "label": "Start a new setup for this plan"}]
    view["next_actions"] = actions
    view["notice"] = "Setup state does not authorize provider access, sharing, or business actions."
    return view


def _connection(session, item: dict[str, Any], principal: Principal) -> ConnectionSession | None:
    session_id = item.get("connection_session_id")
    row = session.get(ConnectionSession, session_id) if session_id else None
    if row is not None and row.initiated_by != principal.user_id:
        return None
    return row


def _confirmed_account(row: Connection | None, now: datetime) -> bool:
    return bool(row and row.status == "connected" and row.disconnected_at is None and row.account_confirmed_at
                and row.credential_ref and row.external_account_id
                and (row.token_expires_at is None or row.token_expires_at > now))


def _usable_erpnext(row: Connection | None) -> bool:
    return bool(row and row.provider == "erpnext" and row.metadata_json.get("base_url") and _confirmed_account(row, utcnow()))


def _confirmed_connections(session) -> list[dict[str, Any]]:
    """Return non-secret summaries of confirmed, connected accounts inside the caller's tenant."""
    now = utcnow()
    rows = session.execute(
        select(Connection).where(Connection.disconnected_at.is_(None)).order_by(Connection.created_at.desc())
    ).scalars().all()
    confirmed = []
    for row in rows:
        if not _confirmed_account(row, now):
            continue
        if row.provider == "gmail" and (
            row.metadata_json.get("account_email") != row.account_display
            or row.last_checked_at is None
            or row.last_checked_at < now - timedelta(hours=24)
        ):
            continue
        confirmed.append({
            "id": row.id,
            "provider": row.provider,
            "account_display": row.account_display,
            "environment": row.environment,
        })
    return confirmed


def _linked_state(session, item: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve current status of a linked launch plan or automation without granting authority."""
    artifact = item.get("workflow_artifact")
    if not isinstance(artifact, dict) or not artifact.get("id"):
        return None
    kind, draft_id = artifact.get("kind"), artifact["id"]
    if kind == "automation":
        row = session.get(Automation, draft_id)
        if row is None:
            return {"kind": "automation", "id": draft_id, "status": "missing"}
        state = {
            "kind": "automation", "id": row.id, "skill_id": row.skill_id,
            "status": row.status, "mode": row.mode, "version": row.version,
            "has_signed_policy": row.current_policy_id is not None,
        }
        bindings = row.config.get("connections")
        connection_id = bindings.get("erp") if row.skill_id == setup_guidance.ORDER_SKILL and isinstance(bindings, dict) else None
        if connection_id:
            account = session.get(Connection, connection_id)
            usable = _usable_erpnext(account)
            state["erpnext_account"] = {
                "id": connection_id, "status": "ready" if usable else "action_required", "grants_authority": False,
                "account_display": account.account_display if account and account.provider == "erpnext" else None,
                "environment": account.environment if account and account.provider == "erpnext" else None,
            }
        return state
    if kind == "launch_plan":
        row = session.get(LaunchPlan, draft_id)
        if row is None:
            return {"kind": "launch_plan", "id": draft_id, "branch_status": "missing"}
        return {
            "kind": "launch_plan", "id": row.id, "stage": row.stage,
            "branch_status": row.branch_status, "version": row.version,
            "started": bool(row.state.get("started")),
        }
    return None


def _render(session, item: dict[str, Any], principal: Principal, *,
            org: Organization | None = None,
            confirmed_connections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    connection = _connection(session, item, principal)
    account = session.get(Connection, connection.connection_id) if connection and connection.connection_id else None
    result = _view(item, connection, account)
    reused_id = item.get("reused_connection_id")
    if connection is None and reused_id and result["status"] != "expired":
        account = session.get(Connection, reused_id)
        scopes = set(google.scopes_for(item["reused_capabilities"]))
        required = {scope for scope in scopes if scope.startswith("https://www.googleapis.com/auth/gmail.")}
        action = _gmail_account_action(account, required)
        result["connection"] = {"kind": "existing_connection", "id": reused_id, "provider": "gmail",
                                "account_display": account.account_display if account else None,
                                "status": "ready" if action is None else "action_required", "owner_url": "/connections"}
        labels = {"reconnect_account": "Reconnect the account", "confirm_account": "Review and confirm the connected account",
                  "verify_account": "Verify the account and required access"}
        result["next_actions"] = [] if action is None else [{"code": action, "label": labels[action], "owner_url": "/connections"}]
    if item["intent"] in setup_guidance.GUIDED_INTENTS:
        if setup_guidance.needs_gmail(item):
            for step in result["next_actions"]:
                if step["code"] in {"connect_provider", "restart_connection", "reconnect_account"}:
                    step["owner_url"] = f"/connect/gmail/{item['id']}"
        elif result["status"] != "expired":
            result["next_actions"] = []
        if principal.kind == "assistant":
            origin = get_settings().public_web_url.rstrip("/")
            for step in [*result["next_actions"], result["connection"] or {}]:
                if "owner_url" in step:
                    step["owner_url"] = origin + step["owner_url"]
        current_org = org if org is not None else _org(session, principal)
        connections = confirmed_connections if confirmed_connections is not None else _confirmed_connections(session)
        if item.get("gmail_intake"):
            result["gmail_intake"] = _gmail_intake_view(session, item)
            if principal.kind == "assistant" and "owner_url" in result["gmail_intake"]:
                result["gmail_intake"]["owner_url"] = origin + result["gmail_intake"]["owner_url"]
        result["business"] = {"id": current_org.id, "name": current_org.name}
        result["guidance"] = setup_guidance.view(
            current_org, item, result, confirmed_connections=connections, linked_state=_linked_state(session, item),
        )
        if principal.kind == "assistant" and "connections:manage" not in principal.permissions():
            result["guidance"]["next_tools"] = [tool for tool in result["guidance"]["next_tools"]
                                                if tool != "prepare_workflow_gmail"]
    return result


def start(principal: Principal, *, intent: str, launch_plan_id: str | None, idempotency_key: str) -> dict[str, Any]:
    _owner(principal)
    if intent != "business_launch":
        raise validation_failed("Use a supported setup intent.")
    return _start(principal, intent, launch_plan_id, idempotency_key)


def start_guided(principal: Principal, intent: setup_guidance.GuidedIntent, idempotency_key: str) -> dict[str, Any]:
    _guided_owner(principal, "plans:write")
    if intent not in setup_guidance.GUIDED_INTENTS:
        raise validation_failed("Choose whether to start a business or hand off an existing workflow.")
    return _start(principal, intent, None, idempotency_key)


def _start(principal: Principal, intent: str, launch_plan_id: str | None, idempotency_key: str) -> dict[str, Any]:
    if not 8 <= len(idempotency_key) <= 200:
        raise validation_failed("Use a supported setup intent and a valid idempotency key.")
    key_hash = fingerprint({"owner": principal.user_id, "key": idempotency_key})
    request_hash = fingerprint({"intent": intent, "launch_plan_id": launch_plan_id})
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        records = deepcopy(org.setup_sessions)
        for item in records.values():
            if item.get("idempotency_hash") == key_hash:
                if item.get("request_hash") != request_hash:
                    raise conflict("This setup idempotency key belongs to another request.")
                return _render(session, item, principal)
        if len(records) >= MAX_SESSIONS:
            raise conflict("This business has reached its setup-session limit.")
        if launch_plan_id and session.get(LaunchPlan, launch_plan_id) is None:
            raise not_found("Business launch plan")
        item = {"id": new_id("set"), "intent": intent, "launch_plan_id": launch_plan_id, "status": "in_progress",
                "version": 1, "created_at": utcnow().isoformat(), "expires_at": (utcnow() + timedelta(days=30)).isoformat(), "created_by": principal.user_id,
                "connection_session_id": None, "reused_connection_id": None, "reused_capabilities": [],
                "idempotency_hash": key_hash, "request_hash": request_hash,
                "link_hash": None, "link_expires_at": None}
        if intent in setup_guidance.GUIDED_INTENTS:
            item["questionnaire_version"] = setup_guidance.QUESTIONNAIRE_VERSION
        records[item["id"]] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.created", actor=principal,
                     resource_type="setup_session", resource_id=item["id"], data={"intent": intent})
        return _render(session, item, principal)


def create_blueprint_setup(session, principal: Principal, *, launch_plan_id: str, archetype_id: str,
                           setup_areas: list[str], required_providers: dict[str, str]) -> dict[str, Any]:
    """Adds a business_launch setup limited to one archetype's areas, inside the caller's transaction.

    Re-materializing the same plan reuses its unexpired setup rather than adding another.
    """
    org = _org(session, principal, lock=True)
    records = deepcopy(org.setup_sessions)
    for item in records.values():
        if (item.get("launch_plan_id") == launch_plan_id and item.get("archetype_id") == archetype_id
                and item.get("created_by") == principal.user_id and _expiry(item) > utcnow()):
            return item
    if len(records) >= MAX_SESSIONS:
        raise conflict("This business has reached its setup-session limit. Remove an expired setup first.")
    now = utcnow()
    item = {"id": new_id("set"), "intent": "business_launch", "launch_plan_id": launch_plan_id, "status": "in_progress",
            "version": 1, "created_at": now.isoformat(), "expires_at": (now + timedelta(days=30)).isoformat(),
            "created_by": principal.user_id, "connection_session_id": None, "reused_connection_id": None,
            "reused_capabilities": [], "idempotency_hash": None, "request_hash": None, "link_hash": None,
            "link_expires_at": None, "archetype_id": archetype_id, "setup_areas": list(setup_areas),
            "required_providers": dict(required_providers)}
    records[item["id"]] = item
    org.setup_sessions = records
    audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.created", actor=principal,
                 resource_type="setup_session", resource_id=item["id"],
                 data={"intent": "business_launch", "archetype_id": archetype_id, "setup_areas": list(setup_areas)})
    return item


def get_guided(principal: Principal, setup_id: str) -> dict[str, Any]:
    _guided_owner(principal, "plans:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        item = _guided_item(_org(session, principal), setup_id, principal)
        return _render(session, item, principal)


def list_guided(principal: Principal) -> list[dict[str, Any]]:
    _guided_owner(principal, "plans:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal)
        records = [item for item in org.setup_sessions.values()
                   if item["created_by"] == principal.user_id and item["intent"] in setup_guidance.GUIDED_INTENTS]
        confirmed = _confirmed_connections(session)
        keys = ("id", "intent", "version", "created_at", "expires_at", "workflow_artifact")
        summaries = []
        for item in sorted(records, key=lambda row: row["created_at"], reverse=True):
            rendered = _render(session, deepcopy(item), principal, org=org, confirmed_connections=confirmed)
            guidance = rendered["guidance"]
            answers = guidance["answers"]
            workflow_type = answers.get("process") if item["intent"] == "delegate_workflow" else answers.get("offer_type")
            summaries.append({key: item.get(key) for key in keys} | {
                "expired": _expiry(item) <= utcnow(),
                "status": guidance["status"],
                "next_question_id": guidance["next_question"]["id"] if guidance["next_question"] else None,
                "answered_count": len(answers),
                "workflow_type": workflow_type,
                "automation_skill_id": guidance["automation_skill_id"],
                "linked_state": guidance["linked_state"],
                **({"gmail_intake": rendered["gmail_intake"]} if "gmail_intake" in rendered else {}),
            })
        return summaries


def answer_guided(principal: Principal, setup_id: str, question_id: str, answer: str, expected_version: int) -> dict[str, Any]:
    _guided_owner(principal, "plans:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True)
        answers = item.get("answers", {})
        questions = setup_guidance.questions(item)
        pending = next((q.id for q in questions if q.id not in answers), None)
        question = next((q for q in questions if q.id == question_id), None)
        if question is None or (question_id not in answers and question_id != pending):
            raise validation_failed("Answer the current question or correct an earlier answer.")
        value = setup_guidance.validate_answer(question, answer)
        if answers.get(question_id) == value:
            return _render(session, item, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        if item.get("workflow_artifact"):
            raise conflict("Start a new setup to revise this linked draft's intake.")
        if question_id in {"process", "intake_channel"} and (item["connection_session_id"] or item.get("reused_connection_id")):
            raise conflict("Start a new setup to change the process or channel after selecting an account.")
        if question_id == "process" and question_id in answers:
            answers = {}
        if question_id == "offer_type" and question_id in answers:
            for offer_decision, (_, rule_id, _) in setup_guidance.DECISIONS.items():
                answers.pop(offer_decision, None)
                answers.pop(rule_id, None)
        answers[question_id] = value
        relevant = {q.id for q in setup_guidance.questions({**item, "answers": answers})}
        answers = {key: answer for key, answer in answers.items() if key in relevant}
        item.update(answers=answers, version=item["version"] + 1)
        org.setup_sessions = {**org.setup_sessions, setup_id: item}
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.answer_recorded",
                     actor=principal, resource_type="setup_session", resource_id=setup_id, data={"question": question_id})
        return _render(session, item, principal)


def link_guided_draft(principal: Principal, setup_id: str, draft_id: str, expected_version: int) -> dict[str, Any]:
    _guided_owner(principal, "plans:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True)
        if item.get("workflow_artifact", {}).get("id") == draft_id:
            return _render(session, item, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        if _render(session, item, principal)["guidance"]["status"] != "ready_to_draft":
            raise conflict("Finish the intake and required connection checks before linking a draft.")
        if item["intent"] == "start_business":
            draft = session.get(LaunchPlan, draft_id)
            kind = "launch_plan"
            if draft is not None and (draft.state.get("started") or draft.branch_status in {"PAUSED", "CANCELLED"}):
                raise conflict("Link an active launch plan draft before starting, pausing, or cancelling it.")
        else:
            draft = session.get(Automation, draft_id)
            kind = "automation"
            if draft is not None and draft.skill_id != setup_guidance.automation_skill(item):
                raise validation_failed("Use the automation skill suggested for this workflow.")
            if draft is not None and (draft.status != "ready" or draft.current_policy_id is not None):
                raise conflict("Link a fresh automation draft before starting a trial or signing a policy.")
        if draft is None:
            raise not_found("Workflow draft")
        item.update(workflow_artifact={"kind": kind, "id": draft.id}, version=item["version"] + 1)
        if kind == "launch_plan":
            item["launch_plan_id"] = draft.id
        org.setup_sessions = {**org.setup_sessions, setup_id: item}
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.draft_linked",
                     actor=principal, resource_type="setup_session", resource_id=setup_id, data={"draft_kind": kind, "draft_id": draft.id})
        return _render(session, item, principal)


def select_erpnext(principal: Principal, setup_id: str, connection_id: str, expected_version: int,
                   expected_task_version: int) -> dict[str, Any]:
    """Reuse a verified ERPNext identity for a particular unsigned order draft."""
    from gluons.assist import require_active

    _guided_owner(principal, "automations:write")
    principal.require("connections:manage")
    require_active(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True)
        artifact = item.get("workflow_artifact") or {}
        if artifact.get("kind") != "automation" or setup_guidance.automation_skill(item) != setup_guidance.ORDER_SKILL:
            raise conflict("Link the order intake draft before selecting its ERPNext account.")
        task = session.get(Automation, artifact["id"], with_for_update=True)
        if task is None or task.skill_id != setup_guidance.ORDER_SKILL:
            raise not_found("Order intake draft")
        account = session.get(Connection, connection_id, with_for_update=True)
        if account is None or account.provider != "erpnext":
            raise not_found("ERPNext connection")
        if not _usable_erpnext(account):
            raise conflict("Reconnect or confirm the ERPNext account before selecting it.")
        bindings = task.config.get("connections") or {}
        if not isinstance(bindings, dict):
            raise validation_failed("The order draft has invalid connection settings.")
        if bindings.get("erp") == account.id:
            return _render(session, item, principal)
        check_version(item["version"], expected_version)
        check_version(task.version, expected_task_version)
        if task.status != "ready" or task.current_policy_id is not None:
            raise conflict("Select the account while the order automation is an unsigned draft.")
        task.config = {**task.config, "connections": {**bindings, "erp": account.id}}
        task.version += 1
        task.updated_at = utcnow()
        item["version"] += 1
        org.setup_sessions = {**org.setup_sessions, setup_id: item}
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.erpnext_selected",
                     actor=principal, resource_type="setup_session", resource_id=setup_id,
                     data={"connection_id": account.id, "task_id": task.id})
        return _render(session, item, principal)


def _gmail_targets(session, item: dict[str, Any], principal: Principal, *, lock: bool = False) -> tuple[Connection, Automation]:
    if not setup_guidance.needs_gmail(item):
        raise validation_failed("Choose Gmail as the order intake channel before preparing mailbox labels.")
    pending = _connection(session, item, principal)
    connection_id = item.get("reused_connection_id")
    if pending and pending.status == "authorized" and pending.provider == "gmail":
        connection_id = pending.connection_id
    account = session.get(Connection, connection_id, with_for_update=lock) if connection_id else None
    if account is None or _gmail_account_action(account, {google.READ_SCOPE}) is not None:
        raise conflict("Select a confirmed Gmail account with current read-only access.")
    artifact = item.get("workflow_artifact") or {}
    task = session.get(Automation, artifact["id"], with_for_update=lock) if artifact.get("kind") == "automation" else None
    if task is None or task.skill_id != setup_guidance.ORDER_SKILL or task.status not in {"ready", "trial_shadow"}:
        raise conflict("Link an order draft and review Gmail intake before activating it.")
    configured_mailbox = (task.config.get("connections") or {}).get("email")
    if configured_mailbox and configured_mailbox != account.id:
        raise conflict("The linked order draft uses a different Gmail connection.")
    return account, task


def _gmail_account_key(account: Connection) -> str:
    return fingerprint([account.id, account.external_account_id, account.account_display])


def _gmail_intake_view(session, item: dict[str, Any]) -> dict[str, Any]:
    saved = item["gmail_intake"]
    task = session.get(Automation, saved["task_id"])
    reviewed = "approved_at" in saved
    status = "approved" if reviewed else "awaiting_owner"
    owner_url = {} if reviewed or _expiry(item) <= utcnow() else {"owner_url": f"/connect/gmail-intake/{item['id']}"}
    return {
        "status": status, "version": item["version"], "account_display": saved["account_display"],
        "task_name": task.name if task is not None else None, "task_id": saved["task_id"],
        "labels": saved["labels"], "approved_at": saved.get("approved_at"), **owner_url,
    }


def prepare_gmail_intake(principal: Principal, setup_id: str, labels: list[str], expected_version: int) -> dict[str, Any]:
    _guided_owner(principal, "plans:write")
    principal.require("connections:manage")
    labels = gmail_sync.normalize_labels(labels)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True)
        account, task = _gmail_targets(session, item, principal)
        proposed = {
            "connection_id": account.id, "account_display": account.account_display, "account_key": _gmail_account_key(account),
            "task_id": task.id, "labels": labels,
        }
        current = item.get("gmail_intake") or {}
        live_grant = task.config.get("gmail_ingestion", {}).get("grant", {})
        same_approval = (live_grant.get("connection_id") == account.id and live_grant.get("labels") == labels
                         and live_grant.get("watch") is False
                         and live_grant.get("expires_at", "") > utcnow().isoformat())
        if current and all(current.get(key) == value for key, value in proposed.items()) and (
            not current.get("approved_at") or same_approval
        ):
            return _render(session, item, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        item.update(gmail_intake=proposed, version=item["version"] + 1)
        org.setup_sessions = {**org.setup_sessions, setup_id: item}
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.gmail_labels_prepared",
                     actor=principal, resource_type="setup_session", resource_id=setup_id,
                     data={"connection_id": account.id, "task_id": task.id, "labels": labels})
        return _render(session, item, principal)


def gmail_intake_review(principal: Principal, setup_id: str) -> dict[str, Any]:
    _owner(principal)
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        item = _guided_item(_org(session, principal), setup_id, principal, active=True)
        if not item.get("gmail_intake"):
            raise not_found("Mailbox intake review")
        return _gmail_intake_view(session, item)


def approve_gmail_intake(principal: Principal, setup_id: str, expected_version: int) -> dict[str, Any]:
    _owner(principal)
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        item = _guided_item(_org(session, principal), setup_id, principal, active=True)
        saved = item.get("gmail_intake")
        if not saved:
            raise not_found("Mailbox intake review")
        connection_id = saved["connection_id"]
    with gmail_sync.mailbox_setup_lock(principal.tenant_id, connection_id):
        with tenant_tx(principal.tenant_id, principal.user_id) as session:
            org = _org(session, principal, lock=True)
            item = _guided_item(org, setup_id, principal, active=True)
            saved = item["gmail_intake"]
            if saved.get("approved_from_version") == expected_version:
                return _gmail_intake_view(session, item)
            if item["version"] != expected_version:
                raise conflict_version(item["version"])
            if saved.get("approved_at"):
                return _gmail_intake_view(session, item)
            account, task = _gmail_targets(session, item, principal, lock=True)
            if (account.id != connection_id or saved["connection_id"] != connection_id
                    or saved["account_key"] != _gmail_account_key(account) or task.id != saved["task_id"]):
                raise conflict("The mailbox or order draft changed. Prepare a new review from chat.")
            gmail_sync.save_polling_grant(session, principal, account.id, task.id, saved["labels"])
            saved.update(approved_at=utcnow().isoformat(), approved_from_version=expected_version)
            item["version"] += 1
            org.setup_sessions = {**org.setup_sessions, setup_id: item}
            return _gmail_intake_view(session, item)


def get(principal: Principal, setup_id: str) -> dict[str, Any]:
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        item = _item(_org(session, principal), setup_id, principal)
        return _render(session, item, principal)


def list_sessions(principal: Principal) -> list[dict[str, Any]]:
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal)
        records = [deepcopy(item) for item in org.setup_sessions.values() if item.get("created_by") == principal.user_id]
        return [_render(session, item, principal) for item in sorted(records, key=lambda row: row["created_at"], reverse=True)]


def record_ui_measurement(principal: Principal, setup_id: str, *, kind: str, seconds: int | None = None) -> dict[str, str]:
    """Record bounded, client-estimated interaction metrics without field values."""
    _owner(principal)
    if ((kind == "active_seconds" and (type(seconds) is not int or not 1 <= seconds <= 300))
            or (kind == "help_opened" and seconds is not None)
            or kind not in {"active_seconds", "help_opened"}):
        raise validation_failed("Choose a supported setup measurement.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        _item(_org(session, principal), setup_id, principal, active=True)
        detail: dict[str, Any] = {"basis": "client_estimated"}
        if seconds is not None:
            detail["seconds"] = seconds
        audit.record(session, tenant_id=principal.tenant_id, category="setup_measurement", event_type=f"setup.{kind}",
                     actor=principal, resource_type="setup_session", resource_id=setup_id, data=detail)
    return {"status": "recorded", "basis": "client_estimated"}


def remove_expired(principal: Principal, setup_id: str, expected_version: int) -> dict[str, Any]:
    """Remove expired setup progress without disconnecting a provider account."""
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _item(org, setup_id, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        if _expiry(item) > utcnow():
            raise conflict("Only expired setup progress can be removed.")
        connection = _connection(session, item, principal)
        if (connection is not None and connection.consumed_at is None and connection.expires_at > utcnow()
                and connection.status not in {"cancelled", "failed", "authorized"}):
            raise conflict("Finish or cancel the active connection handoff before removing setup progress.")
        records = deepcopy(org.setup_sessions)
        del records[setup_id]
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.expired_removed", actor=principal,
                     resource_type="setup_session", resource_id=setup_id, data={})
        return {"id": setup_id, "removed": True, "notice": "Provider accounts and completed actions are unchanged."}


def _check_guided_connection(item: dict[str, Any], provider: str, scopes: set[str]) -> None:
    if item["intent"] in setup_guidance.GUIDED_INTENTS and (
        not setup_guidance.needs_gmail(item) or provider != "gmail" or google.READ_SCOPE not in scopes
    ):
        raise validation_failed("Choose Gmail order intake and request read access for this workflow setup.")


def attach_connection(principal: Principal, setup_id: str, connection_session_id: str, expected_version: int) -> dict[str, Any]:
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _item(org, setup_id, principal, active=True)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        connection = session.get(ConnectionSession, connection_session_id)
        if (connection is None or connection.initiated_by != principal.user_id
                or (item["launch_plan_id"] and connection.automation_plan_id != item["launch_plan_id"])):
            raise not_found("Connection session")
        _check_guided_connection(item, connection.provider, _required_scopes(connection))
        if item.get("reused_connection_id") or item["connection_session_id"] not in (None, connection.id):
            raise conflict("This setup already references a different connection session.")
        item.update(connection_session_id=connection.id, reused_connection_id=None, reused_capabilities=[])
        item["version"] += 1
        records = deepcopy(org.setup_sessions)
        records[setup_id] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.connection_attached", actor=principal,
                     resource_type="setup_session", resource_id=setup_id, data={"provider": connection.provider})
        return _render(session, item, principal)


def reuse_connection(principal: Principal, setup_id: str, *, connection_id: str, capabilities: list[str],
                     expected_version: int, guided: bool = False) -> dict[str, Any]:
    """Bind only an owner-selected, confirmed and recently verified Gmail account."""
    if guided:
        _guided_owner(principal, "connections:manage")
    else:
        _owner(principal)
    scopes = set(google.scopes_for(capabilities))
    required = {scope for scope in scopes if scope.startswith("https://www.googleapis.com/auth/gmail.")}
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True) if guided else _item(org, setup_id, principal, active=True)
        _check_guided_connection(item, "gmail", required)
        if (item.get("reused_connection_id") == connection_id
                and item.get("reused_capabilities") == sorted(set(capabilities))):
            return _render(session, item, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        if item.get("connection_session_id") or item.get("reused_connection_id"):
            raise conflict("This setup already references an account or connection handoff.")
        account = session.get(Connection, connection_id, with_for_update=True)
        if _gmail_account_action(account, required) is not None:
            raise conflict("Select a confirmed Gmail account with current health and the required access.")
        item.update(reused_connection_id=account.id, reused_capabilities=sorted(set(capabilities)), version=item["version"] + 1)
        records = deepcopy(org.setup_sessions)
        records[setup_id] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.connection_reused",
                     actor=principal, resource_type="setup_session", resource_id=setup_id,
                     data={"provider": "gmail", "capabilities": sorted(set(capabilities))})
        return _render(session, item, principal)


def request_connection(principal: Principal, setup_id: str, *, provider: str, capabilities: list[str],
                       expected_version: int, idempotency_key: str, guided: bool = False) -> dict[str, Any]:
    if guided:
        _guided_owner(principal, "connections:manage")
    else:
        _owner(principal)
    if provider != "gmail" or not 8 <= len(idempotency_key) <= 200:
        raise validation_failed("Choose the supported Gmail handoff and a valid idempotency key.")
    requested_scopes = set(google.scopes_for(capabilities))
    requested_gmail_scopes = {scope for scope in requested_scopes if scope.startswith("https://www.googleapis.com/auth/gmail.")}
    request_hash = fingerprint({"provider": provider, "capabilities": sorted(capabilities)})
    key_hash = fingerprint({"owner": principal.user_id, "key": idempotency_key})
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _guided_item(org, setup_id, principal, active=True) if guided else _item(org, setup_id, principal, active=True)
        _check_guided_connection(item, provider, requested_gmail_scopes)
        existing = _connection(session, item, principal)
        if item.get("connection_key_hash") == key_hash:
            if item.get("connection_request_hash") != request_hash:
                raise conflict("This connection request key belongs to a different request.")
            return _render(session, item, principal)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        if item.get("reused_connection_id"):
            account = session.get(Connection, item["reused_connection_id"])
            if _gmail_account_action(account, requested_gmail_scopes) is None:
                raise conflict("Continue with the confirmed account already selected for this setup.")
        if existing is not None and existing.status not in {"cancelled", "failed"} and existing.expires_at > utcnow():
            account = session.get(Connection, existing.connection_id) if existing.connection_id else None
            if (existing.status != "authorized" or (account is not None and account.provider == existing.provider
                    and account.external_account_id and account.status == "connected"
                    and account.disconnected_at is None and account.credential_ref
                    and (account.token_expires_at is None or account.token_expires_at > utcnow())
                    and (account.provider != "gmail" or account.metadata_json.get("account_email") == account.account_display)
                    and requested_gmail_scopes.issubset(set(account.granted_scopes)))):
                raise conflict("Continue the existing connection handoff before starting another.")
        created = connection_service.begin_session_in_transaction(session, principal, provider, capabilities=capabilities,
                                                                  automation_plan_id=item["launch_plan_id"])
        connection = session.get(ConnectionSession, created["session_id"])
        item.update(connection_session_id=connection.id, reused_connection_id=None, reused_capabilities=[], connection_key_hash=key_hash,
                    connection_request_hash=request_hash, version=item["version"] + 1)
        records = deepcopy(org.setup_sessions)
        records[setup_id] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.connection_requested",
                     actor=principal, resource_type="setup_session", resource_id=setup_id, data={"provider": provider})
        return _render(session, item, principal)


def issue_resume_token(principal: Principal, setup_id: str, expected_version: int) -> dict[str, Any]:
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _item(org, setup_id, principal, active=True)
        if item["version"] != expected_version:
            raise conflict_version(item["version"])
        secret = new_secret_token()
        expires = utcnow() + timedelta(minutes=15)
        item.update(link_hash=token_hash(secret), link_expires_at=expires.isoformat(), version=item["version"] + 1)
        records = deepcopy(org.setup_sessions)
        records[setup_id] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.resume_token_issued", actor=principal,
                     resource_type="setup_session", resource_id=setup_id, data={"expires_at": expires.isoformat()})
        return {"setup_id": setup_id, "version": item["version"], "resume_token": secret, "expires_at": expires.isoformat()}


def redeem(principal: Principal, setup_id: str, secret: str) -> dict[str, Any]:
    _owner(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        org = _org(session, principal, lock=True)
        item = _item(org, setup_id, principal, active=True)
        expiry = item.get("link_expires_at")
        if (not item.get("link_hash") or not expiry or datetime.fromisoformat(expiry) <= utcnow()
                or not constant_time_equals(item["link_hash"], token_hash(secret))):
            raise conflict("This setup link is invalid, expired, or already used.")
        item.update(link_hash=None, link_expires_at=None, version=item["version"] + 1)
        records = deepcopy(org.setup_sessions)
        records[setup_id] = item
        org.setup_sessions = records
        audit.record(session, tenant_id=principal.tenant_id, category="organization", event_type="setup.resumed", actor=principal,
                     resource_type="setup_session", resource_id=setup_id, data={})
        return _render(session, item, principal)
