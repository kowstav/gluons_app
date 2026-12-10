"""Managed GCP Pub/Sub & Cloud Tasks runtime bridge backed by PostgreSQL as authority.

Per ADR-002 and PR #79 Terraform (`modules/messaging/main.tf`), Postgres remains the
durable authority for replay, deduplication, and receipts. Pub/Sub webhook subscriptions
fan out events and Cloud Tasks queues enforce per-provider dispatch quotas.
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from gluons import events, queue
from gluons.config import get_settings
from gluons.core import GluonsError, new_id
from gluons.db.models import Incident, Job, Organization
from gluons.db.session import system_tx, tenant_tx

logger = logging.getLogger("gluons.managed_queues")

WEBHOOK_TOPICS: tuple[str, ...] = (
    "webhooks-payments",
    "webhooks-commerce",
    "webhooks-creator",
    "webhooks-logistics",
    "webhooks-marketplaces",
)

TASK_QUEUES: dict[str, dict[str, int]] = {
    "marketplace-sync": {"max_concurrent": 4, "per_second": 2},
    "creator-campaign-sync": {"max_concurrent": 5, "per_second": 5},
    "logistics-labels": {"max_concurrent": 5, "per_second": 5},
}

PROVIDER_QUEUE_MAP: dict[str, str] = {
    "shopify": "marketplace-sync",
    "etsy": "marketplace-sync",
    "tiktok_shop": "marketplace-sync",
    "klaviyo": "creator-campaign-sync",
    "beehiiv": "creator-campaign-sync",
    "ghost": "creator-campaign-sync",
    "teachable": "creator-campaign-sync",
    "circle": "creator-campaign-sync",
    "shiprocket": "logistics-labels",
    "shippo": "logistics-labels",
    "printful": "logistics-labels",
    "printify": "logistics-labels",
    "cjdropshipping": "logistics-labels",
    "loop_returns": "logistics-labels",
}

PROVIDER_MINUTE_QUOTAS: dict[str, int] = {
    "etsy": 60,
    "tiktok_shop": 60,
    "shopify": 120,
    "klaviyo": 150,
    "beehiiv": 120,
    "shiprocket": 120,
    "shippo": 180,
}
DEFAULT_PROVIDER_MINUTE_QUOTA = 120
MAX_PUBSUB_DELIVERY_ATTEMPTS = 5
_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")


class TenantBoundMessage(BaseModel):
    """Sanitized Pub/Sub webhook envelope (never carries raw secrets or customer PII)."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=4, max_length=40)
    provider: str = Field(min_length=2, max_length=60)
    topic: Literal[
        "webhooks-payments",
        "webhooks-commerce",
        "webhooks-creator",
        "webhooks-logistics",
        "webhooks-marketplaces",
    ]
    external_event_id: str = Field(min_length=1, max_length=120)
    event_type: str = Field(min_length=1, max_length=120)
    payload_sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    delivery_attempt: int = Field(ge=1, default=1)
    connection_id: str | None = Field(default=None, max_length=40)

    @property
    def message_key(self) -> str:
        if not _ID_PATTERN.match(self.external_event_id):
            raise ValueError("Invalid external_event_id characters.")
        return f"webhook:{self.tenant_id}:{self.provider}:{self.external_event_id}"


@dataclass(frozen=True)
class PulledEnvelope:
    ack_id: str
    data: bytes
    attributes: Mapping[str, str] = field(default_factory=dict)
    delivery_attempt: int = 1


class SubscriptionTransport(Protocol):
    def pull(self, subscription: str, *, max_messages: int = 20) -> Sequence[PulledEnvelope]: ...
    def ack(self, subscription: str, ack_ids: Sequence[str]) -> None: ...
    def nack(self, subscription: str, ack_ids: Sequence[str]) -> None: ...


class TasksTransport(Protocol):
    def create_http_task(
        self, *, queue_path: str, url: str, payload: bytes, service_account_email: str, audience: str
    ) -> str: ...


class GcpPubSubPullTransport:
    """Lazy Google Cloud Pub/Sub synchronous pull adapter (requires optional `gcp` deps)."""

    def __init__(self) -> None:
        from google.cloud import pubsub_v1

        self._client = pubsub_v1.SubscriberClient()

    def pull(self, subscription: str, *, max_messages: int = 20) -> list[PulledEnvelope]:
        resp = self._client.pull(request={"subscription": subscription, "max_messages": max_messages}, timeout=10)
        envelopes: list[PulledEnvelope] = []
        for received in resp.received_messages:
            msg = received.message
            envelopes.append(
                PulledEnvelope(
                    ack_id=received.ack_id,
                    data=bytes(msg.data),
                    attributes=dict(msg.attributes),
                    delivery_attempt=max(1, int(getattr(received, "delivery_attempt", 1) or 1)),
                )
            )
        return envelopes

    def ack(self, subscription: str, ack_ids: Sequence[str]) -> None:
        if ack_ids:
            self._client.acknowledge(request={"subscription": subscription, "ack_ids": list(ack_ids)})

    def nack(self, subscription: str, ack_ids: Sequence[str]) -> None:
        if ack_ids:
            self._client.modify_ack_deadline(
                request={"subscription": subscription, "ack_ids": list(ack_ids), "ack_deadline_seconds": 10}
            )


