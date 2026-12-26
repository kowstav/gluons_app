"""Follows one order through the running containers: read, asked, approved, written to the SIMULATED ERP and read back.

    docker compose up --build --detach --wait
    docker compose exec -T worker python - < scripts/compose_smoke.py

It uses the same database and settings as the containers. The running worker does all the work, so a worker that never
starts, a missing file in an image or a wrong address between containers fails here. Local simulator data only.
"""
from __future__ import annotations

import time
import urllib.request

from gluons import approvals, identity, policy, vault
from gluons.config import get_settings
from gluons.core import new_id, utcnow
from gluons.db.models import (
    ActionReceipt,
    Approval,
    CatalogItem,
    Connection,
    Customer,
    Run,
    User,
)
from gluons.db.session import public_tx, tenant_tx
from gluons.runtime import lifecycle
from sqlalchemy import select, update

LIMIT = 90


def wait(what: str, read):
    end = time.monotonic() + LIMIT
    while time.monotonic() < end:
        found = read()
        if found:
            return found
        time.sleep(0.5)
    raise SystemExit(f"FAILED: {what} did not happen within {LIMIT} seconds")


def main() -> None:
    settings = get_settings()
    if settings.env != "local":
        raise SystemExit("Refused: this check writes test records and runs only with GLUONS_ENV=local.")
    erp = settings.sandbox_erp_url.rstrip("/")
    email = f"compose-{new_id('t')}@example.com"
    identity.register(email, f"compose-{new_id('p')}", "Compose check")
    with public_tx() as session:
        session.execute(update(User).where(User.email == email).values(email_verified_at=utcnow()))
        user = session.execute(select(User.id).where(User.email == email)).scalar_one()
    tenant = identity.create_organization(user, "Compose check")
    owner = identity.principal_for_user(user, tenant)
    with tenant_tx(tenant, user) as session:
        connection = Connection(
            id=new_id("con"), tenant_id=tenant, provider="erpnext", environment="simulator", external_account_id=f"{erp}#{tenant}",
            account_display="Sandbox ERP (simulator)", account_confirmed_at=utcnow(), granted_scopes=[], metadata_json={"base_url": erp},
            created_by=user, credential_ref=vault.store(session, tenant, "erpnext", {"api_key": "sandbox-key", "api_secret": "sandbox-secret"}))
        session.add_all([connection, Customer(id=new_id("cus"), tenant_id=tenant, name="Harbor Bistro", emails=["orders@harbor-bistro.example"]),
                         CatalogItem(id=new_id("cat"), tenant_id=tenant, sku="FISH-1", name="Atlantic Salmon Fillet", unit="case", aliases=["salmon"],
                                     unit_price_minor=8900, in_stock=40)])
    automation = lifecycle.create(owner, skill_id="multichannel_order_entry", name="Order desk", config={"connections": {"erp": connection.id}, "currency": "USD"})
    with tenant_tx(tenant, user) as session:
        proposed = policy.propose(session, owner, automation["id"], {"mode": "supervised", "allowed_actions": ["erp.order.create"]})
        policy.sign(session, owner, proposed.id)
    lifecycle.activate(owner, automation["id"], "supervised", lifecycle.get(owner, automation["id"])["version"])
    run = lifecycle.submit_event(tenant, automation["id"], source="email", source_event_id="compose-1", payload={
        "text": "2 cases FISH-1", "sender": "orders@harbor-bistro.example", "channel": "email"})["run_id"]

    def read(statement):
        with tenant_tx(tenant, user) as session:
            return session.execute(statement).scalar()

    waiting = wait("the question", lambda: read(select(Approval.id).where(Approval.run_id == run, Approval.status == "pending")))
    with tenant_tx(tenant, user) as session:
        approvals.decide(session, owner, waiting, "approve")
    wait("the end of the task", lambda: read(select(Run.id).where(Run.id == run, Run.status == "completed")))
    record = read(select(ActionReceipt.provider_object_id).where(ActionReceipt.run_id == run, ActionReceipt.verified.is_(True)))
    with urllib.request.urlopen(f"{erp}/__sim/orders", timeout=10) as answer:
        orders = answer.read().decode()
    if not record or record not in orders:
        raise SystemExit("FAILED: no confirmed order in the simulated ERP")
    print(f"PASSED (simulator): {record} was approved, written by the worker container and read back.")


if __name__ == "__main__":
    main()
