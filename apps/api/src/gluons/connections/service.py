"""Owner-bound, expiring account linking. A connection never grants permission to act."""
from __future__ import annotations

import base64
import hashlib
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import select

from gluons import audit, recovery, vault
from gluons.actions import ProviderError
from gluons.authz import Principal, Role
from gluons.config import get_settings
from gluons.connections import erpnext, etsy_oauth, google, keyed
from gluons.core import GluonsError, fingerprint, forbidden, new_id, new_secret_token, not_found, token_hash, utcnow
from gluons.db.models import Automation, Connection, ConnectionSession, LaunchPlan, Organization, Plan, ProviderEventSubscription
from gluons.db.session import tenant_tx
from gluons.providers import accounts

PROVIDER_REQUIREMENTS = {
    "gmail": "Configure Google Web OAuth client and consent screen; authorize the registered callback.",
    "whatsapp_business": "Open this setup in Gluons Web and choose Connect WhatsApp Business. Meta's own window handles the sign-in.",
    "shopify": "Install Gluons from Shopify, then choose this business. Approved pilot shops can also connect here by domain.",
    "elevenlabs": "Set up a phone route on the Business channels page. A real inbound test call is required.",
    "erpnext": "Connect a restricted ERPNext service account for the configured pilot site.",
}


def _owner_browser(principal: Principal) -> None:
    principal.require("connections:manage")
    if principal.kind != "user" or not principal.session_id:
        raise GluonsError("OWNER_WEB_REQUIRED", "Continue account authorization in Gluons Web.", status=403)


def _next_step(provider: str) -> str | None:
    if keyed.get(provider) is None:
        return PROVIDER_REQUIREMENTS.get(provider)
    if keyed.enabled(provider):
        return "Open this link in Gluons Web and paste the key there. Never paste a key into a chat."
    return "Key connections for this provider are not switched on for this deployment yet. Its simulator stays available."


def _session(row: ConnectionSession) -> dict[str, Any]:
    status = "expired" if row.expires_at <= utcnow() and row.consumed_at is None else row.status
    if row.provider == "erpnext" or keyed.get(row.provider):
        path = f"/connect/{row.provider}/{row.id}"
    else:
        path = f"/setup/{row.id}"
    return {
        "session_id": row.id, "provider": row.provider, "status": status,
        "expires_at": row.expires_at.isoformat(), "connection_id": row.connection_id,
        "requested_capabilities": row.requested_capabilities, "requested_scopes": row.requested_scopes,
        "next_step": row.failure_reason or _next_step(row.provider),
        "setup_url": get_settings().public_web_url.rstrip("/") + path,
    }


def _connection(row: Connection) -> dict[str, Any]:
    return {
        "id": row.id, "provider": row.provider, "account_display": row.account_display,
        "external_account_id": row.external_account_id, "scopes": row.granted_scopes,
        "status": row.status, "environment": row.environment, "version": row.version,
        "account_confirmed": row.account_confirmed_at is not None,
        "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
        "token_expires_at": row.token_expires_at.isoformat() if row.token_expires_at else None,
        "health": row.status_detail,
    }


def begin_session(principal: Principal, provider: str, *, capabilities: list[str], automation_plan_id: str | None = None) -> dict:
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return begin_session_in_transaction(session, principal, provider, capabilities=capabilities, automation_plan_id=automation_plan_id)


