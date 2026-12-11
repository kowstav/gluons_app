"""Signed provider webhooks: per-business endpoints, verified ingress, dispatch and retention.

Ingress order is fixed. The URL's endpoint id is only a routing hint read under the system role.
The delivery is verified against that endpoint's vaulted secret, on the raw bytes, before it is
parsed. Only then is it recorded, once, under the unique (business, provider, event id) key, and
handed to the worker. A redelivery is acknowledged and never processed twice. The worker starts runs only for automations that are live or in a trial
and subscribe to that provider event; paused blueprint automations receive nothing. A delivery
that keeps failing becomes a dead letter for the owner to review and retry. Payloads are dropped
once an event is terminal, and events are deleted after their retention period.
"""
from __future__ import annotations

import json
import re
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from gluons import audit, events, queue, vault
from gluons.authz import Principal
from gluons.config import get_settings
from gluons.core import GluonsError, new_id, not_found, sha256_hex, utcnow, validation_failed
from gluons.db.models import Automation, Connection, Organization, ProviderWebhookEndpoint, ProviderWebhookEvent
from gluons.db.session import system_tx, tenant_tx
from gluons.providers import webhooks
from gluons.runtime.state import check_version

MAX_BODY_BYTES = 512 * 1024
MAX_ATTEMPTS = 6
PAYLOAD_RETENTION = timedelta(days=30)
EVENT_RETENTION = timedelta(days=180)
PROCESS_JOB = "provider_webhook.process"
DISPATCH_STATUSES = ("active", "trial_shadow", "trial_replay")
TERMINAL = ("processed", "no_matching_automation")
_ENDPOINT_ID = re.compile(r"^pwe_[0-9a-f]{24}$")
_EVENT_TYPE = re.compile(r"^[A-Za-z0-9_.:/\-]{1,120}$")


def _owner_browser(principal: Principal) -> None:
    """Signing secrets are shown or entered only in the owner's browser, never through an assistant."""
    principal.require("connections:manage")
    if principal.kind != "user" or not principal.session_id:
        raise GluonsError("OWNER_WEB_REQUIRED", "Set up provider webhooks in Gluons Web.", status=403)


def endpoint_url(provider: str, endpoint_id: str) -> str:
    return f"{get_settings().public_api_url.rstrip('/')}/v1/webhooks/providers/{provider}/{endpoint_id}"


def _endpoint_view(row: ProviderWebhookEndpoint, spec: webhooks.WebhookSpec | None) -> dict[str, Any]:
    return {
        "id": row.id, "provider": row.provider, "connection_id": row.connection_id, "environment": row.environment,
        "status": row.status, "url": endpoint_url(row.provider, row.id), "secret_source": row.secret_source,
        "recommended_events": list(spec.recommended_events) if spec else [], "instructions": spec.instructions if spec else "",
        "notes": list(spec.notes) if spec else [], "failure_count": row.failure_count,
        "last_event_at": row.last_event_at.isoformat() if row.last_event_at else None,
        "last_failure_at": row.last_failure_at.isoformat() if row.last_failure_at else None, "version": row.version,
    }


def _event_view(row: ProviderWebhookEvent) -> dict[str, Any]:
    return {
        "id": row.id, "provider": row.provider, "endpoint_id": row.endpoint_id, "environment": row.environment,
        "external_event_id": row.external_event_id, "event_type": row.event_type, "status": row.status,
        "summary": row.summary, "attempts": row.attempts, "last_error": row.last_error, "dispatched": row.dispatched,
        "readback": row.readback, "received_at": row.received_at.isoformat(),
        "processed_at": row.processed_at.isoformat() if row.processed_at else None,
    }


def _spec(provider: str) -> webhooks.WebhookSpec:
    spec = webhooks.get(provider)
    if spec is None:
        raise GluonsError("PROVIDER_UNSUPPORTED", "Gluons does not accept webhooks from this provider.", status=422)
    return spec


# --- Owner endpoint management -----------------------------------------------------------------

