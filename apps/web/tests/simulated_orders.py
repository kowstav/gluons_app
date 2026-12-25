"""One extra route on the browser-test server: gives the signed-in business a simulated accounting system.

The web app cannot make this connection, because a simulator is refused as a real ERPNext site. Everything after it
(permission, order, approval, receipt) goes through the real pages, API, worker and policy gateway. `start_api.py` puts
this folder and the API on the import path before it imports this file.
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

import uvicorn
from gluons import vault
from gluons.api.app import app
from gluons.api.deps import PrincipalDep
from gluons.core import new_id, utcnow
from gluons.db.models import CatalogItem, Connection, Customer
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle

_BASE = ""


def _start_sandbox() -> str:
    os.environ["SANDBOX_ERP_DB"] = str(Path(tempfile.mkdtemp(prefix="gluons-web-e2e-erp-")) / "orders.sqlite3")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sandbox_erp"))
    from sandbox_erp import app as sandbox

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(sandbox, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    return f"http://127.0.0.1:{port}"


def prepare(principal: PrincipalDep) -> dict[str, str]:
    tenant_id = principal.tenant_id
    with tenant_tx(tenant_id, principal.user_id) as session:
        connection = Connection(
            id=new_id("con"), tenant_id=tenant_id, provider="erpnext", environment="simulator", external_account_id=f"{_BASE}#{tenant_id}",
            account_display="Sandbox ERP (simulator)", account_confirmed_at=utcnow(), granted_scopes=[], metadata_json={"base_url": _BASE},
            created_by=principal.actor_id,
            credential_ref=vault.store(session, tenant_id, "erpnext", {"api_key": "sandbox-key", "api_secret": "sandbox-secret"}))
        session.add_all([
            connection,
            CatalogItem(id=new_id("cat"), tenant_id=tenant_id, sku="FISH-1", name="Atlantic Salmon Fillet", unit="case", aliases=["salmon"],
                        unit_price_minor=8900, in_stock=40),
            Customer(id=new_id("cus"), tenant_id=tenant_id, name="Harbor Bistro", emails=["orders@harbor-bistro.example"]),
        ])
    # What a chat request prepares: a draft that may do nothing until the owner signs its permission.
    draft = lifecycle.create(principal, skill_id="multichannel_order_entry", name="Order desk",
                             config={"connections": {"erp": connection.id}, "currency": "USD"})
    return {"automation_id": draft["id"]}


def add() -> None:
    global _BASE
    _BASE = _start_sandbox()
    app.add_api_route("/v1/test-only/simulated-orders", prepare, methods=["POST"], include_in_schema=False)
    # Ahead of the chat server, which is mounted at the root and would answer first.
    app.router.routes.insert(0, app.router.routes.pop())