def begin_session_in_transaction(session: Any, principal: Principal, provider: str, *, capabilities: list[str], automation_plan_id: str | None = None) -> dict:
    """Create a connection handoff inside the caller's tenant transaction."""
    principal.require("connections:manage")
    if provider == "whatsapp" or provider == "whatsapp_personal":
        raise GluonsError("PERSONAL_WHATSAPP_UNSUPPORTED", "Use the official WhatsApp Business Platform onboarding.", status=422)
    if provider not in PROVIDER_REQUIREMENTS and keyed.get(provider) is None:
        raise GluonsError("PROVIDER_UNSUPPORTED", "This provider is not available.", status=422)
    scopes = google.scopes_for(capabilities) if provider == "gmail" else []
    erp_target = erpnext.target() if provider == "erpnext" else None
    configured = (provider == "gmail" and google.configured()) or erp_target is not None or keyed.enabled(provider)
    if automation_plan_id and session.get(Plan, automation_plan_id) is None and session.get(LaunchPlan, automation_plan_id) is None:
        raise not_found("Automation plan")
    row = ConnectionSession(
        id=new_id("cns"), tenant_id=principal.tenant_id, initiated_by=principal.actor_id,
        initiated_via=principal.via, binding_id=principal.binding_id, provider=provider,
        requested_capabilities=capabilities, requested_scopes=scopes,
        automation_plan_id=automation_plan_id, setup_handle_hash=token_hash(new_secret_token()),
        extra={"site": erp_target[0], "environment": erp_target[1]} if erp_target else {},
        status="requires_external_authorization" if configured else "needs_configuration",
        expires_at=utcnow() + timedelta(seconds=get_settings().connection_session_ttl_seconds),
    )
    session.add(row)
    session.flush()
    audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.session_created",
                 actor=principal, resource_type="connection_session", resource_id=row.id, data={"provider": provider, "scopes": scopes})
    return _session(row)


def session_status(principal: Principal, session_id: str) -> dict:
    principal.require("connections:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ConnectionSession, session_id)
        if row is None or row.initiated_by != principal.actor_id:
            raise not_found("Connection session")
        if row.provider == "erpnext":
            return _erp_setup_status(session, row)
        return _keyed_status(session, row) if keyed.get(row.provider) else _session(row)


def _erp_setup_status(session: Any, row: ConnectionSession) -> dict:
    result = _session(row)
    if row.extra.get("site"):
        result.update(site=row.extra["site"], environment=row.extra["environment"])
    connection = session.get(Connection, row.connection_id) if row.connection_id else None
    if connection:
        result["account"] = {"display": connection.account_display, "confirmed": connection.account_confirmed_at is not None,
                             "status": connection.status}
    return result


def _keyed_status(session: Any, row: ConnectionSession) -> dict:
    result = {**_session(row), **keyed.KEYED[row.provider].view()}
    connection = session.get(Connection, row.connection_id) if row.connection_id else None
    if connection:
        result["account"] = {"display": connection.account_display, "confirmed": connection.account_confirmed_at is not None,
                             "status": connection.status, "environment": connection.environment, "detail": connection.status_detail}
    return result


def _may_replace_key(session: Any, principal: Principal, connection: Connection, credentials: dict[str, Any]) -> bool:
    """A lapsed account always takes a new key. A working one takes a different key, as in a planned rotation."""
    if connection.status != "connected" or not connection.credential_ref:
        return True
    return vault.read(session, principal.tenant_id, connection.credential_ref) != credentials


def _replace_key(session: Any, principal: Principal, row: ConnectionSession, connection: Connection, credentials: dict[str, Any], *,
                 display: str, metadata: dict[str, Any]) -> None:
    """Same account, new key. The connection keeps its id, so automations and signed policies keep working.

    The caller has just proved with the new key that the provider reports the same account. The owner still
    confirms it again before anything runs, and work that waited on the account then continues by itself.
    """
    old = connection.credential_ref
    connection.credential_ref = vault.store(session, principal.tenant_id, connection.provider, credentials)
    if old:
        vault.destroy(session, principal.tenant_id, old)
    now = utcnow()
    connection.status, connection.account_display, connection.last_checked_at = "connected", display, now
    connection.metadata_json = metadata
    connection.status_detail = "New key checked. Confirm this account to continue the work that waited on it."
    connection.account_confirmed_at = connection.account_confirmed_by = None
    connection.version += 1
    row.consumed_at, row.connection_id, row.status = now, connection.id, "authorized"
    session.flush()
    audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.key_replaced",
                 actor=principal, resource_type="connection", resource_id=connection.id, data={"provider": connection.provider})


