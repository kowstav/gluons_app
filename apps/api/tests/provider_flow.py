"""Shared steps for connector tests that run through the real gateway against offline simulators.

Simulator evidence only: these helpers connect a `simulator` account, sign an owner policy and
approve as the owner. They prove connector, gateway and readback behaviour, never that a provider
accepted anything.
"""
from __future__ import annotations

from gluons import approvals, gateway, policy
from gluons.core import utcnow
from gluons.db.models import Automation, Connection
from gluons.db.session import tenant_tx
from gluons.providers import accounts, simulator


def connect(world, provider: str) -> str:
    connection = accounts.connect_simulator(world.owner, provider)
    # The owner confirms the account in Gluons Web; that browser step is covered elsewhere.
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.get(Connection, connection["id"]).account_confirmed_at = utcnow()
    return connection["id"]


def automation(world, actions: list[str], connection_ids: list[str], *, currency: str = "USD",
               limit_minor: int = 20_000) -> str:
    created = world.order_automation()
    with tenant_tx(world.tenant_id, world.user_id) as db:
        row = db.get(Automation, created["id"])
        row.mode, row.status = "supervised", "active"
        proposed = policy.propose(db, world.owner, row.id, {
            "mode": "supervised", "allowed_actions": actions, "connection_ids": connection_ids, "currency": currency,
            "per_action_limit_minor": limit_minor, "spend_limit_minor_per_month": limit_minor * 3})
        policy.sign(db, world.owner, proposed.id)
    return created["id"]


def request(world, automation_id: str, connection_id: str, action: str, data: dict, key: str) -> gateway.ActionRequest:
    return gateway.ActionRequest(tenant_id=world.tenant_id, automation_id=automation_id, connection_id=connection_id,
                                 mode="supervised", action=action, skill_actions=(action,), idempotency_key=key, input=data)


def approve_and_run(world, action_request: gateway.ActionRequest) -> gateway.ActionResult:
    pending = gateway.execute(action_request)
    assert pending.status == "waiting_approval", pending.reasons
    with tenant_tx(world.tenant_id, world.user_id) as db:
        approvals.decide(db, world.owner, pending.approval_id, "approve")
    return gateway.execute(action_request)


def receipt_environment(world, receipt_id: str) -> str:
    with tenant_tx(world.tenant_id) as db:
        return db.get(gateway.ActionReceipt, receipt_id).environment


def objects(provider: str, tenant_id: str, kind: str) -> list[dict]:
    return [row for key, row in simulator.state(provider, tenant_id).objects.items() if key.startswith(f"{kind}:")]


def posted(provider: str, tenant_id: str, path_prefix: str) -> list[str]:
    return [path for method, path in simulator.state(provider, tenant_id).requests
            if method == "POST" and path.startswith(path_prefix)]
