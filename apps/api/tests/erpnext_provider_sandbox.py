"""Opt-in acceptance against the disposable upstream ERPNext HTTP service on CI."""
from __future__ import annotations

import os
from dataclasses import replace

import httpx

from gluons import vault
from gluons.connections import gmail_sync
from gluons.core import new_id, utcnow
from gluons.db.models import Connection
from gluons.db.session import tenant_tx
from gluons.runtime import engine, lifecycle
from helpers import drain
from test_gmail_sync import GmailDouble, connect_gmail
from test_order_vertical import approve, pending_approval, receipts, run_row

ORIGIN = "http://127.0.0.1:18086"
ORDERS = "/api/resource/Sales%20Order"
IDENTITY = "/api/method/frappe.auth.get_logged_user"


class LostCreateResponse(httpx.HTTPTransport):
    """Send the write to real ERPNext, then discard its first successful response."""

    def __init__(self) -> None:
        super().__init__()
        self.create_requests = 0
        self.dropped_response = False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = super().handle_request(request)
        if request.method == "POST" and request.url.path == "/api/resource/Sales Order":
            self.create_requests += 1
            if response.is_success and not self.dropped_response:
                response.read()
                response.close()
                self.dropped_response = True
                raise httpx.ReadTimeout("Injected loss of the accepted ERPNext response.", request=request)
        return response


def erp_client(key: str, secret: str) -> httpx.Client:
    return httpx.Client(base_url=ORIGIN, headers={"Authorization": f"token {key}:{secret}"}, timeout=20)


def connect_writer(world, key: str, secret: str) -> str:
    connection_id = new_id("con")
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.add(Connection(
            id=connection_id, tenant_id=world.tenant_id, provider="erpnext", environment="sandbox",
            external_account_id="github-disposable-erpnext", account_display="Fictional ERP proof",
            account_confirmed_at=utcnow(), created_by=world.user_id, metadata_json={"base_url": ORIGIN},
            credential_ref=vault.store(db, world.tenant_id, "erpnext", {"api_key": key, "api_secret": secret}),
        ))
    world.connections["erp"] = connection_id
    return connection_id