def authorize_keyed(principal: Principal, session_id: str, fields: dict[str, str], *, transport: Any = None) -> dict:
    """The owner pastes a provider key in Gluons Web. One read-only identity request checks it before it is stored."""
    _owner_browser(principal)
    if principal.role != Role.OWNER:
        raise forbidden("The business owner must connect this account.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ConnectionSession, session_id, with_for_update=True)
        provider = keyed.get(row.provider) if row is not None else None
        if row is None or row.initiated_by != principal.actor_id or provider is None:
            raise not_found("Connection session")
        if row.expires_at <= utcnow() or row.consumed_at is not None or row.status != "requires_external_authorization":
            raise GluonsError("CONNECTION_SESSION_INVALID", f"Start a new {provider.title} connection.", status=409)
        if not keyed.enabled(row.provider):
            raise GluonsError("CONFIGURATION_REQUIRED", _next_step(row.provider) or "", status=409)
        values = keyed.clean(provider, fields)
        if provider.oauth:
            return _start_owner_oauth(session, principal, row, values)
        found = keyed.identify(provider, values, tenant_id=principal.tenant_id, transport=transport)
        if row.expires_at <= utcnow():
            raise GluonsError("CONNECTION_SESSION_INVALID", f"Start a new {provider.title} connection.", status=409)
        session.get(Organization, principal.tenant_id, with_for_update=True)
        existing = session.scalar(select(Connection).where(
            Connection.provider == row.provider, Connection.external_account_id == found.account_id,
            Connection.disconnected_at.is_(None)).with_for_update())
        if existing is not None and not _may_replace_key(session, principal, existing, found.credentials):
            raise GluonsError("CONNECTION_ALREADY_EXISTS", f"This {provider.title} account is already connected with this key.", status=409)
        scopes = found.scopes if found.scopes is not None else accounts.simulator_scopes(row.provider)
        now = utcnow()
        if existing is not None:
            existing.granted_scopes = scopes
            _replace_key(session, principal, row, existing, found.credentials, display=found.display,
                         metadata={**found.metadata, "connected_with": "owner_key",
                                   "scopes_source": "provider" if found.scopes is not None else "declared"})
            return _keyed_status(session, row)
        connection = Connection(
            id=new_id("con"), tenant_id=principal.tenant_id, provider=row.provider, environment=found.environment,
            external_account_id=found.account_id, account_display=found.display, created_by=principal.actor_id,
            credential_ref=vault.store(session, principal.tenant_id, row.provider, found.credentials),
            granted_scopes=scopes, last_checked_at=now, status="connected",
            metadata_json={**found.metadata, "connected_with": "owner_key",
                           "scopes_source": "provider" if found.scopes is not None else "declared"},
            status_detail=f"{found.detail} Confirm this account before using it.",
        )
        session.add(connection)
        row.consumed_at = now
        row.connection_id = connection.id
        row.status = "authorized"
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorized",
                     actor=principal, resource_type="connection", resource_id=connection.id,
                     data={"provider": row.provider, "environment": found.environment, "method": "owner_key"})
        return _keyed_status(session, row)


def _start_owner_oauth(session: Any, principal: Principal, row: ConnectionSession, app: dict[str, str]) -> dict:
    """Keep the owner's app key with the PKCE verifier until Etsy sends the owner back, then send them to consent."""
    # An abandoned consent leaves the app key in the vault; forget this business's expired ones first.
    for stale in session.scalars(select(ConnectionSession).where(
            ConnectionSession.provider == row.provider, ConnectionSession.status == "pending",
            ConnectionSession.expires_at <= utcnow(), ConnectionSession.pkce_verifier_ref.is_not(None)).with_for_update()):
        vault.destroy(session, principal.tenant_id, stale.pkce_verifier_ref)
        stale.pkce_verifier_ref = None
        stale.status = "expired"
    verifier = new_secret_token(nbytes=48)
    state = new_secret_token()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    row.state_hash = token_hash(state)
    row.pkce_verifier_ref = vault.store(session, principal.tenant_id, f"{row.provider}_oauth_pkce", {**app, "verifier": verifier})
    row.extra = {"browser_session_id": principal.session_id}
    row.status = "pending"
    audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorization_started",
                 actor=principal, resource_type="connection_session", resource_id=row.id, data={"provider": row.provider})
    return {**_keyed_status(session, row), "authorization_url": etsy_oauth.authorization_url(app["keystring"], state, challenge)}


