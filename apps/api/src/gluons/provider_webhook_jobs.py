"""Worker handlers for verified provider webhooks and for carriers that send none. Imported by the worker at startup."""
from __future__ import annotations

from gluons import provider_webhooks
from gluons.commerce import digital, payments, shipping
from gluons.connectors.payments import PAGES
from gluons.db.models import Job, ProviderWebhookEvent
from gluons.db.session import tenant_tx
from gluons.runtime import worker


@worker.handler(provider_webhooks.PROCESS_JOB)
def _process(job: Job, worker_id: str) -> None:
    provider_webhooks.process(job.tenant_id, job.payload["event_id"])
    _follow_parcel(job.tenant_id, job.payload["event_id"])
    _follow_payment(job.tenant_id, job.payload["event_id"])


@worker.handler(shipping.POLL_JOB)
def _poll_parcel(job: Job, worker_id: str) -> None:
    shipping.poll(job.tenant_id, job.payload["awb_receipt_id"], job.payload["number"])


def _follow_parcel(tenant_id: str, event_id: str) -> None:
    """A tracking update makes Gluons ask the carrier about parcels it bought labels for."""
    with tenant_tx(tenant_id) as session:
        event = session.get(ProviderWebhookEvent, event_id)
        if event is None or event.provider != "shippo" or event.event_type != "track_updated" or event.status == "dead_letter":
            return
        connection_id, summary = event.connection_id, dict(event.summary or {})
    shipping.on_tracking_event(tenant_id, connection_id, summary)


def _follow_payment(tenant_id: str, event_id: str) -> None:
    """A payment update makes Gluons read the money for pages it made, then open or end what was sold."""
    with tenant_tx(tenant_id) as session:
        event = session.get(ProviderWebhookEvent, event_id)
        if event is None or event.provider not in PAGES.values() or event.status == "dead_letter":
            return
        connection_id, event_type, summary = event.connection_id, event.event_type, dict(event.summary or {})
    for view in payments.on_event(tenant_id, connection_id, event_type, summary):
        digital.follow_payment(tenant_id, view)
