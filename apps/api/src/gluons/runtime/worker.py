"""Background worker. Runs independently of any web request or assistant conversation."""
from __future__ import annotations

import logging
import os
import socket
import time
from collections.abc import Callable
from datetime import timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import select

from gluons import approvals, events, gateway, queue, recovery
from gluons.config import get_settings
from gluons.core import GluonsError, count, new_id, utcnow
from gluons.db.models import Automation, Incident, Job, Organization, OutboxEvent
from gluons.db.session import system_tx, tenant_tx
from gluons.observability import bind, configure_logging
from gluons.runtime import daily, engine, lifecycle

logger = logging.getLogger("gluons.worker")

Handler = Callable[[Job, str], None]
HANDLERS: dict[str, Handler] = {}


class RetryLater(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = retry_after


class WaitForAccount(Exception):
    """The mailbox or service is down, or waits for the owner. The work is fine, so it isn't counted as a failure."""

    def __init__(self, reason: str, *, delay: float, within: timedelta) -> None:
        super().__init__(reason)
        self.delay, self.within = delay, within


GMAIL_DOWN = frozenset({"GMAIL_UNAVAILABLE", "EXTERNAL_UNAVAILABLE"})
GMAIL_LAPSED = frozenset({"GMAIL_RECONNECT_REQUIRED", "GMAIL_CONNECTION_REQUIRED", "CONNECTION_REAUTH_REQUIRED", "CONNECTION_REQUIRED"})


def _wait_for_gmail(job: Job, exc: GluonsError, *, keep: bool) -> None:
    """Turns a mailbox problem into a wait and one alert. `keep` is for work that nothing else would queue again."""
    from gluons.connections.health import mark_needs_reauth

    connection_id = job.payload["connection_id"]
    if exc.code == "GMAIL_BUSY":
        raise WaitForAccount(exc.message, delay=15, within=timedelta(hours=1))
    if exc.code in GMAIL_DOWN:
        if job.created_at <= utcnow() - timedelta(minutes=10):
            with tenant_tx(job.tenant_id) as session:
                events.notify_once(session, job.tenant_id, kind="provider_unreachable", resource_id=connection_id, every=timedelta(hours=6),
                                   title="Gmail isn't answering", link="/connections", resource_type="connection",
                                   body="New orders wait in the mailbox and are read as soon as it answers. Nothing is lost.")
        raise WaitForAccount(exc.message, delay=60, within=timedelta(days=2))
    if exc.code in GMAIL_LAPSED:
        if mark_needs_reauth(job.tenant_id, connection_id, exc.message) and keep:
            raise WaitForAccount(exc.message, delay=300, within=timedelta(days=14))
        return
    raise exc


def handler(kind: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return register


@handler("run.advance")
def _run_advance(job: Job, worker_id: str) -> None:
    result = engine.advance(job.tenant_id, job.payload["run_id"], worker_id)
    if result.retry_after is not None:
        raise RetryLater(result.retry_after)


@handler("gmail.sync")
def _gmail_sync(job: Job, worker_id: str) -> None:
    from gluons.connections.gmail_sync import sync_connection
    try:
        sync_connection(job.tenant_id, job.payload["connection_id"])
    except GluonsError as exc:
        _wait_for_gmail(job, exc, keep=False)  # Maintenance queues the next look once the account is back.


@handler("gmail.ingest")
def _gmail_ingest(job: Job, worker_id: str) -> None:
    from gluons.connections.gmail_sync import ingest_or_hold
    try:
        ingest_or_hold(job.tenant_id, job.payload["connection_id"], job.payload["message_id"])
    except GluonsError as exc:
        _wait_for_gmail(job, exc, keep=True)


@handler("gmail.maintain")
def _gmail_maintain(job: Job, worker_id: str) -> None:
    from gluons.connections.gmail_sync import maintain
    maintain()


@handler("notifications.deliver")
def _deliver_notifications(job: Job, worker_id: str) -> None:
    events.deliver_urgent()


@handler("notifications.push")
def _push_notifications(job: Job, worker_id: str) -> None:
    from gluons import push
    push.deliver()


@handler("connections.health")
def _connection_health(job: Job, worker_id: str) -> None:
    from gluons.connections.health import check_all
    check_all()


@handler("housekeeping.purge")
def _housekeeping(job: Job, worker_id: str) -> None:
    """Rows anyone can create without signing in, ended sign-ins and provider webhook data past their retention."""
    from gluons import email_sign_in, identity, passkey_sign_in, passkeys, provider_webhooks, push, ratelimit
    from gluons.commerce.install import purge_stale as purge_installs
    from gluons.oauth.service import purge_stale as purge_oauth
    purge_oauth()
    purge_installs()
    email_sign_in.purge_expired()
    passkeys.purge_expired()
    passkey_sign_in.purge_expired()
    ratelimit.purge()
    identity.purge_ended()
    push.purge_replaced()
    provider_webhooks.purge_expired()


@handler("organizations.purge")
def _purge_organizations(job: Job, worker_id: str) -> None:
    from gluons.deletion import purge_due
    purge_due()


@handler("oauth.purge")
def _purge_oauth(job: Job, worker_id: str) -> None:
    """Kept so jobs queued before the housekeeping rename still run."""
    from gluons.oauth.service import purge_stale
    purge_stale()


@handler("whatsapp.process")
def _whatsapp_process(job: Job, worker_id: str) -> None:
    from gluons.whatsapp.service import process_event
    process_event(job.tenant_id, job.payload["inbox_id"])


@handler("automation.finalize_cancel")
def _finalize_cancel(job: Job, worker_id: str) -> None:
    if not lifecycle.finalize_cancel(job.tenant_id, job.payload["automation_id"]):
        raise RetryLater(5)


@handler("approvals.expire")
def _expire_approvals(job: Job, worker_id: str) -> None:
    with system_tx() as session:
        approvals.expire_due(session)


@handler("reconcile.sweep")
def _reconcile_sweep(job: Job, worker_id: str) -> None:
    """Surfaces writes left in doubt, so a stuck action cannot stay invisible."""
    with system_tx() as session:
        tenants = session.execute(select(Automation.tenant_id).distinct()).scalars().all()
    for tenant_id in tenants:
        recovery.wake_new_month(tenant_id)
        stale = gateway.reconcile_stale(tenant_id)
        if not stale:
            continue
        with tenant_tx(tenant_id) as session:
            for item in stale:
                seen = session.execute(
                    select(Incident.id).where(
                        Incident.kind == "stale_action",
                        Incident.diagnosis["receipt_id"].as_string() == item["receipt_id"],
                    )
                ).first()
                if seen is None:
                    session.add(
                        Incident(
                            id=new_id("inc"),
                            tenant_id=tenant_id,
                            kind="stale_action",
                            severity="critical",
                            run_id=item["run_id"],
                            summary=f"{item['action']} has been unresolved for too long.",
                            diagnosis=item,
                        )
                    )
                    events.notify(session, tenant_id, kind="stale_action", severity="action", title="A write never got a clear answer",
                                  body="Check whether the record exists before anything is sent again.", link="/incidents",
                                  resource_type="action_receipt", resource_id=item["receipt_id"])
        recovery.sweep(tenant_id)


@handler("outbox.publish")
def _publish_outbox(job: Job, worker_id: str) -> None:
    settings = get_settings()
    with system_tx() as session:
        rows = (
            session.execute(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.created_at)
                .limit(200)
                .with_for_update(skip_locked=True)
            )
            .scalars()
            .all()
        )
        for event in rows:
            event.attempts += 1
            if settings.pubsub_events_topic:
                _publish(settings.pubsub_events_topic, event)
            event.published_at = utcnow()


@lru_cache
def _publisher() -> Any:
    from google.cloud import pubsub_v1  # imported lazily: optional 'gcp' extra

    # The client refuses an ordering key unless ordering is switched on here.
    return pubsub_v1.PublisherClient(publisher_options=pubsub_v1.types.PublisherOptions(enable_message_ordering=True))


def _publish(topic: str, event: OutboxEvent) -> None:
    import json

    publisher = _publisher()
    ordering_key = event.tenant_id or ""
    try:
        publisher.publish(
            topic,
            json.dumps({"id": event.id, "topic": event.topic, "payload": event.payload}).encode(),
            ordering_key=ordering_key,
        ).result(timeout=10)
    except Exception:
        # A failed publish pauses its ordering key until resumed, which would block the tenant.
        if ordering_key:
            publisher.resume_publish(topic, ordering_key)
        raise


def _dead_letter(job: Job, error: str) -> None:
    logger.error("job dead-lettered", extra={"job_id": job.id, "kind": job.kind, "tenant_id": job.tenant_id})
    if job.tenant_id is None:
        return
    with tenant_tx(job.tenant_id) as session:
        incident = Incident(
            id=new_id("inc"),
            tenant_id=job.tenant_id,
            kind="dead_letter",
            severity="critical",
            run_id=job.payload.get("run_id"),
            summary=f"Background job {job.kind} stopped after {count(job.attempts, 'attempt')}.",
            diagnosis={"job_id": job.id, "kind": job.kind, "error": error[:2000]},
        )
        session.add(incident)
        events.notify(
            session,
            job.tenant_id,
            kind="job.dead_letter",
            title=f"Background job {job.kind} failed",
            body=incident.summary,
            severity="action",
            link=f"/incidents/{incident.id}",
            resource_type="incident",
            resource_id=incident.id,
        )


def _handle(job: Job, worker_id: str) -> None:
    fn = HANDLERS.get(job.kind)
    if fn is None:
        if queue.fail(job, f"no handler for {job.kind}") == "dead":
            _dead_letter(job, f"no handler for {job.kind}")
        return
    try:
        fn(job, worker_id)
    except RetryLater as retry:
        if queue.fail(job, "not ready", retry_after=retry.retry_after) == "dead":
            _dead_letter(job, "The work was still busy after every attempt.")
        return
    except WaitForAccount as wait:
        if not queue.postpone(job, str(wait), delay=wait.delay, within=wait.within) and queue.fail(job, str(wait)) == "dead":
            _dead_letter(job, str(wait))
        return
    except Exception as exc:  # noqa: BLE001 - a failing job must never stop the worker
        logger.exception("job failed", extra={"job_id": job.id, "kind": job.kind})
        if queue.fail(job, f"{type(exc).__name__}: {exc}") == "dead":
            _dead_letter(job, str(exc))
        return
    queue.complete(job)


def run_once(worker_id: str | None = None, *, limit: int = 10) -> int:
    settings = get_settings()
    worker = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    jobs = queue.claim(worker, limit=limit, lease_seconds=settings.worker_lease_seconds)
    for job in jobs:
        with bind(job_id=job.id, job_kind=job.kind, tenant_id=job.tenant_id):
            _handle(job, worker)
    return len(jobs)


def drain(worker_id: str = "drain", *, max_rounds: int = 100) -> int:
    """Runs until nothing is due. Used by tests and one-shot Cloud Run jobs."""
    total = 0
    for _ in range(max_rounds):
        finished = run_once(worker_id)
        total += finished
        if finished == 0:
            break
    return total


PERIODIC: dict[str, int] = {"approvals.expire": 60, "reconcile.sweep": 300, "outbox.publish": 15, "gmail.maintain": 300, "notifications.deliver": 60, "notifications.push": 15, "housekeeping.purge": 3600, "connections.health": 21600, "organizations.purge": 3600}

# Register analytics periodic handlers (`trials.expire`, `reports.anomalies`) on worker startup.
import gluons.analytics_jobs as _analytics_jobs  # noqa: E402, F401
import gluons.provider_webhook_jobs as _provider_webhook_jobs  # noqa: E402, F401
import gluons.vault_rotation as _vault_rotation  # noqa: E402, F401


def scheduler_tick() -> None:
    now = utcnow()
    with system_tx() as session:
        for kind, seconds in PERIODIC.items():
            bucket = int(now.timestamp()) // seconds
            queue.enqueue(session, kind, {}, tenant_id=None, dedupe_key=f"periodic:{kind}:{bucket}")
    with system_tx() as session:
        automations = list(
            session.execute(
                select(Automation, Organization.timezone)
                .join(Organization, Organization.id == Automation.tenant_id)
                .where(
                    Organization.deleted_at.is_(None),
                    Automation.status.in_(("active", "trial_shadow", "trial_replay")),
                    Automation.trigger["kind"].as_string().in_(("interval", "daily")),
                )
            ).all()
        )
    for automation, timezone in automations:
        try:
            if automation.trigger["kind"] == "daily":
                _enqueue_daily_run(automation, timezone, now)
            else:
                _enqueue_interval_run(automation, now)
        except Exception:
            logger.exception("schedule enqueue failed", extra={"automation_id": automation.id, "tenant_id": automation.tenant_id})


def _enqueue_daily_run(automation: Automation, timezone: str | None, now: Any) -> None:
    slot = daily.due(automation.trigger, timezone, now, automation.created_at)
    if slot is not None:
        lifecycle.submit_event(automation.tenant_id, automation.id, source="schedule", source_event_id=f"schedule:{slot}",
                               payload={"scheduled_at": now.isoformat(), "scheduled_for": slot, "time_zone": timezone}, actor="scheduler")


def _enqueue_interval_run(automation: Automation, now: Any) -> None:
    seconds = automation.trigger.get("seconds", 3600)
    if type(seconds) is not int or seconds < 1:
        logger.warning("ignoring invalid interval trigger seconds", extra={"automation_id": automation.id, "seconds": seconds})
        return
    bucket = int(now.timestamp()) // seconds
    lifecycle.submit_event(
        automation.tenant_id,
        automation.id,
        source="schedule",
        source_event_id=f"schedule:{bucket}",
        payload={"scheduled_at": now.isoformat()},
        actor="scheduler",
    )


def main() -> None:
    configure_logging()
    settings = get_settings()
    last_tick = utcnow() - timedelta(seconds=60)
    while True:
        if utcnow() - last_tick >= timedelta(seconds=15):
            scheduler_tick()
            last_tick = utcnow()
        if run_once() == 0:
            time.sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