def oauth_callback(principal: Principal, provider_name: str, *, state: str, code: str | None, error: str | None = None,
                   transport: Any = None) -> dict:
    """The provider sent the owner back. The state must belong to this owner's browser and this provider."""
    _owner_browser(principal)
    provider = keyed.get(provider_name)
    if provider is None or not provider.oauth:
        raise not_found("OAuth provider")
    failure: GluonsError | None = None
    result: dict = {}
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.execute(select(ConnectionSession).where(ConnectionSession.state_hash == token_hash(state)).with_for_update()).scalar_one_or_none()
        if (row is None or row.provider != provider_name or row.initiated_by != principal.actor_id
                or row.extra.get("browser_session_id") != principal.session_id
                or row.expires_at <= utcnow() or row.consumed_at is not None or row.status != "pending"):
            raise GluonsError("OAUTH_STATE_INVALID", "This authorization is expired, already used, or belongs to another session.", status=400)
        row.consumed_at = utcnow()
        try:
            if error or not code:
                raise GluonsError("OAUTH_DECLINED", f"{provider.title} authorization was declined. Start again when ready.", status=400)
            if not keyed.enabled(provider_name):
                raise GluonsError("CONFIGURATION_REQUIRED", _next_step(provider_name) or "", status=409)
            pending = vault.read(session, principal.tenant_id, row.pkce_verifier_ref)
            app = {"keystring": pending["keystring"], "shared_secret": pending["shared_secret"]}
            try:
                credential = etsy_oauth.exchange(principal.tenant_id, app, code, pending["verifier"], transport=transport)
                missing = set(etsy_oauth.SCOPES) - set(etsy_oauth.granted(credential))
                if missing:
                    raise GluonsError("SCOPE_INSUFFICIENT", f"{provider.title} did not grant {', '.join(sorted(missing))}. Start again "
                                      "and approve every permission Gluons asks for.", status=409)
                found = keyed.checked(provider, etsy_oauth.identify(principal.tenant_id, credential, transport=transport))
            except ProviderError as exc:
                raise keyed.failure(provider.title, exc) from exc
            session.get(Organization, principal.tenant_id, with_for_update=True)
            existing = session.scalar(select(Connection).where(
                Connection.provider == provider_name, Connection.external_account_id == found.account_id,
                Connection.disconnected_at.is_(None)).with_for_update())
            if existing is not None and existing.status == "connected":
                raise GluonsError("CONNECTION_ALREADY_EXISTS", f"This {provider.title} shop is already connected. Disconnect it "
                                  "before connecting it again.", status=409)
            now = utcnow()
            stored = {name: credential[name] for name in ("keystring", "shared_secret", "access_token", "refresh_token", "scope")}
            connection = existing
            if connection is not None:
                connection.granted_scopes = found.scopes or []
                connection.token_expires_at = now + timedelta(seconds=int(credential["expires_in"]))
                _replace_key(session, principal, row, connection, stored, display=found.display,
                             metadata={**found.metadata, "connected_with": "owner_app_oauth", "scopes_source": "provider"})
            connection = connection or Connection(
                id=new_id("con"), tenant_id=principal.tenant_id, provider=provider_name, environment=found.environment,
                external_account_id=found.account_id, account_display=found.display, created_by=principal.actor_id,
                credential_ref=vault.store(session, principal.tenant_id, provider_name, stored),
                granted_scopes=found.scopes or [], last_checked_at=now, status="connected",
                token_expires_at=now + timedelta(seconds=int(credential["expires_in"])),
                metadata_json={**found.metadata, "connected_with": "owner_app_oauth", "scopes_source": "provider"},
                status_detail=f"{found.detail} Confirm this shop before using it.",
            )
            session.add(connection)
            session.flush()
            row.connection_id = connection.id
            row.status = "authorized"
            audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorized",
                         actor=principal, resource_type="connection", resource_id=connection.id,
                         data={"provider": provider_name, "environment": found.environment, "method": "owner_app_oauth",
                               "scopes": found.scopes or []})
            result = _keyed_status(session, row)
        except GluonsError as exc:
            failure = exc
            row.status = "failed"
            row.failure_reason = exc.message
            audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorization_failed",
                         actor=principal, resource_type="connection_session", resource_id=row.id, data={"reason": exc.code})
        finally:
            if row.pkce_verifier_ref:
                vault.destroy(session, principal.tenant_id, row.pkce_verifier_ref)
                row.pkce_verifier_ref = None
    if failure:
        failure.details = {**(failure.details or {}), "session_id": row.id}
        raise failure
    return result