def create_endpoint(principal: Principal, provider: str, *, connection_id: str, signing_secret: str | None = None) -> dict[str, Any]:
    """Returns a Gluons-issued signing secret once, in this response only."""
    _owner_browser(principal)
    spec = _spec(provider)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        connection = session.get(Connection, connection_id)
        if connection is None or connection.provider != provider:
            raise not_found("Connection")
        if connection.status != "connected" or connection.disconnected_at is not None:
            raise GluonsError("CONNECTION_REQUIRED", "Reconnect this account before adding its webhook.", status=409)
        # The simulator signs its own deliveries, so its endpoints always use a Gluons-issued secret.
        source = "gluons" if connection.environment == "simulator" else spec.secret_source
        issued = None
        if source == "provider":
            if not signing_secret or (spec.secret_pattern and not re.fullmatch(spec.secret_pattern, signing_secret)):
                raise validation_failed("Paste the signing secret exactly as the provider shows it.", field="signing_secret")
            secret = signing_secret
        elif source == "gluons":
            if signing_secret:
                raise validation_failed("Gluons issues this provider's signing secret. Leave it empty.", field="signing_secret")
            secret = issued = webhooks.issue_secret(spec.scheme)
        elif source == "connection":
            if signing_secret:
                raise validation_failed("Gluons reads this provider's signing key from the connected account. Leave it empty.",
                                        field="signing_secret")
            credentials = vault.read(session, principal.tenant_id, connection.credential_ref) if connection.credential_ref else {}
            secret = spec.connection_secret(credentials) if spec.connection_secret else None
            if not secret:
                raise GluonsError("CONFIGURATION_REQUIRED", "This account does not hold its webhook signing key yet. Reconnect it.",
                                  status=409)
        else:
            raise GluonsError("CONFIGURATION_REQUIRED", "This provider's webhooks use a Gluons app secret that is not configured.",
                              status=409)
        row = ProviderWebhookEndpoint(
            id=new_id("pwe"), tenant_id=principal.tenant_id, provider=provider, connection_id=connection.id,
            environment=connection.environment, secret_source=source, created_by=principal.actor_id,
            secret_ref=vault.store(session, principal.tenant_id, f"{provider}_webhook", {"secret": secret}),
        )
        session.add(row)
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="provider_webhook.endpoint_created",
                     actor=principal, resource_type="provider_webhook_endpoint", resource_id=row.id,
                     data={"provider": provider, "connection_id": connection.id, "environment": connection.environment})
        result = _endpoint_view(row, spec)
    if issued:
        result["signing_secret"] = issued
        result["signing_secret_notice"] = "Copy this secret into the provider now. Gluons will not show it again."  # noqa: S105
    return result


def list_endpoints(principal: Principal) -> list[dict[str, Any]]:
    principal.require("connections:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        rows = session.scalars(select(ProviderWebhookEndpoint).order_by(ProviderWebhookEndpoint.created_at.desc()))
        return [_endpoint_view(row, webhooks.get(row.provider)) for row in rows]


def disable_endpoint(principal: Principal, endpoint_id: str, *, expected_version: int) -> dict[str, Any]:
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ProviderWebhookEndpoint, endpoint_id, with_for_update=True)
        if row is None:
            raise not_found("Webhook endpoint")
        check_version(row.version, expected_version)
        if row.status != "disabled":
            row.status = "disabled"
            row.disabled_at = utcnow()
            row.version += 1
            if row.secret_ref:
                vault.destroy(session, principal.tenant_id, row.secret_ref)
            audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="provider_webhook.endpoint_disabled",
                         actor=principal, resource_type="provider_webhook_endpoint", resource_id=row.id)
        return _endpoint_view(row, webhooks.get(row.provider))


# --- Ingress -----------------------------------------------------------------------------------

def _record_failure(tenant_id: str, endpoint_id: str) -> None:
    with tenant_tx(tenant_id) as session:
        session.execute(update(ProviderWebhookEndpoint).where(ProviderWebhookEndpoint.id == endpoint_id).values(
            failure_count=ProviderWebhookEndpoint.failure_count + 1, last_failure_at=utcnow()))


