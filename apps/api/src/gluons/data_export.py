"""Owner-only structured exports using explicit column maps and tenant RLS.

This is deliberately not ORM object dumping. Provider credentials, OAuth/session
state and arbitrary connector/runtime JSON never belong in a downloadable export.
"""
from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import case, select, tuple_

from gluons import audit
from gluons.authz import Principal, Role
from gluons.config import get_settings
from gluons.core import GluonsError, canonical_json, constant_time_equals, forbidden, hmac_sha256_hex, utcnow, validation_failed
from gluons.db import models as m
from gluons.db.session import tenant_tx
from gluons.runtime.lifecycle import TRIAL_HANDOFF_SOURCE
from gluons.skills.domain.reorder import SKILL_ID as REORDER_SKILL
from gluons.skills.domain.reorder import ReorderRules, StockSnapshot

# Dataset -> (model, ordered timestamp, explicitly exported columns). No global
# identity table, credential/session table, or arbitrary metadata is reachable.
DATASETS: dict[str, tuple[type, str | None, tuple[str, ...]]] = {
    "organization": (m.Organization, "created_at", ("id", "name", "legal_name", "industry", "country", "timezone", "business_passport", "passport_version", "passport_consents", "monthly_budget_usd", "created_at", "version")),
    "setup_sessions": (m.Organization, "created_at", ("id", "setup_sessions")),
    "alert_settings": (m.Organization, "created_at", ("id", "alert_rules")),
    "memberships": (m.Membership, "created_at", ("id", "user_id", "role", "approval_tier_limit", "created_at", "removed_at")),
    "invitations": (m.Invitation, "created_at", ("id", "email", "role", "invited_by", "expires_at", "accepted_at", "revoked_at", "created_at")),
    "connections": (m.Connection, "created_at", ("id", "provider", "environment", "account_display", "status", "account_confirmed_at", "last_checked_at", "created_at", "disconnected_at", "version")),
    "assistants": (m.AgentBinding, "created_at", ("id", "user_id", "display_name", "host_kind", "status", "created_at", "last_used_at", "revoked_at")),
    "plans": (m.Plan, "created_at", ("id", "skill_id", "skill_version", "goal", "status", "created_by", "created_via", "created_at")),
    # What the owner allowed, in the terms they approved. The signature itself stays out.
    "automation_policies": (m.AutomationPolicy, "created_at", ("id", "automation_id", "policy_version", "status", "mode", "allowed_actions", "connection_ids", "resource_filters", "requires_approval_for", "auto_limits", "spend_limit_minor_per_month", "per_action_limit_minor", "currency", "data_disclosures", "approved_by", "approved_at", "expires_at", "supersedes", "revoked_at", "revoked_by", "created_by", "created_at")),
    "automations": (m.Automation, "created_at", ("id", "plan_id", "skill_id", "skill_version", "name", "mode", "status", "risk_tier", "monthly_budget_usd", "per_action_limit_usd", "current_policy_id", "created_by", "created_via", "created_at", "updated_at", "version", "trial_handoff_target_id")),
    "runs": (m.Run, "created_at", ("id", "automation_id", "skill_id", "skill_version", "policy_id", "mode", "status", "source", "cost_usd", "created_at", "started_at", "finished_at", "version")),
    "run_events": (m.RunEvent, "created_at", ("id", "run_id", "seq", "event_type", "engine", "engine_version", "created_at")),
    "steps": (m.StepRun, "started_at", ("id", "run_id", "node_id", "primitive", "status", "attempts", "model_identifier", "started_at", "finished_at")),
    "approvals": (m.Approval, "created_at", ("id", "kind", "run_id", "automation_id", "action", "risk_tier", "payload_hash", "estimated_cost_usd", "amount_minor", "required_role", "required_approvals", "status", "expires_at", "decided_at", "consumed_at", "created_at", "version")),
    "approval_decisions": (m.ApprovalDecision, "decided_at", ("id", "approval_id", "user_id", "role", "decision", "via", "decided_at")),
    "action_authorizations": (m.ActionAuthorization, "decided_at", ("id", "run_id", "automation_id", "action", "mode", "outcome", "policy_id", "policy_version", "approval_id", "payload_hash", "connection_id", "amount_minor", "decided_at")),
    "action_receipts": (m.ActionReceipt, "created_at", ("id", "run_id", "automation_id", "skill_id", "action", "mode", "environment", "provider", "status", "verified", "verified_at", "payload_hash", "approval_id", "policy_id", "amount_minor", "irreversible", "cost_usd", "latency_ms", "attempts", "created_at", "updated_at")),
    "trials": (m.Trial, "created_at", ("id", "automation_id", "mode", "status", "budget_usd", "expires_at", "created_at", "completed_at")),
    "trial_measurements": (m.TrialMeasurement, "recorded_at", ("id", "trial_id", "run_id", "metric", "value", "unit", "basis", "recorded_at")),
    "usage": (m.UsageEvent, "occurred_at", ("id", "automation_id", "run_id", "skill_id", "category", "provider", "meter", "quantity", "unit_price_usd", "cost_usd", "cost_basis", "price_version", "latency_ms", "occurred_at")),
    "artifacts": (m.Artifact, "created_at", ("id", "run_id", "kind", "filename", "content_type", "size_bytes", "sha256", "retention_class", "created_at")),
    "knowledge": (m.KnowledgeDocument, "created_at", ("id", "title", "kind", "status", "created_by", "created_at", "updated_at", "version")),
    "products": (m.CatalogItem, None, ("id", "sku", "name", "unit", "unit_price_minor", "currency", "in_stock", "source", "last_synced_at")),
    "customers": (m.Customer, "created_at", ("id", "name", "emails", "phones", "suppressed", "source", "created_at")),
    "orders": (m.Order, "created_at", ("id", "run_id", "channel", "customer_id", "status", "total_minor", "currency", "receipt_id", "is_test", "created_at", "updated_at")),
    "conversations": (m.ChannelThread, "created_at", ("id", "channel", "connection_id", "counterparty", "customer_id", "status", "service_window_expires_at", "last_message_at", "created_at")),
    "messages": (m.ChannelMessage, "created_at", ("id", "thread_id", "channel", "direction", "sender", "recipient", "status", "classification", "created_at")),
    "notifications": (m.Notification, "created_at", ("id", "kind", "severity", "resource_type", "resource_id", "recipient_role", "deliver_after", "escalate_after", "escalated_at", "acknowledged_at", "acknowledged_by", "chosen", "facts", "read_at", "delivered_at", "created_at")),
    "incidents": (m.Incident, "created_at", ("id", "kind", "severity", "run_id", "automation_id", "summary", "status", "resolved_by", "resolved_at", "created_at")),
    "phone_routes": (m.PhoneRoute, "created_at", ("id", "number", "route_mode", "state", "forwarded_from_number", "transfer_number", "business_hours", "disclosure_text", "ownership_verified", "test_call_verified", "routing_instructions", "automation_id", "created_by", "created_at", "version")),
    "assisted_setup": (m.AssistSession, "created_at", ("id", "rep_user_id", "owner_consent_by", "owner_consent_at", "status", "expires_at", "created_at", "ended_at")),
    "calls": (m.Call, "started_at", ("id", "phone_route_id", "provider", "conversation_id", "caller", "status", "duration_seconds", "cost_usd", "run_id", "is_test", "started_at", "ended_at")),
    "launch_plans": (m.LaunchPlan, "created_at", ("id", "country", "product_category", "budget_usd", "fulfillment_model", "stage", "branch_status", "created_by", "created_via", "created_at", "updated_at", "version", "archetype_id", "discovery_session_id")),
    "launch_evidence": (m.LaunchEvidence, "recorded_at", ("id", "plan_id", "stage", "kind", "is_test", "source", "receipt_id", "recorded_at")),
    # The owner's own discovery answers. Free-text answers were screened for credentials when given.
    "discovery_sessions": (m.DiscoverySession, "created_at", ("id", "principal_id", "created_via", "stage", "chain_id", "chain_version", "archetype_id", "current_question_id", "answers_json", "warnings_acknowledged_json", "recommended_archetypes_json", "status", "launch_plan_id", "expires_at", "created_at", "updated_at", "version")),
    # Webhook endpoints without their vaulted secret, and events with their minimal summary (payloads are dropped when terminal).
    "provider_webhook_endpoints": (m.ProviderWebhookEndpoint, "created_at", ("id", "provider", "connection_id", "environment", "secret_source", "status", "created_by", "created_at", "disabled_at", "last_event_at", "last_failure_at", "failure_count", "version")),
    "provider_webhook_events": (m.ProviderWebhookEvent, "received_at", ("id", "endpoint_id", "provider", "connection_id", "environment", "external_event_id", "event_type", "payload_hash", "signature_scheme", "payload", "summary", "status", "attempts", "last_error", "dispatched", "readback", "received_at", "processed_at")),
    "suppliers": (m.Supplier, "created_at", ("id", "plan_id", "name", "contact_email", "status", "evidence_date", "first_contact_approved_at", "created_at")),
    "supplier_quotes": (m.SupplierQuote, "created_at", ("id", "supplier_id", "product", "unit_cost_minor", "currency", "moq", "lead_time_days", "shipping_minor", "duties_minor", "status", "created_at")),
    "audit": (m.AuditEvent, "created_at", ("id", "seq", "category", "event_type", "actor_kind", "actor_id", "resource_type", "resource_id", "decision", "prev_hash", "hash", "created_at")),
}
# Every other table that carries a business id, and why its rows are not offered. A test fails when a
# new table is in neither list, so adding one means deciding.
EXCLUDED: dict[str, str] = {
    "vault_secrets": "Encrypted provider credentials.",
    "oauth_tokens": "Assistant sign-in tokens. The assistants dataset lists each assistant and when it was used.",
    "oauth_authorization_requests": "Short-lived assistant sign-in state.",
    "connection_sessions": "Short-lived provider sign-in state. The connections dataset lists each account.",
    "shopify_installs": "Store installation state with a sealed credential. The connections dataset lists each store.",
    "provider_event_subscriptions": "Provider delivery addresses and cursors that only the integration can use.",
    "webhook_inbox": "Raw provider deliveries waiting to be processed. The records they produce are exported.",
    "jobs": "Internal work queue.",
    "outbox": "Internal event queue.",
    "api_idempotency": "Copies of recent responses, kept so a repeated request is not run twice.",
    "budget_holds": "Money set aside for a run while it is running. Settled amounts are in usage.",
}
OPTIONAL_COLUMNS = {"automations": ("inventory_rules",),
                    "runs": ("inventory_rules", "inventory_snapshot", "reorder_review", "trial_handoff", "source_trial_run_id")}