def reidentify(session: Any, tenant_id: str, row: Connection, *, transport: Any = None) -> None:
    """Re-read a key connection's identity with its stored key. A changed account is a mismatch."""
    provider = keyed.KEYED[row.provider]
    credential = get_credential(session, tenant_id, row)
    if provider.oauth:
        try:
            found = keyed.checked(provider, etsy_oauth.identify(tenant_id, credential, transport=transport))
        except ProviderError as exc:
            raise keyed.failure(provider.title, exc) from exc
    else:
        values = {f.name: str(credential.get(f.name) or row.metadata_json.get(f.name) or "") for f in provider.fields}
        values = {name: value for name, value in values.items() if value}
        found = keyed.identify(provider, values, tenant_id=tenant_id, transport=transport)
    if found.account_id != row.external_account_id or found.environment != row.environment:
        raise GluonsError("PROVIDER_IDENTITY_MISMATCH", f"The {provider.title} account behind this key changed. Reconnect.", status=409)


def authorize_erpnext(principal: Principal, session_id: str, *, api_key: str, api_secret: str) -> dict:
    _owner_browser(principal)
    if principal.role != Role.OWNER:
        raise forbidden("The business owner must connect the ERPNext account.")
    target = erpnext.target()
    if target is None:
        raise GluonsError("CONFIGURATION_REQUIRED", "Configure a pilot ERPNext HTTPS site and environment.", status=409)
    origin, environment = target
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ConnectionSession, session_id, with_for_update=True)
        if row is None or row.initiated_by != principal.actor_id or row.provider != "erpnext":
            raise not_found("Connection session")
        if row.expires_at <= utcnow() or row.consumed_at is not None or row.status != "requires_external_authorization":
            raise GluonsError("CONNECTION_SESSION_INVALID", "Start a new ERPNext connection session.", status=409)
        if (row.extra.get("site"), row.extra.get("environment")) != target:
            raise GluonsError("CONNECTION_SESSION_INVALID", "The configured ERPNext site changed. Start a new setup.", status=409)
        credentials = {"api_key": api_key, "api_secret": api_secret}
        account = erpnext.identity(origin, credentials)
        if row.expires_at <= utcnow():
            raise GluonsError("CONNECTION_SESSION_INVALID", "Start a new ERPNext connection session.", status=409)
        account_id = fingerprint({"site": origin, "user": account, "environment": environment})
        # Serialize competing setup sessions for the same business before inserting an active account.
        session.get(Organization, principal.tenant_id, with_for_update=True)
        connection = session.scalar(select(Connection).where(
            Connection.provider == "erpnext", Connection.external_account_id == account_id, Connection.disconnected_at.is_(None),
        ).with_for_update())
        if connection is not None:
            if not _may_replace_key(session, principal, connection, credentials):
                raise GluonsError("CONNECTION_ALREADY_EXISTS", "This ERPNext account is already connected with this key.", status=409)
            _replace_key(session, principal, row, connection, credentials, display=account, metadata={"base_url": origin})
            return _erp_setup_status(session, row)
        now = utcnow()
        connection = Connection(
            id=new_id("con"), tenant_id=principal.tenant_id, provider="erpnext", environment=environment,
            external_account_id=account_id, account_display=account, created_by=principal.actor_id,
            credential_ref=vault.store(session, principal.tenant_id, "erpnext", credentials),
            metadata_json={"base_url": origin}, last_checked_at=now, status="connected",
            status_detail="ERPNext identity and Sales Order read access checked. Confirm this account before using it.",
        )
        session.add(connection)
        row.consumed_at = now
        row.connection_id = connection.id
        row.status = "authorized"
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorized",
                     actor=principal, resource_type="connection", resource_id=connection.id, data={"provider": "erpnext"})
        return _erp_setup_status(session, row)