def _route(provider: str, endpoint_id: str) -> str:
    """The endpoint id is a routing hint only. It locates the secret; it proves nothing."""
    if not _ENDPOINT_ID.fullmatch(endpoint_id) or webhooks.get(provider) is None:
        raise not_found("Webhook endpoint")
    with system_tx() as routing:
        tenant_id = routing.scalar(select(ProviderWebhookEndpoint.tenant_id).join(
            Organization, Organization.id == ProviderWebhookEndpoint.tenant_id).where(
            ProviderWebhookEndpoint.id == endpoint_id, ProviderWebhookEndpoint.provider == provider,
            Organization.deleted_at.is_(None)))
    if tenant_id is None:
        raise not_found("Webhook endpoint")
    return tenant_id


def receive(provider: str, endpoint_id: str, raw: bytes, headers: dict[str, str], *, now: float | None = None) -> dict[str, Any]:
    if len(raw) > MAX_BODY_BYTES:
        raise validation_failed("Webhook exceeds the size limit.")
    headers = {key.lower(): value for key, value in headers.items()}
    spec = _spec(provider)
    tenant_id = _route(provider, endpoint_id)
    with tenant_tx(tenant_id) as session:
        endpoint = session.get(ProviderWebhookEndpoint, endpoint_id)
        if endpoint is None or endpoint.status != "active" or endpoint.secret_ref is None:
            raise GluonsError("WEBHOOK_ENDPOINT_INACTIVE", "This webhook endpoint is disabled.", status=410)
        connection = session.get(Connection, endpoint.connection_id)
        if connection is None or connection.status != "connected" or connection.disconnected_at is not None:
            raise GluonsError("WEBHOOK_ENDPOINT_INACTIVE", "The account for this webhook is disconnected.", status=410)
        secret = vault.read(session, tenant_id, endpoint.secret_ref)["secret"]
        connection_id, environment = connection.id, connection.environment
        # A key connection that cannot read the account id webhooks carry records None here (ADR-058).
        account_id = connection.metadata_json.get("webhook_account_id", connection.external_account_id)
    try:
        webhooks.verify(spec.scheme, raw, headers, secret, time.time() if now is None else now)
    except webhooks.SignatureInvalid as exc:
        _record_failure(tenant_id, endpoint_id)
        raise GluonsError("WEBHOOK_SIGNATURE_INVALID", f"{provider} webhook signature is invalid.", status=401) from exc
    # Verified. Only now is the body parsed.
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise GluonsError("WEBHOOK_PAYLOAD_INVALID", "The webhook body is not JSON.", status=400) from exc
    if not isinstance(payload, dict):
        raise GluonsError("WEBHOOK_PAYLOAD_INVALID", "The webhook body must be a JSON object.", status=400)
    event_type = spec.event_type(payload, headers)
    if not _EVENT_TYPE.fullmatch(event_type):
        raise GluonsError("WEBHOOK_PAYLOAD_INVALID", "The webhook does not name a recognisable event type.", status=400)
    digest = sha256_hex(raw)
    external_id = spec.event_id(payload, headers)
    if external_id is not None and (not isinstance(external_id, str) or not 1 <= len(external_id) <= 300):
        raise GluonsError("WEBHOOK_PAYLOAD_INVALID", "The webhook event identifier is invalid.", status=400)
    external_id = external_id or f"sha256:{digest}"
    claimed_account = spec.account_id(payload, headers)
    if claimed_account and environment != "simulator" and account_id is not None and claimed_account != account_id:
        raise GluonsError("WEBHOOK_ACCOUNT_MISMATCH", "This event belongs to a different provider account.", status=409)
    summary = spec.summarize(event_type, payload)
    with tenant_tx(tenant_id) as session:
        inserted = session.execute(insert(ProviderWebhookEvent).values(
            id=new_id("pwv"), tenant_id=tenant_id, endpoint_id=endpoint_id, provider=provider, connection_id=connection_id,
            environment=environment, external_event_id=external_id, event_type=event_type, payload_hash=digest,
            signature_scheme=spec.scheme, payload=payload, summary=summary,
        ).on_conflict_do_nothing(constraint="uq_provider_webhook_event").returning(ProviderWebhookEvent.id)).scalar()
        if inserted is None:
            # A verified redelivery. Providers may refresh delivery bookkeeping between attempts (Stripe's
            # pending_webhooks, for example), so a changed body is acknowledged, not refused: refusing would make
            # the provider retry for days. The first recorded copy stays the one Gluons acts on.
            existing = session.scalar(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.provider == provider, ProviderWebhookEvent.external_event_id == external_id))
            return {"status": "duplicate", "event_id": existing.id if existing else None,
                    "content_changed": existing is not None and existing.payload_hash != digest}
        session.execute(update(ProviderWebhookEndpoint).where(ProviderWebhookEndpoint.id == endpoint_id).values(last_event_at=utcnow()))
        queue.enqueue(session, PROCESS_JOB, {"event_id": inserted}, tenant_id=tenant_id, dedupe_key=f"{PROCESS_JOB}:{inserted}",
                      max_attempts=MAX_ATTEMPTS + 2)
    return {"status": "accepted", "event_id": inserted}