MAX_PAGE_BYTES = 4 * 1024 * 1024
MAX_RECORD_BYTES = 512 * 1024
LIMITATIONS = [
    "Structured allowlisted records only; credentials, authentication sessions, OAuth state, signatures, internal storage locators and arbitrary metadata are excluded. Setup sessions are exported as sanitized summaries.",
    "Raw message/document/transcript bodies, order-line JSON, generic runtime inputs/outputs and provider responses are excluded. Typed inventory rules, snapshots and reorder reviews are included.",
    "The cursor fixes a creation-time cutoff where recorded, not a cross-request database snapshot; records may change during pagination. Catalog rows have no creation timestamp and use stable ID ordering.",
    "No data or account is deleted by an export.",
]


def _owner(principal: Principal) -> None:
    principal.require("data:export")
    if principal.kind != "user" or principal.role != Role.OWNER or not principal.session_id or not principal.user_id:
        raise forbidden("A business owner must request data exports from an authenticated Gluons Web session.")


def manifest(principal: Principal) -> dict:
    _owner(principal)
    return {"format": "gluons.structured-export.v1", "tenant_id": principal.tenant_id, "max_page_size": 1000,
            "datasets": [{"name": name, "columns": [*columns, *OPTIONAL_COLUMNS.get(name, ())]}
                         for name, (_, _, columns) in DATASETS.items()],
            "not_included": [{"name": name, "reason": reason} for name, reason in EXCLUDED.items()],
            "limitations": LIMITATIONS}