def authorize(principal: Principal, session_id: str) -> dict:
    _owner_browser(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ConnectionSession, session_id, with_for_update=True)
        if row is None or row.initiated_by != principal.actor_id:
            raise not_found("Connection session")
        if row.expires_at <= utcnow() or row.consumed_at is not None or row.status == "pending":
            raise GluonsError("CONNECTION_SESSION_INVALID", "Start a new connection session.", status=409)
        if row.provider != "gmail" or not google.configured():
            raise GluonsError("CONFIGURATION_REQUIRED", PROVIDER_REQUIREMENTS[row.provider], status=409)
        verifier = new_secret_token(nbytes=48)
        state = new_secret_token()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        row.state_hash = token_hash(state)
        row.pkce_verifier_ref = vault.store(session, principal.tenant_id, "google_oauth_pkce", {"verifier": verifier})
        row.extra = {"browser_session_id": principal.session_id}
        row.status = "pending"
        return {"authorization_url": google.authorization_url(row.requested_scopes, state, challenge), **_session(row)}


def cancel_session(principal: Principal, session_id: str) -> dict:
    _owner_browser(principal)
    connection_id = None
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(ConnectionSession, session_id, with_for_update=True)
        if row is None or row.initiated_by != principal.actor_id:
            raise not_found("Connection session")
        row.consumed_at = row.consumed_at or utcnow()
        row.status = "cancelled"
        if row.pkce_verifier_ref:
            vault.destroy(session, principal.tenant_id, row.pkce_verifier_ref)
        connection_id = row.connection_id
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.session_cancelled", actor=principal, resource_type="connection_session", resource_id=row.id)
        result = _session(row)
    if connection_id:
        result["disconnect"] = disconnect(principal, connection_id)
    return result


def callback(principal: Principal, *, state: str, code: str | None, error: str | None = None) -> dict:
    _owner_browser(principal)
    failure: GluonsError | None = None
    result: dict = {}
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.execute(select(ConnectionSession).where(ConnectionSession.state_hash == token_hash(state)).with_for_update()).scalar_one_or_none()
        if (row is None or row.provider != "gmail" or row.initiated_by != principal.actor_id
                or row.extra.get("browser_session_id") != principal.session_id
                or row.expires_at <= utcnow() or row.consumed_at is not None or row.status != "pending"):
            raise GluonsError("OAUTH_STATE_INVALID", "This authorization is expired, already used, or belongs to another session.", status=400)
        row.consumed_at = utcnow()
        try:
            if error or not code:
                raise GluonsError("OAUTH_DECLINED", "Google authorization was declined. Start again when ready.", status=400)
            verifier = vault.read(session, principal.tenant_id, row.pkce_verifier_ref)["verifier"]
            credential = google.exchange(code, verifier)
            granted = set(credential.get("scope", "").split())
            required = {s for s in row.requested_scopes if s.startswith("https://www.googleapis.com/auth/gmail.")}
            if not required <= granted:
                raise GluonsError("SCOPE_INSUFFICIENT", "Google did not grant the requested Gmail permissions. Reconnect with the required scopes.", status=409)
            account = google.identity(credential["access_token"])
            connection = session.execute(select(Connection).where(Connection.provider == "gmail", Connection.external_account_id == account["sub"], Connection.disconnected_at.is_(None)).with_for_update()).scalar_one_or_none()
            if connection is None:
                connection = Connection(id=new_id("con"), tenant_id=principal.tenant_id, provider="gmail", external_account_id=account["sub"], account_display=account["email"], created_by=principal.actor_id)
                session.add(connection)
            elif connection.credential_ref:
                old_credential = vault.read(session, principal.tenant_id, connection.credential_ref)
                if not credential.get("refresh_token") and old_credential.get("refresh_token"):
                    credential["refresh_token"] = old_credential["refresh_token"]
                vault.destroy(session, principal.tenant_id, connection.credential_ref)
            connection.credential_ref = vault.store(session, principal.tenant_id, "gmail", credential)
            connection.granted_scopes = sorted(granted)
            connection.status = "connected"
            connection.status_detail = "Confirm the displayed account before activation. Gmail public launch requires provider verification."
            connection.account_display = account["email"]
            connection.metadata_json = {"account_email": account["email"]}
            connection.account_confirmed_at = None
            connection.account_confirmed_by = None
            connection.token_expires_at = utcnow() + timedelta(seconds=int(credential.get("expires_in", 3600)))
            connection.last_checked_at = utcnow()
            session.flush()
            row.connection_id = connection.id
            row.status = "authorized"
            audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorized",
                         actor=principal, resource_type="connection", resource_id=connection.id, data={"provider": "gmail", "scopes": sorted(granted)})
            result = _session(row)
        except (GluonsError, httpx.HTTPError) as exc:
            failure = exc if isinstance(exc, GluonsError) else GluonsError("EXTERNAL_UNAVAILABLE", "Google is unavailable. Start a new connection session.", status=502)
            row.status = "failed"
            row.failure_reason = failure.message
            audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.authorization_failed",
                         actor=principal, resource_type="connection_session", resource_id=row.id, data={"reason": failure.code})
        finally:
            if row.pkce_verifier_ref:
                vault.destroy(session, principal.tenant_id, row.pkce_verifier_ref)
    if failure:
        raise failure
    return result


