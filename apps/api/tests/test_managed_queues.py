"""Managed Pub/Sub subscription consumer & Cloud Tasks dispatcher bridge tests."""
from __future__ import annotations

import hashlib
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.core import GluonsError
from gluons.db.models import Incident, Job, Notification
from gluons.db.session import tenant_tx
from gluons.runtime import managed_queues
from gluons.runtime.managed_queues import (
    CloudTasksWakeDispatcher,
    PulledEnvelope,
    WebhookSubscriptionConsumer,
)
from helpers import World


class FakePullTransport:
    def __init__(self, envelopes: list[PulledEnvelope]) -> None:
        self.envelopes = list(envelopes)
        self.acked: list[str] = []
        self.nacked: list[str] = []

    def pull(self, subscription: str, *, max_messages: int = 20) -> list[PulledEnvelope]:
        batch = self.envelopes[:max_messages]
        self.envelopes = self.envelopes[max_messages:]
        return batch

    def ack(self, subscription: str, ack_ids: list[str]) -> None:
        self.acked.extend(ack_ids)

    def nack(self, subscription: str, ack_ids: list[str]) -> None:
        self.nacked.extend(ack_ids)


class FakeTasksTransport:
    def __init__(self) -> None:
        self.created: list[dict] = []

    def create_http_task(
        self, *, queue_path: str, url: str, payload: bytes, service_account_email: str, audience: str
    ) -> str:
        self.created.append(
            {
                "queue_path": queue_path,
                "url": url,
                "payload": json.loads(payload.decode("utf-8")),
                "service_account_email": service_account_email,
                "audience": audience,
            }
        )
        return f"{queue_path}/tasks/{len(self.created)}"


def _envelope(ack_id: str, tenant_id: str, provider: str, event_id: str, *, attempt: int = 1, attr_tenant: str | None = None) -> PulledEnvelope:
    body = {
        "tenant_id": tenant_id,
        "provider": provider,
        "topic": "webhooks-marketplaces" if provider == "etsy" else "webhooks-payments",
        "external_event_id": event_id,
        "event_type": "listing.updated" if provider == "etsy" else "invoice.paid",
        "payload_sha256": hashlib.sha256(f"{provider}:{event_id}".encode()).hexdigest(),
        "delivery_attempt": attempt,
    }
    attrs = {"tenant_id": attr_tenant or tenant_id}
    return PulledEnvelope(ack_id=ack_id, data=json.dumps(body).encode("utf-8"), attributes=attrs, delivery_attempt=attempt)


def test_webhook_subscription_consumer_persists_dedupes_retries_and_routes_exhausted(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    other = World.create("Isolated Tenant")
    envelopes = [
        _envelope("ack-1", world.tenant_id, "stripe", "evt_paid_1"),
        _envelope("ack-2-dup", world.tenant_id, "stripe", "evt_paid_1"),
        _envelope("ack-3-spoof", world.tenant_id, "stripe", "evt_spoof", attr_tenant=other.tenant_id),
        _envelope("ack-4-badjson", world.tenant_id, "stripe", "evt_x"),
        _envelope("ack-5-dead", world.tenant_id, "etsy", "evt_dead_1", attempt=5),
    ]
    envelopes[3] = PulledEnvelope(ack_id="ack-4-badjson", data=b"{not-json", attributes={"tenant_id": world.tenant_id})

    transport = FakePullTransport(envelopes)
    consumer = WebhookSubscriptionConsumer(transport)
    with caplog.at_level(logging.ERROR, logger="gluons.managed_queues"):
        summary = consumer.drain("projects/p/subscriptions/gluons-staging-webhooks-payments-worker")

    assert summary.accepted == 1
    assert summary.duplicates == 1
    assert summary.rejected == 2
    assert summary.dead_lettered == 1
    assert transport.acked == ["ack-1", "ack-2-dup", "ack-3-spoof", "ack-4-badjson", "ack-5-dead"]
    assert transport.nacked == []
    assert any(rec.message == "job dead-lettered" for rec in caplog.records)

    with tenant_tx(world.tenant_id, world.user_id) as session:
        jobs = session.execute(select(Job).where(Job.kind == "webhook.process", Job.tenant_id == world.tenant_id)).scalars().all()
        assert len(jobs) == 1
        assert jobs[0].dedupe_key == f"webhook:{world.tenant_id}:stripe:evt_paid_1"

        inc = session.execute(select(Incident).where(Incident.kind == "webhook_dead_letter")).scalar_one()
        assert inc.severity == "critical" and inc.diagnosis["external_event_id"] == "evt_dead_1"

        notice = session.execute(select(Notification).where(Notification.kind == "webhook.dead_letter")).scalar_one()
        assert notice.severity == "action"

    # Cross-tenant isolation via forced RLS: unrelated org sees zero incidents or notifications.
    with tenant_tx(other.tenant_id, other.user_id) as session:
        assert session.execute(select(Incident)).scalars().all() == []
        assert session.execute(select(Notification)).scalars().all() == []

    # Transient persistence error triggers Pub/Sub nack for retry (zero false ack).
    def failing_persist(_msg):
        raise RuntimeError("transient connection drop")

    monkeypatch.setattr(managed_queues, "_persist_durable_webhook_job", failing_persist)
    nack_transport = FakePullTransport([_envelope("ack-transient", world.tenant_id, "stripe", "evt_retry_1", attempt=2)])
    nack_summary = WebhookSubscriptionConsumer(nack_transport).drain("projects/p/subscriptions/sub-1")
    assert nack_summary.nacked == 1
    assert nack_transport.acked == []
    assert nack_transport.nacked == ["ack-transient"]


def test_cloud_tasks_wake_dispatcher_routing_quotas_and_oidc_wake_auth(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "worker_wake_url", "https://gluons-staging-worker.run.app/internal/worker/wake")
    monkeypatch.setattr(settings, "worker_service_account", "gluons-scheduler@test.iam.gserviceaccount.com")
    monkeypatch.setenv("GLUONS_GCP_PROJECT_ID", "gluons-staging-test")
    monkeypatch.setenv("GLUONS_GCP_REGION", "us-central1")
    monkeypatch.setenv("GLUONS_PREFIX", "gluons-staging")

    tasks = FakeTasksTransport()
    dispatcher = CloudTasksWakeDispatcher(tasks)
    task_name = dispatcher.enqueue_wake(tenant_id=world.tenant_id, provider="etsy")
    assert task_name.startswith("projects/gluons-staging-test/locations/us-central1/queues/gluons-staging-marketplace-sync/")
    assert dispatcher.queue_for_provider("beehiiv") == "creator-campaign-sync"
    assert dispatcher.queue_for_provider("shippo") == "logistics-labels"
    assert tasks.created[0]["service_account_email"] == "gluons-scheduler@test.iam.gserviceaccount.com"
    assert tasks.created[0]["audience"] == "https://gluons-staging-worker.run.app/internal/worker/wake"

    monkeypatch.setitem(managed_queues.PROVIDER_MINUTE_QUOTAS, "etsy", 1)
    with pytest.raises(GluonsError, match="quota exceeded"):
        dispatcher.enqueue_wake(tenant_id=world.tenant_id, provider="etsy")

    # Protected internal wake route rejects unauthenticated/wrong-token callers before draining subscriptions.
    with TestClient(create_app()) as client:
        assert client.post("/internal/worker/wake").status_code == 401
        assert client.post("/internal/worker/wake", headers={"Authorization": "Bearer forged.jwt.token"}).status_code == 401