def _seal_cursor(claims: dict) -> str:
    body = base64.urlsafe_b64encode(canonical_json(claims).encode()).decode().rstrip("=")
    settings = get_settings()
    signature = hmac_sha256_hex(settings.key_bytes(settings.signing_key_b64), "data-export-v1:" + body)
    return f"{body}.{signature}"


def _open_cursor(raw: str, principal: Principal, dataset: str) -> dict:
    try:
        if not isinstance(raw, str) or len(raw) > 2048:
            raise ValueError
        body, signature = raw.split(".")
        settings = get_settings()
        expected = hmac_sha256_hex(settings.key_bytes(settings.signing_key_b64), "data-export-v1:" + body)
        if not constant_time_equals(expected, signature):
            raise ValueError
        claims = json.loads(base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True))
        if (claims.get("tenant_id") != principal.tenant_id or claims.get("user_id") != principal.user_id or claims.get("dataset") != dataset
                or datetime.fromisoformat(claims["expires_at"]) <= utcnow()):
            raise ValueError
        if not isinstance(claims.get("last_id"), str) or len(claims["last_id"]) > 40:
            raise ValueError
        for key in ("as_of", "after"):
            parsed = datetime.fromisoformat(claims[key])
            if parsed.tzinfo is None:
                raise ValueError
        return claims
    except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
        raise GluonsError("EXPORT_CURSOR_INVALID", "This export cursor is invalid, expired, or belongs to another owner, business or dataset.", status=400) from None


