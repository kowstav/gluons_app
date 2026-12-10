"""Worker handler for verified provider webhooks. Imported by the worker at startup."""
from __future__ import annotations

from gluons import provider_webhooks
from gluons.db.models import Job
from gluons.runtime import worker


@worker.handler(provider_webhooks.PROCESS_JOB)
def _process(job: Job, worker_id: str) -> None:
    provider_webhooks.process(job.tenant_id, job.payload["event_id"])