def test_one_approved_draft_is_read_back_from_real_erpnext(world):
    key = os.environ["GLUONS_ERP_PROOF_KEY"]
    secret = os.environ["GLUONS_ERP_PROOF_SECRET"]
    with (
        erp_client(key, secret) as writer,
        erp_client(os.environ["GLUONS_ERP_PROOF_READ_KEY"], os.environ["GLUONS_ERP_PROOF_READ_SECRET"]) as reader,
    ):
        assert writer.get(IDENTITY).raise_for_status().json() == {"message": "gluons-pilot@example.invalid"}
        assert reader.get(IDENTITY).raise_for_status().json() == {"message": "gluons-readback@example.invalid"}
        assert reader.get(ORDERS).raise_for_status().json()["data"] == []

        connection_id = connect_writer(world, key, secret)
        mailbox_id = connect_gmail(world)
        world.connections["email"] = mailbox_id
        task = world.supervised_automation(connection_ids=[connection_id])
        mailbox = GmailDouble()
        with httpx.MockTransport(mailbox) as transport:
            recipient = (world.tenant_id, mailbox_id)
            assert gmail_sync.ingest_message(*recipient, "message-1", transport=transport) == {
                "status": "no_active_owner_grant",
            }
            assert mailbox.requests == []
            owner = replace(world.owner, session_id="owner-browser-fixture")
            setup = gmail_sync.configure(owner, mailbox_id, task["id"], labels=["Label_Orders"], transport=transport)
            assert setup["mode"] == "read_only_polling"
            assert gmail_sync.ingest_message(*recipient, "message-1", transport=transport) == {
                "status": "outside_owner_label_scope",
            }
            mailbox.document["labelIds"].append("Label_Orders")
            mailbox.document["payload"]["parts"].append({
                "filename": "order.txt", "mimeType": "text/plain", "body": {"attachmentId": "attachment-1", "size": 12},
            })
            received = gmail_sync.ingest_message(*recipient, "message-1", transport=transport)
            assert received["status"] == "ingested"
            run_id = received["runs"][0]["run_id"]
            for _ in range(10):
                repeated = gmail_sync.ingest_message(*recipient, "message-1", transport=transport)
                assert repeated["runs"] == [{"run_id": run_id, "duplicate": True}]
            assert all(request.method == "GET" for request in mailbox.requests)

        engine.advance(world.tenant_id, run_id, "proof-approval-required")
        run = run_row(world, run_id)
        assert run.status == "waiting_approval" and run.input["channel"] == "email"
        assert run.input["thread_id"] == "thread-1"
        assert reader.get(ORDERS).raise_for_status().json()["data"] == []
        approval = pending_approval(world, run_id)
        assert approval.action == "erp.order.create"
        approve(world, approval.id)

        with LostCreateResponse() as transport:
            engine.advance(world.tenant_id, run_id, "proof-before-timeout", transport=transport)
            assert transport.dropped_response
            assert run_row(world, run_id).status == "retrying"
            assert len(reader.get(ORDERS).raise_for_status().json()["data"]) == 1

            engine.advance(world.tenant_id, run_id, "proof-after-timeout", transport=transport)
            assert transport.create_requests == 1

        finished = run_row(world, run_id)
        receipt = next(row for row in receipts(world) if row.action == "erp.order.create")
        assert finished.status == "completed", (finished.error, receipt.warnings)
        assert receipt.environment == "sandbox" and receipt.verified
        assert receipt.attempts == 2
        rows = reader.get(ORDERS).raise_for_status().json()["data"]
        assert rows == [{"name": receipt.provider_object_id}]
        doc = reader.get(f"{ORDERS}/{rows[0]['name']}").raise_for_status().json()["data"]
        assert doc["docstatus"] == 0 and doc["currency"] == "USD" and doc["customer"] == "Harbor Bistro"
        assert {(line["item_code"], line["qty"], line["rate"]) for line in doc["items"]} == {
            ("FISH-1", 2, 89), ("RICE-2", 1, 31),
        }


def test_revoked_credential_leaves_approved_order_waiting(world):
    key = os.environ["GLUONS_ERP_PROOF_KEY"]
    secret = os.environ["GLUONS_ERP_PROOF_SECRET"]
    with erp_client(key, secret) as writer:
        assert writer.get(IDENTITY).status_code in (401, 403)

    with erp_client(os.environ["GLUONS_ERP_PROOF_READ_KEY"], os.environ["GLUONS_ERP_PROOF_READ_SECRET"]) as reader:
        assert reader.get(IDENTITY).raise_for_status().json() == {"message": "gluons-readback@example.invalid"}
        before = reader.get(ORDERS).raise_for_status().json()["data"]
        assert len(before) == 1

        connection_id = connect_writer(world, key, secret)
        task = world.supervised_automation(connection_ids=[connection_id])
        run = lifecycle.submit_event(
            world.tenant_id, task["id"], source="manual", source_event_id="disposable-erp-revoked",
            payload={"text": "1 bag RICE-2", "sender": "orders@harbor-bistro.com", "channel": "upload"},
            actor=world.owner,
        )
        drain()
        assert run_row(world, run["run_id"]).status == "waiting_approval"
        approval = pending_approval(world, run["run_id"])
        assert approval.action == "erp.order.create"
        approve(world, approval.id)
        drain()

        assert run_row(world, run["run_id"]).status == "waiting_external"
        with tenant_tx(world.tenant_id, world.user_id) as db:
            assert db.get(Connection, connection_id).status == "needs_reauth"
        receipt = next(row for row in receipts(world) if row.action == "erp.order.create")
        assert receipt.status == "not_applied"
        assert receipt.environment == "sandbox" and not receipt.verified and receipt.provider_object_id is None
        assert reader.get(ORDERS).raise_for_status().json()["data"] == before