def _value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_value(item) for item in value]
    return value


def _inventory_export(dataset: str, row: Mapping[str, Any]) -> dict[str, Any]:
    if row["skill_id"] != REORDER_SKILL:
        return {}
    result: dict[str, Any] = {}
    try:
        result["inventory_rules"] = ReorderRules.model_validate(row["_inventory_rules"]).model_dump(mode="json")
    except ValidationError:
        pass
    if dataset == "runs":
        try:
            result["inventory_snapshot"] = StockSnapshot.model_validate(row["_inventory_snapshot"]).model_dump(mode="json")
        except ValidationError:
            pass
        review = row["_reorder_review"]
        if isinstance(review, dict):
            keys = ("rows", "drafts", "currency", "basis", "stock_location", "observed_at", "ignored_skus",
                    "cost_basis", "items_needing_review", "external_actions_performed")
            result["reorder_review"] = {key: review[key] for key in keys if key in review}
    return result


def export_page(principal: Principal, dataset: str, *, cursor: str | None = None, limit: int = 200) -> dict:
    _owner(principal)
    if dataset not in DATASETS:
        raise validation_failed("Choose a dataset from the export manifest.")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise validation_failed("Export page size must be between 1 and 1000.")
    model, timestamp_name, columns = DATASETS[dataset]
    now = utcnow()
    claims = _open_cursor(cursor, principal, dataset) if cursor else {
        "tenant_id": principal.tenant_id, "user_id": principal.user_id, "dataset": dataset,
        "as_of": now.isoformat(), "expires_at": (now + timedelta(hours=1)).isoformat(),
    }
    # Product catalog records may have never been synchronized. A fixed epoch
    # sorts these manual records deterministically before timed syncs.
    from sqlalchemy import func, literal
    from sqlalchemy.types import DateTime
    epoch = literal(datetime(1970, 1, 1, tzinfo=UTC), type_=DateTime(timezone=True))
    timestamp = func.coalesce(getattr(model, timestamp_name), epoch) if timestamp_name else epoch
    query = select(*(getattr(model, column) for column in columns), timestamp.label("_sort_timestamp"))
    if dataset == "automations":
        query = query.add_columns(m.Automation.config["inventory_rules"].label("_inventory_rules"))
    if dataset == "runs":
        query = query.add_columns(
            m.Run.state["inventory_rules"].label("_inventory_rules"),
            case((m.Run.skill_id == REORDER_SKILL, m.Run.input)).label("_inventory_snapshot"),
            m.Run.outcome["reorder_review"].label("_reorder_review"),
            m.Run.outcome["trial_handoff"].label("_trial_handoff"),
            case((m.Run.source == TRIAL_HANDOFF_SOURCE, m.Run.state["source_trial_run_id"].as_string())).label("_source_trial_run_id"),
        )
    # RLS is still mandatory, but organizations/memberships also have deliberate
    # self-membership visibility for business selection. Explicitly narrow those
    # authorized views so a selected-business export never mixes owner businesses.
    tenant_column = model.id if model is m.Organization else model.tenant_id
    query = query.where(tenant_column == principal.tenant_id)
    query = query.where(timestamp <= datetime.fromisoformat(claims["as_of"]))
    if cursor:
        query = query.where(tuple_(timestamp, model.id) > tuple_(datetime.fromisoformat(claims["after"]), claims["last_id"]))
    query = query.order_by(timestamp, model.id).limit(limit + 1)
    records, emitted, page_bytes = [], [], 0
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.execute(query).mappings().all()
        for row in rows[:limit]:
            record = {column: _value(row[column]) for column in columns}
            if dataset == "organization":
                record["business_passport"] = {name: {k: v for k, v in field.items() if k != "value_hash"}
                                               for name, field in row["business_passport"].items()}
                record["passport_consents"] = [{k: v for k, v in consent.items() if k not in {"preview_hash", "values_hash"}}
                                               for consent in row["passport_consents"]]
            if dataset == "setup_sessions":
                keys = ("id", "intent", "launch_plan_id", "status", "version", "created_at", "expires_at", "created_by",
                        "connection_session_id", "reused_connection_id", "reused_capabilities", "archetype_id", "setup_areas",
                        "required_providers")
                record["setup_sessions"] = [
                    {key: item.get(key) for key in keys} |
                    {key: item[key] for key in ("answers", "workflow_artifact") if key in item}
                    for item in row["setup_sessions"].values()
                ]
            if dataset in {"automations", "runs"}:
                record.update(_inventory_export(dataset, row))
            if dataset == "runs":
                if isinstance(handoff := row["_trial_handoff"], dict):
                    keys = ("target_automation_id", "run_id", "status", "reason")
                    record["trial_handoff"] = {key: handoff[key] for key in keys if key in handoff}
                if row["_source_trial_run_id"]:
                    record["source_trial_run_id"] = row["_source_trial_run_id"]
            record_bytes = len(canonical_json(record).encode())
            if record_bytes > MAX_RECORD_BYTES:
                raise GluonsError("EXPORT_RECORD_TOO_LARGE", "A structured record exceeds the export safety limit; request administrator-assisted review.", status=422,
                                  details={"dataset": dataset, "record_id": row["id"]})
            if records and page_bytes + record_bytes > MAX_PAGE_BYTES:
                break
            records.append(record)
            emitted.append(row)
            page_bytes += record_bytes
        next_cursor = None
        if emitted and len(rows) > len(emitted):
            last = emitted[-1]
            next_cursor = _seal_cursor({**claims, "after": _value(last["_sort_timestamp"]), "last_id": last["id"]})
        anchor = session.execute(select(m.AuditEvent.seq, m.AuditEvent.hash, m.AuditEvent.created_at)
                                 .where(m.AuditEvent.tenant_id == principal.tenant_id, m.AuditEvent.created_at <= datetime.fromisoformat(claims["as_of"]))
                                 .order_by(m.AuditEvent.seq.desc()).limit(1)).mappings().first()
        audit.record(session, tenant_id=principal.tenant_id, category="data", event_type="data.export_page",
                     actor=principal, resource_type="data_export", resource_id=dataset,
                     data={"dataset": dataset, "record_count": len(records), "has_next_page": next_cursor is not None})
    return {"format": "gluons.structured-export.v1", "tenant_id": principal.tenant_id, "dataset": dataset,
            "exported_at": now.isoformat(), "as_of": claims["as_of"], "record_count": len(records), "records": records,
            "next_cursor": next_cursor, "audit_anchor": {key: _value(value) for key, value in anchor.items()} if anchor else None,
            "evidence_notice": "Receipt environment, verification timestamps and cost/measurement bases retain their stored labels; exports create no new verification evidence.",
            "limitations": LIMITATIONS}