class GcpCloudTasksTransport:
    """Lazy Google Cloud Tasks OIDC wake dispatcher."""

    def __init__(self) -> None:
        from google.cloud import tasks_v2

        self._client = tasks_v2.CloudTasksClient()

    def create_http_task(
        self, *, queue_path: str, url: str, payload: bytes, service_account_email: str, audience: str
    ) -> str:
        from google.cloud import tasks_v2

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": url,
                "headers": {"Content-Type": "application/json"},
                "body": payload,
                "oidc_token": {"service_account_email": service_account_email, "audience": audience},
            }
        }
        created = self._client.create_task(request={"parent": queue_path, "task": task})
        return str(created.name)


@dataclass
class PullSummary:
    accepted: int = 0
    duplicates: int = 0
    nacked: int = 0
    dead_lettered: int = 0
    rejected: int = 0


def _active_tenant_exists(tenant_id: str) -> bool:
    with system_tx() as session:
        row = session.execute(
            select(Organization.id).where(Organization.id == tenant_id, Organization.deleted_at.is_(None))
        ).scalar_one_or_none()
        return row is not None


def _route_exhausted_to_owner_review(msg: TenantBoundMessage, *, reason: str, detail: str) -> None:
    logger.error(
        "job dead-lettered",
        extra={
            "tenant_id": msg.tenant_id,
            "provider": msg.provider,
            "external_event_id": msg.external_event_id,
            "topic": msg.topic,
            "reason": reason,
        },
    )
    if not _active_tenant_exists(msg.tenant_id):
        return
    with tenant_tx(msg.tenant_id) as session:
        session.add(
            Incident(
                id=new_id("inc"),
                tenant_id=msg.tenant_id,
                kind="webhook_dead_letter",
                severity="critical",
                summary=f"{msg.provider} webhook {msg.event_type} exhausted delivery retries and awaits review.",
                diagnosis={
                    "provider": msg.provider,
                    "topic": msg.topic,
                    "external_event_id": msg.external_event_id,
                    "event_type": msg.event_type,
                    "delivery_attempt": msg.delivery_attempt,
                    "reason": reason,
                    "detail": detail[:300],
                },
            )
        )
        events.notify(
            session,
            msg.tenant_id,
            kind="webhook.dead_letter",
            title=f"{msg.provider} event delivery needs owner review",
            body=f"Event {msg.event_type} ({msg.external_event_id}) could not be processed cleanly.",
            severity="action",
            link=f"/incidents/{msg.external_event_id}",
        )


