"""Provider connections that the newer connectors share.

This slice adds simulator connections only. A simulator connection is labelled `simulator`
everywhere, holds a `sim_` credential the offline simulator issued, and can never reach a real
provider (`providers.http` routes it to the simulator whatever the caller passes). Connecting it
grants nothing: actions still need the owner to confirm the account, a signed policy and the
gateway. Real API-key and OAuth connections arrive with each provider's connector.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from gluons import audit, vault
from gluons.actions import all_actions
from gluons.authz import Principal
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Connection, Organization
from gluons.db.session import tenant_tx
from gluons.providers import catalog, simulator

SIMULATOR_DETAIL = "Simulator: no real account. Results are labelled simulator and never count as provider proof."


def _simulated_provider(provider: str) -> catalog.ProviderInfo:
    info = catalog.get(provider)
    # A native provider counts only once it has a simulator of its own, as Shopify does.
    if info is None or info.kind == "recommendation_only" or not simulator.supports(provider):
        raise GluonsError("PROVIDER_UNSUPPORTED", "This provider has no offline simulator connection.", status=422)
    return info


def simulator_scopes(provider: str) -> list[str]:
    """The provider scopes the registered actions declare, so policy checks run as they would live."""
    from gluons.connectors import load_all

    load_all()
    return sorted({scope for spec in all_actions().values() for scope in spec.required_scopes.get(provider, ())})


def _account(provider: str, tenant_id: str) -> dict[str, Any]:
    if provider == "shopify":
        from gluons.commerce import shopify_simulator

        # A store reports its own scopes, so its connection starts with exactly those.
        return {**shopify_simulator.connection_fields(tenant_id), "scopes": sorted(shopify_simulator.store(tenant_id)["scopes"])}
    return {"external_account_id": f"simulator:{provider}", "metadata": {"simulator": True},
            "credential": simulator.credential(provider), "scopes": simulator_scopes(provider)}


def connect_simulator(principal: Principal, provider: str) -> dict[str, Any]:
    principal.require("connections:manage")
    info = _simulated_provider(provider)
    account = _account(provider, principal.tenant_id)
    account_id = account["external_account_id"]
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        session.get(Organization, principal.tenant_id, with_for_update=True)
        existing = session.scalar(select(Connection).where(
            Connection.provider == provider, Connection.external_account_id == account_id, Connection.disconnected_at.is_(None)))
        if existing is not None:
            return view(existing)
        connection = Connection(
            id=new_id("con"), tenant_id=principal.tenant_id, provider=provider, environment="simulator",
            external_account_id=account_id, account_display=f"{info.display_name} simulator", created_by=principal.actor_id,
            credential_ref=vault.store(session, principal.tenant_id, f"{provider}_simulator", account["credential"]),
            granted_scopes=account["scopes"], status="connected", status_detail=SIMULATOR_DETAIL,
            metadata_json=account["metadata"], last_checked_at=utcnow(),
        )
        session.add(connection)
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="permission", event_type="connection.simulator_connected",
                     actor=principal, resource_type="connection", resource_id=connection.id, data={"provider": provider})
        return view(connection)


def view(row: Connection) -> dict[str, Any]:
    return {"id": row.id, "provider": row.provider, "environment": row.environment, "account_display": row.account_display,
            "status": row.status, "status_detail": row.status_detail, "scopes": row.granted_scopes,
            "account_confirmed": row.account_confirmed_at is not None, "version": row.version}