# --- Processing --------------------------------------------------------------------------------

def _subscribed(automation: Automation, provider: str, event_type: str) -> bool:
    trigger = automation.trigger or {}
    if trigger.get("kind") != "provider_event" or trigger.get("provider") != provider:
        return False
    wanted = trigger.get("event_types") or []
    return isinstance(wanted, list) and (event_type in wanted or "*" in wanted)


def process(tenant_id: str, event_id: str) -> None:
    """Idempotent: a terminal event is left alone, and each run is keyed by the provider event id."""
    from gluons.runtime import lifecycle

    with tenant_tx(tenant_id) as session:
        row = session.get(ProviderWebhookEvent, event_id, with_for_update=True)
        if row is None or row.status in TERMINAL or row.status == "dead_letter":
            return
        row.attempts += 1
        attempts = row.attempts
        targets = [a.id for a in session.scalars(select(Automation).where(Automation.status.in_(DISPATCH_STATUSES)))
                   if _subscribed(a, row.provider, row.event_type)]
        run_payload = {"provider": row.provider, "event_type": row.event_type, "environment": row.environment,
                       "summary": row.summary, "provider_webhook_event_id": row.id,
                       "readback": {"performed": False, "reason": "The event is signed; act only after a provider readback."}}
        source_event_id = f"{row.provider}:{row.external_event_id}"[:300]
    dispatched: list[dict[str, Any]] = []
    try:
        for automation_id in targets:
            try:
                run = lifecycle.submit_event(tenant_id, automation_id, source="provider_webhook", source_event_id=source_event_id,
                                             payload=run_payload, actor="webhook")
                dispatched.append({"automation_id": automation_id, "run_id": run["run_id"], "status": "queued"})
            except GluonsError as exc:
                if exc.status >= 500:
                    raise
                # The automation stopped accepting work between selection and submission.
                dispatched.append({"automation_id": automation_id, "status": "not_accepting", "reason": exc.code})
    except Exception as exc:
        _failed(tenant_id, event_id, attempts, exc)
        if attempts < MAX_ATTEMPTS:
            raise
        return
    with tenant_tx(tenant_id) as session:
        row = session.get(ProviderWebhookEvent, event_id, with_for_update=True)
        if row is None:
            return
        row.status = "processed" if any(d["status"] == "queued" for d in dispatched) else "no_matching_automation"
        row.dispatched = dispatched
        row.readback = run_payload["readback"]
        row.processed_at = utcnow()
        row.last_error = None
        row.payload = None


def _failed(tenant_id: str, event_id: str, attempts: int, exc: Exception) -> None:
    with tenant_tx(tenant_id) as session:
        row = session.get(ProviderWebhookEvent, event_id, with_for_update=True)
        if row is None:
            return
        # The class name only: exception text could carry provider or customer content.
        row.last_error = type(exc).__name__[:200]
        if attempts >= MAX_ATTEMPTS:
            row.status = "dead_letter"
            events.notify(session, tenant_id, kind="provider_webhook.dead_letter", severity="action",
                          title=f"A {row.provider} event could not be processed",
                          body="Gluons tried several times. Review the event and retry it once the cause is fixed.",
                          link="/providers?tab=events", resource_type="provider_webhook_event", resource_id=row.id)