def _persist_durable_webhook_job(msg: TenantBoundMessage) -> Literal["inserted", "duplicate"]:
    if not _active_tenant_exists(msg.tenant_id):
        raise ValueError(f"Unknown or deleted tenant {msg.tenant_id}")
    with tenant_tx(msg.tenant_id) as session:
        existing = session.execute(
            select(Job.id).where(
                Job.tenant_id == msg.tenant_id,
                Job.kind == "webhook.process",
                Job.dedupe_key == msg.message_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return "duplicate"
        queue.enqueue(
            session,
            "webhook.process",
            {
                "provider": msg.provider,
                "topic": msg.topic,
                "external_event_id": msg.external_event_id,
                "event_type": msg.event_type,
                "payload_sha256": msg.payload_sha256,
                "connection_id": msg.connection_id,
            },
            tenant_id=msg.tenant_id,
            dedupe_key=msg.message_key,
        )
        return "inserted"


class WebhookSubscriptionConsumer:
    """Pulls tenant-bound webhook envelopes and persists durable PostgreSQL inbox jobs."""

    def __init__(self, transport: SubscriptionTransport) -> None:
        self._transport = transport

    def drain(self, subscription: str, *, max_messages: int = 20) -> PullSummary:
        summary = PullSummary()
        ack_ids: list[str] = []
        nack_ids: list[str] = []

        for env in self._transport.pull(subscription, max_messages=max_messages):
            msg = self._parse_and_check_tenant(env)
            if msg is None:
                # Malformed or spoofed cross-tenant attribute: reject & ack so poison frames cannot spin forever.
                summary.rejected += 1
                ack_ids.append(env.ack_id)
                continue

            if msg.delivery_attempt >= MAX_PUBSUB_DELIVERY_ATTEMPTS:
                _route_exhausted_to_owner_review(
                    msg,
                    reason="max_delivery_attempts_reached",
                    detail=f"Delivery reached attempt {msg.delivery_attempt}; routed to owner review.",
                )
                summary.dead_lettered += 1
                ack_ids.append(env.ack_id)
                continue

            try:
                outcome = _persist_durable_webhook_job(msg)
            except Exception as exc:  # noqa: BLE001 - retry transient DB faults via Pub/Sub nack until DLQ threshold
                logger.warning(
                    "transient webhook inbox persist failure",
                    extra={"provider": msg.provider, "attempt": msg.delivery_attempt, "error": type(exc).__name__},
                )
                nack_ids.append(env.ack_id)
                summary.nacked += 1
                continue

            if outcome == "duplicate":
                summary.duplicates += 1
            else:
                summary.accepted += 1
            ack_ids.append(env.ack_id)

        if ack_ids:
            self._transport.ack(subscription, ack_ids)
        if nack_ids:
            self._transport.nack(subscription, nack_ids)
        return summary

    @staticmethod
    def _parse_and_check_tenant(env: PulledEnvelope) -> TenantBoundMessage | None:
        try:
            raw = json.loads(env.data.decode("utf-8"))
            if not isinstance(raw, dict):
                return None
            attr_tenant = (env.attributes.get("tenant_id") or "").strip()
            body_tenant = str(raw.get("tenant_id") or "").strip()
            if attr_tenant and body_tenant and attr_tenant != body_tenant:
                logger.warning("cross-tenant pubsub attribute mismatch rejected", extra={"attr": attr_tenant})
                return None
            if attr_tenant and not body_tenant:
                raw["tenant_id"] = attr_tenant
            raw.setdefault("delivery_attempt", env.delivery_attempt)
            return TenantBoundMessage.model_validate(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, ValueError):
            return None


class CloudTasksWakeDispatcher:
    """Rate-limited Cloud Tasks wake dispatcher enforcing per-provider quotas.

    Keeps PostgreSQL as the execution authority: the HTTP wake body contains only non-sensitive
    queue routing metadata while `worker.drain()` reads exact jobs from PostgreSQL.
    """

    def __init__(self, transport: TasksTransport) -> None:
        self._transport = transport
        self._window_counts: dict[tuple[str, str], int] = {}

    def queue_for_provider(self, provider: str) -> str:
        return PROVIDER_QUEUE_MAP.get(provider, "connector-actions")

    def enqueue_wake(self, *, tenant_id: str, provider: str, job_kind: str = "webhook.process") -> str:
        quota = PROVIDER_MINUTE_QUOTAS.get(provider, DEFAULT_PROVIDER_MINUTE_QUOTA)
        key = (tenant_id, provider)
        used = self._window_counts.get(key, 0)
        if used >= quota:
            raise GluonsError(
                "PROVIDER_QUOTA_EXCEEDED",
                f"Dispatch quota exceeded for {provider} ({quota}/min); task remains durably queued in PostgreSQL.",
                status=429,
            )

        settings = get_settings()
        queue_name = self.queue_for_provider(provider)
        project = os.environ.get("GLUONS_GCP_PROJECT_ID") or settings.gcp_project_id or "local"
        region = os.environ.get("GLUONS_GCP_REGION") or settings.gcp_region or "us-central1"
        prefix = os.environ.get("GLUONS_PREFIX") or f"gluons-{settings.env}"
        wake_url = settings.worker_wake_url or os.environ.get("GLUONS_WORKER_WAKE_URL") or ""
        sa_email = settings.worker_service_account or os.environ.get("GLUONS_WORKER_SERVICE_ACCOUNT") or ""
        audience = os.environ.get("GLUONS_WORKER_WAKE_AUDIENCE") or wake_url
        if not wake_url or not sa_email:
            raise GluonsError("CONFIGURATION_REQUIRED", "Configure worker wake URL and service account.", status=409)

        queue_path = f"projects/{project}/locations/{region}/queues/{prefix}-{queue_name}"
        payload = json.dumps({"tenant_id": tenant_id, "provider": provider, "job_kind": job_kind}).encode("utf-8")
        task_name = self._transport.create_http_task(
            queue_path=queue_path,
            url=wake_url,
            payload=payload,
            service_account_email=sa_email,
            audience=audience,
        )
        self._window_counts[key] = used + 1
        return task_name


def drain_configured_subscriptions(transport: SubscriptionTransport | None = None) -> dict[str, int]:
    """Pull from subscriptions listed in `GLUONS_MANAGED_WEBHOOK_SUBSCRIPTIONS` (comma-separated)."""
    configured = [
        item.strip()
        for item in os.environ.get("GLUONS_MANAGED_WEBHOOK_SUBSCRIPTIONS", "").split(",")
        if item.strip()
    ]
    if not configured:
        return {"accepted": 0, "duplicates": 0, "nacked": 0, "dead_lettered": 0, "rejected": 0}
    consumer = WebhookSubscriptionConsumer(transport or GcpPubSubPullTransport())
    totals = PullSummary()
    for sub in configured:
        res = consumer.drain(sub)
        totals.accepted += res.accepted
        totals.duplicates += res.duplicates
        totals.nacked += res.nacked
        totals.dead_lettered += res.dead_lettered
        totals.rejected += res.rejected
    return {
        "accepted": totals.accepted,
        "duplicates": totals.duplicates,
        "nacked": totals.nacked,
        "dead_lettered": totals.dead_lettered,
        "rejected": totals.rejected,
    }
