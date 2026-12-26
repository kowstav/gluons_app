"""Closes Gluons' side when a provider says the business took its access away.

The provider already ended the access. So this forgets the credential, stops the work that used the account and tells the
owner. It never calls the provider.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import audit, events, vault
from gluons.core import utcnow
from gluons.db.models import Automation, Connection, ProviderEventSubscription

ENDED = ("cancelled", "cancel_requested", "completed", "failed_terminal")


def close(session: Session, connection: Connection, *, by: str, event_type: str, detail: str, title: str, body: str) -> bool:
    """False when it was closed before, so a repeated event changes nothing."""
    if connection.disconnected_at:
        return False
    tenant_id = connection.tenant_id
    if connection.credential_ref:
        vault.destroy(session, tenant_id, connection.credential_ref)
        connection.credential_ref = None
    connection.status, connection.disconnected_at, connection.disconnected_by = "disconnected", utcnow(), by
    connection.status_detail = detail
    connection.version += 1
    for automation in session.scalars(select(Automation).where(Automation.tenant_id == tenant_id).with_for_update()):
        bound = set((automation.config.get("connections") or {}).values()) | set(automation.source_connections or [])
        if connection.id in bound and automation.status not in ENDED:
            automation.status, automation.version = "waiting_external", automation.version + 1
    for subscription in session.scalars(select(ProviderEventSubscription).where(ProviderEventSubscription.connection_id == connection.id)):
        subscription.status = "disabled"
    audit.record(session, tenant_id=tenant_id, category="permission", event_type=event_type, actor=by, resource_type="connection", resource_id=connection.id)
    events.notify(session, tenant_id, kind="connection_removed", severity="action", link="/connections", title=title, body=body,
                  resource_type="connection", resource_id=connection.id)
    return True
