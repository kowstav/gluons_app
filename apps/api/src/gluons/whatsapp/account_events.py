"""What Meta says about a business's WhatsApp account: access taken away, account deleted, blocked or limited."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from gluons import events
from gluons.connections import removal
from gluons.core import fingerprint, new_id, utcnow
from gluons.db.models import Connection, WebhookInbox
from gluons.db.session import system_tx

REMOVED = {"PARTNER_REMOVED": "Gluons' access was removed in Meta Business settings.",
           "PARTNER_APP_UNINSTALLED": "The Gluons app was removed in Meta Business settings.",
           "ACCOUNT_DELETED": "The WhatsApp Business account was deleted."}


def _trouble(value: dict[str, Any]) -> tuple[str, str] | None:
    if value["event"] == "ACCOUNT_RESTRICTION":
        return "Meta limited your WhatsApp account", "Some messages may not go out. Open WhatsApp Manager to see why and until when."
    state = (value.get("ban_info") or {}).get("waba_ban_state") if isinstance(value.get("ban_info"), dict) else None
    if value["event"] == "DISABLED_UPDATE" and state in ("DISABLE", "SCHEDULE_FOR_DISABLE"):
        return ("Meta turned off your WhatsApp account" if state == "DISABLE" else "Meta plans to turn off your WhatsApp account",
                "Open WhatsApp Manager to see why and to ask for a review. Gluons can't appeal for you.")
    return None


def receive(entry: dict[str, Any], value: dict[str, Any]) -> int:
    """The body's signature was checked before this. Returns how many connections it changed."""
    event = value.get("event")
    if event not in REMOVED and event not in ("ACCOUNT_RESTRICTION", "DISABLED_UPDATE"):
        return 0
    info = value.get("waba_info")
    account = str((info.get("waba_id") if isinstance(info, dict) else None) or entry.get("id") or "")
    try:
        at = datetime.fromtimestamp(int(entry["time"]), UTC)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return 0
    if not account:
        return 0
    changed = 0
    with system_tx() as session:
        new = session.execute(insert(WebhookInbox).values(
            id=new_id("whk"), provider="whatsapp_account", event_id=f"{account[:60]}:{event}:{int(at.timestamp())}", event_type=event,
            payload_hash=fingerprint(value), payload={"account_id": account[:60]}, status="processed", processed_at=utcnow(),
        ).on_conflict_do_nothing(constraint="uq_webhook_provider_event").returning(WebhookInbox.id)).first()
        if new is None:
            return 0
        known = session.execute(select(Connection.id, Connection.metadata_json, Connection.created_at).where(
            Connection.provider == "whatsapp_business", Connection.disconnected_at.is_(None))).all()
        for connection_id, metadata, created_at in known:
            accounts = metadata.get("account_ids") or [metadata.get("account_id")]
            # An event from before this connection was made speaks of an earlier one.
            if account not in accounts or at < created_at:
                continue
            row = session.get(Connection, connection_id, with_for_update=True)
            if row is None or row.disconnected_at:
                continue
            if event in REMOVED and accounts == [account]:
                changed += removal.close(session, row, by="meta_webhook", event_type="whatsapp.access_removed", detail=REMOVED[event],
                                         title="WhatsApp was disconnected", body=f"{REMOVED[event]} Automations that used the number are paused.")
                continue
            # With several accounts behind one number, Meta doesn't say which one the number belongs to.
            told = _trouble(value) if event not in REMOVED else (
                "Check your WhatsApp connection", f"{REMOVED[event]} It was one of several accounts you shared, so check that the number still works.")
            if told is not None:
                events.notify(session, row.tenant_id, kind="connection_changed", severity="action", link="/connections", title=told[0], body=told[1],
                              resource_type="connection", resource_id=row.id)
                changed += 1
    return changed
