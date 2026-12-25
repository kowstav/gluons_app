"""Periodic trial expiry and anomaly scans. Importing this module registers both with the worker."""
from __future__ import annotations

import logging

from sqlalchemy import select

from gluons import billing, external_identity_intents, reports, trials
from gluons.db.models import Automation, Job, Organization
from gluons.db.session import system_tx
from gluons.runtime import worker

logger = logging.getLogger("gluons.analytics_jobs")

EXPIRE_TRIALS = "trials.expire"
SCAN_ANOMALIES = "reports.anomalies"
HOUSEKEEPING_HOLDS = "housekeeping.runtime"


def _tenants() -> list[str]:
    with system_tx() as session:
        return list(
            session.execute(
                select(Automation.tenant_id)
                .join(Organization, Organization.id == Automation.tenant_id)
                .where(Organization.deleted_at.is_(None))
                .distinct()
            ).scalars()
        )


@worker.handler(EXPIRE_TRIALS)
def _expire_trials(job: Job, worker_id: str) -> None:
    for tenant_id in _tenants():
        try:
            trials.expire_due(tenant_id)
        except Exception:
            logger.exception("trial expiry scan failed for tenant", extra={"tenant_id": tenant_id})


@worker.handler(SCAN_ANOMALIES)
def _scan_anomalies(job: Job, worker_id: str) -> None:
    for tenant_id in _tenants():
        try:
            reports.detect_anomalies(tenant_id)
        except Exception:
            logger.exception("anomaly scan failed for tenant", extra={"tenant_id": tenant_id})


@worker.handler(HOUSEKEEPING_HOLDS)
def _housekeeping_runtime(job: Job, worker_id: str) -> None:
    external_identity_intents.purge_expired()
    billing.purge_expired_holds()


worker.PERIODIC[EXPIRE_TRIALS] = 3600
worker.PERIODIC[SCAN_ANOMALIES] = 900
worker.PERIODIC[HOUSEKEEPING_HOLDS] = 3600