def list_events(principal: Principal, *, status: str | None = None, provider: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    principal.require("connections:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        query = select(ProviderWebhookEvent).order_by(ProviderWebhookEvent.received_at.desc()).limit(max(1, min(limit, 200)))
        if status:
            query = query.where(ProviderWebhookEvent.status == status)
        if provider:
            query = query.where(ProviderWebhookEvent.provider == provider)
        return [_event_view(row) for row in session.scalars(query)]


def retry_event(principal: Principal, event_id: str) -> dict[str, Any]:
    """Return a dead letter to the queue once the owner has fixed its cause."""
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ProviderWebhookEvent, event_id, with_for_update=True)
        if row is None:
            raise not_found("Webhook event")
        if row.status != "dead_letter":
            raise GluonsError("CONFLICT", "Only an event that could not be processed can be retried.", status=409)
        row.status = "received"
        row.attempts = 0
        queue.enqueue(session, PROCESS_JOB, {"event_id": row.id}, tenant_id=principal.tenant_id,
                      dedupe_key=f"{PROCESS_JOB}:{row.id}:retry:{new_id('r')}", max_attempts=MAX_ATTEMPTS + 2)
        audit.record(session, tenant_id=principal.tenant_id, category="operations", event_type="provider_webhook.event_retried",
                     actor=principal, resource_type="provider_webhook_event", resource_id=row.id)
        return _event_view(row)


# --- Simulator deliveries ----------------------------------------------------------------------

def simulate(principal: Principal, endpoint_id: str, *, event_type: str, obj: dict[str, Any]) -> dict[str, Any]:
    """Send a provider-shaped, correctly signed delivery to a simulator endpoint through real ingress."""
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ProviderWebhookEndpoint, endpoint_id)
        if row is None:
            raise not_found("Webhook endpoint")
        if row.environment != "simulator":
            raise GluonsError("SIMULATOR_ONLY", "Test deliveries can only be sent to simulator endpoints.", status=409)
        if row.status != "active" or row.secret_ref is None:
            raise GluonsError("WEBHOOK_ENDPOINT_INACTIVE", "This webhook endpoint is disabled.", status=410)
        secret = vault.read(session, principal.tenant_id, row.secret_ref)["secret"]
        provider = row.provider
    spec = _spec(provider)
    if spec.sample is None or not _EVENT_TYPE.fullmatch(event_type):
        raise validation_failed("Choose one of this provider's event types.", field="event_type")
    payload, extra = spec.sample(event_type, obj)
    raw = json.dumps(payload, separators=(",", ":")).encode()
    headers = {**extra, **webhooks.sign(spec.scheme, raw, secret, time.time())}
    return {**receive(provider, endpoint_id, raw, headers), "environment": "simulator"}


# --- Retention, export and deletion ------------------------------------------------------------

def purge_expired() -> dict[str, int]:
    """Drop payloads after 30 days and events after 180, one business at a time under its own policy."""
    now = utcnow()
    with system_tx() as session:
        tenants = list(session.scalars(select(ProviderWebhookEvent.tenant_id).where(
            ProviderWebhookEvent.received_at < now - PAYLOAD_RETENTION).distinct()))
    counts = {"payloads_cleared": 0, "events_deleted": 0}
    for tenant_id in tenants:
        with tenant_tx(tenant_id) as session:
            counts["events_deleted"] += session.execute(delete(ProviderWebhookEvent).where(
                ProviderWebhookEvent.received_at < now - EVENT_RETENTION)).rowcount
            counts["payloads_cleared"] += session.execute(update(ProviderWebhookEvent).where(
                ProviderWebhookEvent.received_at < now - PAYLOAD_RETENTION, ProviderWebhookEvent.payload.is_not(None)).values(
                payload=None)).rowcount
    return counts