def list_connections(principal: Principal) -> list[dict]:
    principal.require("connections:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return [_connection(c) for c in session.execute(select(Connection).order_by(Connection.created_at.desc())).scalars()]


def get_credential(session: Any, tenant_id: str, connection: Connection) -> dict:
    if connection.status != "connected" or connection.disconnected_at or not connection.credential_ref:
        raise GluonsError("CONNECTION_REQUIRED", "Reconnect this account in Gluons.", status=409)
    margin = etsy_oauth.REFRESH_MARGIN if connection.provider == "etsy" else timedelta(seconds=30)
    refreshes = connection.provider == "gmail" or (connection.provider == "etsy" and connection.environment != "simulator")
    if not refreshes or not (connection.token_expires_at and connection.token_expires_at <= utcnow() + margin):
        return vault.read(session, tenant_id, connection.credential_ref)
    locked = session.scalar(
        select(Connection)
        .where(Connection.id == connection.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None or locked.status != "connected" or locked.disconnected_at or not locked.credential_ref:
        raise GluonsError("CONNECTION_REQUIRED", "Reconnect this account in Gluons.", status=409)
    credential = vault.read(session, tenant_id, locked.credential_ref)
    if locked.token_expires_at and locked.token_expires_at <= utcnow() + margin:
        if locked.provider == "etsy":
            credential = _refresh_etsy(tenant_id, credential)
        else:
            credential = google.refresh(credential)
        vault.replace(session, tenant_id, locked.credential_ref, credential)
        locked.token_expires_at = utcnow() + timedelta(seconds=int(credential.get("expires_in", 3600)))
    return credential


def _refresh_etsy(tenant_id: str, credential: dict) -> dict:
    """A refused refresh token means the owner must approve Gluons on Etsy again; anything else may be retried."""
    try:
        fresh = etsy_oauth.refresh(tenant_id, credential)
    except ProviderError as exc:
        if exc.kind in ("auth", "permanent"):
            raise GluonsError("CONNECTION_REAUTH_REQUIRED", "Etsy no longer accepts this connection. Reconnect the shop.", status=409) from exc
        raise GluonsError("EXTERNAL_UNAVAILABLE", "Etsy could not be reached. Try again shortly.", status=502) from exc
    return {name: fresh[name] for name in ("keystring", "shared_secret", "access_token", "refresh_token", "scope", "expires_in")}


def verify_connection(principal: Principal, connection_id: str) -> dict:
    principal.require("connections:manage")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        provider_row = session.get(Connection, connection_id)
        provider_name = provider_row.provider if provider_row else None
    if provider_name == "whatsapp_business":
        from gluons.whatsapp.service import verify_connection as verify_whatsapp
        return verify_whatsapp(principal, connection_id)
    if provider_name == "shopify":
        from gluons.commerce.service import verify_connection as verify_shopify
        return verify_shopify(principal, connection_id)
    failure = None
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(Connection, connection_id, with_for_update=True)
        if row is None:
            raise not_found("Connection")
        if row.provider not in {"gmail", "erpnext"} and not (keyed.get(row.provider) and row.environment != "simulator"):
            raise GluonsError("VERIFICATION_UNAVAILABLE", "This provider requires a real provider-specific verification test.", status=409)
        try:
            if keyed.get(row.provider):
                reidentify(session, principal.tenant_id, row)
                row.last_checked_at = utcnow()
                return _connection(row)
            credential = get_credential(session, principal.tenant_id, row)
            if row.provider == "erpnext":
                expected_site = (row.metadata_json.get("base_url"), row.environment)
                if erpnext.target() != expected_site or erpnext.identity(expected_site[0], credential) != row.account_display:
                    raise GluonsError("PROVIDER_IDENTITY_MISMATCH", "The authorized ERPNext site or account changed. Reconnect.", status=409)
            elif google.identity(credential["access_token"])["sub"] != row.external_account_id:
                raise GluonsError("PROVIDER_IDENTITY_MISMATCH", "The authorized account changed. Reconnect.", status=409)
            row.last_checked_at = utcnow()
        except (GluonsError, httpx.HTTPError) as exc:
            failure = exc if isinstance(exc, GluonsError) else GluonsError("EXTERNAL_UNAVAILABLE", "Google is unavailable.", status=502)
            if failure.code in ("CONNECTION_REAUTH_REQUIRED", "PROVIDER_IDENTITY_MISMATCH", "PROVIDER_IDENTITY_UNVERIFIED",
                                "PROVIDER_CREDENTIALS_INVALID"):
                row.status = "needs_reauth"
            row.status_detail = failure.message
        result = _connection(row)
    if failure:
        raise failure
    return result


def confirm_account(principal: Principal, connection_id: str) -> dict:
    _owner_browser(principal)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(Connection, connection_id, with_for_update=True)
        if row is None:
            raise not_found("Connection")
        if (row.provider == "erpnext" or (keyed.get(row.provider) and row.environment != "simulator")) and principal.role != Role.OWNER:
            raise forbidden("The business owner must confirm this account.")
        if row.status != "connected":
            raise GluonsError("CONNECTION_REQUIRED", "Verify the provider connection first.", status=409)
        row.account_confirmed_at = utcnow()
        row.account_confirmed_by = principal.actor_id
        row.version += 1
        resumed = recovery.wake_waiting(session, principal.tenant_id, reason="account_reconnected", connection_id=row.id)
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.account_confirmed", actor=principal, resource_type="connection", resource_id=row.id,
                     data={"resumed_tasks": resumed})
        return {**_connection(row), "resumed_tasks": resumed}


def disconnect(principal: Principal, connection_id: str) -> dict:
    principal.require("connections:manage")
    credential = None
    provider = None
    affected = []
    # The local fence commits before any potentially failing provider revocation.
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = session.get(Connection, connection_id, with_for_update=True)
        if row is None:
            raise not_found("Connection")
        if row.disconnected_at:
            return {"status": "disconnected", "affected_automations": []}
        provider = row.provider
        if row.credential_ref:
            credential = vault.read(session, principal.tenant_id, row.credential_ref)
            vault.destroy(session, principal.tenant_id, row.credential_ref)
            row.credential_ref = None
        row.status = "disconnected"
        row.disconnected_at = utcnow()
        row.disconnected_by = principal.actor_id
        row.version += 1
        for automation in session.execute(select(Automation).with_for_update()).scalars():
            bound = set((automation.config.get("connections") or {}).values()) | set(automation.source_connections or [])
            if connection_id in bound and automation.status not in ("cancelled", "cancel_requested", "completed", "failed_terminal"):
                automation.status = "waiting_external"
                automation.version += 1
                affected.append(automation.id)
        for subscription in session.execute(select(ProviderEventSubscription).where(ProviderEventSubscription.connection_id == connection_id)).scalars():
            subscription.status = "disabled"
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.disconnected", actor=principal, resource_type="connection", resource_id=row.id, data={"affected_automations": affected})
    revocation = "not_supported"
    if provider and keyed.get(provider) and credential and not credential.get("simulator"):
        # Gluons has forgotten the key; only the owner can revoke it at the provider.
        revocation = f"revoke_the_key_in: {keyed.KEYED[provider].revoke_where}"
    if provider == "gmail" and credential:
        try:
            google.revoke(credential)
            revocation = "revoked"
        except (GluonsError, httpx.HTTPError):
            revocation = "manual_provider_revocation_required"
    return {"status": "disconnected", "provider_revocation": revocation, "affected_automations": affected,
            "disclosure": "New provider actions are blocked. Actions already in progress may finish; sent messages cannot be recalled."}
