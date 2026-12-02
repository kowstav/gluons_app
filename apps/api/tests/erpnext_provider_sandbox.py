"""Opt-in acceptance against the disposable upstream ERPNext HTTP service on CI."""
from __future__ import annotations

import os

import httpx

from gluons import vault
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle
from helpers import drain
from test_order_vertical import approve, pending_approval, receipts, run_row

ORIGIN = "http://127.0.0.1:18086"


def test_one_approved_draft_is_read_back_from_real_erpnext(world):
    key = os.environ["GLUONS_ERP_PROOF_KEY"]
    secret = os.environ["GLUONS_ERP_PROOF_SECRET"]
    with httpx.Client(base_url=ORIGIN, headers={"Authorization": f"token {key}:{secret}"}, timeout=20) as erp:
        identity = erp.get("/api/method/frappe.auth.get_logged_user").raise_for_status().json()
        assert identity == {"message": "gluons-pilot@example.invalid"}
        orders_path = "/api/resource/Sales%20Order"
        assert erp.get(orders_path).raise_for_status().json()["data"] == []

        connection_id = new_id("con")
        with tenant_tx(world.tenant_id, world.user_id) as db:
            db.add(Connection(
                id=connection_id, tenant_id=world.tenant_id, provider="erpnext", environment="sandbox",
                external_account_id="github-disposable-erpnext", account_display="Fictional ERP proof",
                account_confirmed_at=utcnow(), created_by=world.user_id, metadata_json={"base_url": ORIGIN},
                credential_ref=vault.store(db, world.tenant_id, "erpnext", {"api_key": key, "api_secret": secret}),
            ))
        world.connections["erp"] = connection_id
        task = world.supervised_automation(connection_ids=[connection_id])
        event = {
            "source": "manual", "source_event_id": "disposable-erp-order",
            "payload": {"text": "2 cases FISH-1\n1 bag RICE-2", "sender": "orders@harbor-bistro.com", "channel": "upload"},
        }
        run = lifecycle.submit_event(world.tenant_id, task["id"], actor=world.owner, **event)
        repeated = lifecycle.submit_event(world.tenant_id, task["id"], actor=world.owner, **event)
        assert repeated == {"run_id": run["run_id"], "duplicate": True}
        drain()
        assert run_row(world, run["run_id"]).status == "waiting_approval"
        assert erp.get(orders_path).raise_for_status().json()["data"] == []
        approval = pending_approval(world, run["run_id"])
        assert approval.action == "erp.order.create"
        approve(world, approval.id)
        drain()

        finished = run_row(world, run["run_id"])
        receipt = next(row for row in receipts(world) if row.action == "erp.order.create")
        assert finished.status == "completed", (finished.error, receipt.warnings)
        assert receipt.environment == "sandbox" and receipt.verified
        rows = erp.get(orders_path).raise_for_status().json()["data"]
        assert rows == [{"name": receipt.provider_object_id}]
        doc = erp.get(f"{orders_path}/{rows[0]['name']}").raise_for_status().json()["data"]
        assert doc["docstatus"] == 0 and doc["currency"] == "USD" and doc["customer"] == "Harbor Bistro"
        assert {(line["item_code"], line["qty"], line["rate"]) for line in doc["items"]} == {
            ("FISH-1", 2, 89), ("RICE-2", 1, 31),
        }
