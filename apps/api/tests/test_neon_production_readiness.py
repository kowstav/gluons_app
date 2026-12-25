"""Regression coverage for Neon's production-readiness fixes across worker, security, connectors, and commerce."""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import anyio
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select, update

from gluons import (
    analytics_jobs,
    assist,
    billing,
    data_export,
    events,
    knowledge,
    launch,
    model_gateway,
    net,
    policy,
    trials,
    vault,
)
from gluons.actions import ConnectorContext, ProviderError
from gluons.commerce import service as commerce_service
from gluons.config import get_settings
from gluons.connections import gmail_sync, google, keyed
from gluons.connections import health as connection_health
from gluons.connections import service as connection_service
from gluons.connectors import erpnext as erp_connector
from gluons.connectors import shopify as shopify_connector
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import (
    ActionReceipt,
    BudgetHold,
    Connection,
    Job,
    Notification,
    Organization,
)
from gluons.db.session import public_tx, system_tx, tenant_tx
from gluons.mcp.server import create_server
from gluons.oauth import service as oauth_service
from gluons.order_reader import read_order
from gluons.runtime import lifecycle, worker
from helpers import World, add_member, make_user


def test_worker_registers_analytics_periodic_jobs_and_isolates_tenant_failures(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert analytics_jobs.EXPIRE_TRIALS in worker.HANDLERS
    assert analytics_jobs.SCAN_ANOMALIES in worker.HANDLERS
    assert analytics_jobs.HOUSEKEEPING_HOLDS in worker.HANDLERS
    assert analytics_jobs.EXPIRE_TRIALS in worker.PERIODIC
    assert analytics_jobs.SCAN_ANOMALIES in worker.PERIODIC
    assert analytics_jobs.HOUSEKEEPING_HOLDS in worker.PERIODIC

    world.order_automation()
    other = World.create("Second Healthy Business")
    other.order_automation()
    deleted = World.create("Deleted Business")
    deleted.order_automation()
    with tenant_tx(deleted.tenant_id, deleted.user_id) as session:
        session.get(Organization, deleted.tenant_id).deleted_at = utcnow()

    seen: list[str] = []

    def fake_expire(tenant_id: str) -> list[str]:
        seen.append(tenant_id)
        if tenant_id == world.tenant_id:
            raise RuntimeError("simulated tenant failure")
        return []

    monkeypatch.setattr(trials, "expire_due", fake_expire)
    dummy_job = SimpleNamespace(id="job_test", kind=analytics_jobs.EXPIRE_TRIALS)
    analytics_jobs._expire_trials(dummy_job, "worker-1")

    assert world.tenant_id in seen
    assert other.tenant_id in seen
    assert deleted.tenant_id not in seen


def test_dead_letter_logs_alert_and_notifies_owner_for_tenant_jobs(world: World, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="gluons.worker"):
        with system_tx() as session:
            job = Job(
                id=new_id("job"),
                tenant_id=world.tenant_id,
                kind="run.advance",
                payload={"run_id": "run_deadletter_test"},
                attempts=5,
                max_attempts=5,
            )
        worker._dead_letter(job, "boom")

    assert any(record.message == "job dead-lettered" for record in caplog.records)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        notice = session.execute(
            select(Notification).where(Notification.tenant_id == world.tenant_id, Notification.kind == "job.dead_letter")
        ).scalar_one()
        assert notice.severity == "action"
        assert notice.link.startswith("/incidents/inc_")


def test_scheduler_tick_validates_triggers_and_isolates_interval_errors(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(GluonsError, match="positive integer"):
        lifecycle.create(world.owner, skill_id="multichannel_order_entry", trigger={"kind": "interval", "seconds": 0})
    with pytest.raises(GluonsError, match="positive integer"):
        lifecycle.create(world.owner, skill_id="multichannel_order_entry", trigger={"kind": "interval", "seconds": True})

    auto = world.order_automation(trigger={"kind": "interval", "seconds": 300})
    lifecycle.start_trial(world.owner, auto["id"], "shadow", auto["version"])

    original_submit = lifecycle.submit_event

    def flaky_submit(tenant_id: str, automation_id: str, **kwargs):
        if automation_id == auto["id"]:
            raise RuntimeError("boom during interval enqueue")
        return original_submit(tenant_id, automation_id, **kwargs)

    monkeypatch.setattr(lifecycle, "submit_event", flaky_submit)
    worker.scheduler_tick()

    with system_tx() as session:
        periodic_kinds = set(session.execute(select(Job.kind).where(Job.tenant_id.is_(None))).scalars())
        assert set(worker.PERIODIC) <= periodic_kinds


def test_lifecycle_readiness_rejects_expired_and_tampered_policy(world: World) -> None:
    world.connect_erp("http://127.0.0.1:1/simulator")
    auto = world.order_automation()
    policy_id = world.grant(auto["id"], "supervised")

    with tenant_tx(world.tenant_id, world.user_id) as session:
        pol = session.get(policy.AutomationPolicy, policy_id)
        pol.expires_at = utcnow() - timedelta(minutes=1)
        row = session.get(lifecycle.Automation, auto["id"])
        reasons = lifecycle.readiness(session, row, "supervised")
        assert any("expired" in r["detail"].lower() for r in reasons)

        pol.expires_at = utcnow() + timedelta(days=7)
        pol.signature = "0" * 64
        reasons_sig = lifecycle.readiness(session, row, "supervised")
        assert any("signature" in r["detail"].lower() for r in reasons_sig)


def test_trials_configure_blocks_field_rep_from_owner_trial(world: World) -> None:
    auto = world.order_automation()
    started = lifecycle.start_trial(world.owner, auto["id"], "shadow", auto["version"])
    trial_id = started["trial_id"]

    rep_id, _ = make_user()
    rep = add_member(world.tenant_id, rep_id, "field_rep")
    assist_sess = assist.request_session(rep)
    owner_web = replace(world.owner, session_id="owner-web")
    assist.consent(owner_web, assist_sess["id"], allow_shadow_trial=True)
    rep_with_assist = replace(rep, session_id="rep-web")
    with pytest.raises(GluonsError) as exc:
        trials.configure(rep_with_assist, trial_id, expected_outcomes={"ev1": {"status": "completed"}})
    assert exc.value.code == "NOT_FOUND"


def test_events_subject_sanitization_and_deleted_org_skip(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    delivered: list[tuple[str, str]] = []

    with system_tx() as session:
        session.execute(update(Notification).where(Notification.acknowledged_at.is_(None)).values(acknowledged_at=utcnow()))

    monkeypatch.setattr(settings, "mail_transport", "file")
    deleted = World.create("Deleted Alert Org")
    with tenant_tx(deleted.tenant_id, deleted.user_id) as session:
        events.notify(session, deleted.tenant_id, kind="test_alert", title="Should not send", body="body", severity="action")
        session.get(Organization, deleted.tenant_id).deleted_at = utcnow()
    with tenant_tx(world.tenant_id, world.user_id) as session:
        events.notify(
            session,
            world.tenant_id,
            kind="test_alert",
            title="Line 1\r\nBcc: attacker@evil.test\nLine 2",
            body="body",
            severity="action",
        )
    monkeypatch.setattr(events.mail, "send", lambda to, subject, body: delivered.append((to, subject)))
    assert events.deliver_urgent() == 1
    assert delivered == [(world.email, "Gluons: Line 1 Bcc: attacker@evil.test Line 2")]


def test_policy_ssrf_export_orders_knowledge_and_model_gateway_guards(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Policy recipient/domain normalization & '@' enforcement
    fake_action = SimpleNamespace(name="email.send")
    pol = SimpleNamespace(
        resource_filters={
            "email.send": {
                "allowed_recipients": ["Buyer@Example.com"],
                "allowed_recipient_domains": ["Example.COM"],
            }
        }
    )
    assert policy._resource_violations(pol, fake_action, {"recipient": "buyer@example.com"}) == []
    assert "RECIPIENT_DOMAIN_NOT_ALLOWED" in policy._resource_violations(
        SimpleNamespace(resource_filters={"email.send": {"allowed_recipient_domains": ["example.com"]}}),
        fake_action,
        {"recipient": "example.com"},
    )

    # 2. SSRF blocks unspecified / CGNAT / IPv4-mapped metadata IPv6
    assert net.is_private_address("0.0.0.0") is True
    assert net.is_private_address("100.64.0.1") is True
    assert net.is_private_address("::ffff:169.254.169.254") is True

    # 3. Orders delivery date rejects invalid calendar dates
    assert read_order("deliver by 2026-02-31", today=date(2026, 2, 1)).delivery_date is None
    assert read_order("deliver by 2026-12-15", today=date(2026, 12, 1)).delivery_date == "2026-12-15"

    # 4. Knowledge search matches document titles too
    knowledge.add_document(world.owner, title="Coldchain Handling SOP", body="Maintain 2C to 4C during transit.")
    hits = knowledge.search(world.tenant_id, "Coldchain")
    assert len(hits) == 1 and hits[0]["title"] == "Coldchain Handling SOP"

    # 5. Export includes trial_handoff for multichannel_order_entry runs
    auto = world.order_automation()
    with tenant_tx(world.tenant_id, world.user_id) as session:
        run = lifecycle.Run(
            id=new_id("run"),
            tenant_id=world.tenant_id,
            automation_id=auto["id"],
            skill_id="multichannel_order_entry",
            skill_version=1,
            mode="shadow",
            source="manual",
            source_event_id="ev-export-1",
            status="completed",
            input={"text": "test"},
            state={},
            outcome={"trial_handoff": {"target_automation_id": "aut_target", "run_id": "run_target", "status": "created"}},
        )
        session.add(run)
    exported = data_export.export_page(replace(world.owner, session_id="owner-web"), "runs", limit=50)
    matching = [r for r in exported["records"] if r["id"] == run.id]
    assert matching and matching[0]["trial_handoff"]["target_automation_id"] == "aut_target"

    # 6. Model gateway releases budget hold on unexpected inference exceptions
    monkeypatch.setattr(
        model_gateway,
        "_candidates",
        lambda *args, **kwargs: [
            SimpleNamespace(
                id="m1",
                provider="openai",
                model_id="gpt-4o-mini",
                context_limit=128000,
                input_usd_per_mtok=Decimal(1),
                cache_write_usd_per_mtok=None,
                output_usd_per_mtok=Decimal(1),
            )
        ],
    )
    monkeypatch.setattr(model_gateway.providers, "encoded_request_size", lambda *args: 100)
    monkeypatch.setattr(model_gateway.providers, "infer", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("unexpected parser crash")))

    from pydantic import BaseModel

    class DummyOut(BaseModel):
        ok: bool

    with pytest.raises(RuntimeError, match="unexpected parser crash"):
        model_gateway.complete_structured(
            tenant_id=world.tenant_id,
            purpose="multichannel_order_entry",
            schema=DummyOut,
            system="sys",
            user="usr",
            automation_id=auto["id"],
        )
    with tenant_tx(world.tenant_id, world.user_id) as session:
        assert session.execute(select(BudgetHold).where(BudgetHold.tenant_id == world.tenant_id)).first() is None

    # 7. purge_expired_holds deletes expired BudgetHold rows
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.add(BudgetHold(id=new_id("hld"), tenant_id=world.tenant_id, automation_id=auto["id"], amount_usd=1, expires_at=utcnow() - timedelta(minutes=5)))
    assert billing.purge_expired_holds() >= 1


def test_gmail_sync_html_fallback_jwks_rotation_and_maintenance_isolation(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # HTML-only Gmail ingestion extracts text instead of empty body
    with tenant_tx(world.tenant_id, world.user_id) as session:
        cred = vault.store(session, world.tenant_id, "gmail", {"access_token": "tok"})
        conn = Connection(
            id=new_id("con"),
            tenant_id=world.tenant_id,
            provider="gmail",
            environment="sandbox",
            external_account_id="sub-html",
            account_display="orders@acme.test",
            account_confirmed_at=utcnow(),
            granted_scopes=[google.READ_SCOPE],
            credential_ref=cred,
            status="connected",
            created_by=world.user_id,
        )
        session.add(conn)
        conn_id = conn.id
    auto = lifecycle.create(world.owner, skill_id="multichannel_order_entry", config={"connections": {"email": conn_id}})
    lifecycle.start_trial(world.owner, auto["id"], "shadow", auto["version"])
    gmail_sync.configure(
        replace(world.owner, session_id="owner-web"),
        conn_id,
        auto["id"],
        labels=["INBOX"],
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"emailAddress": "orders@acme.test", "historyId": "100"})),
    )

    html_b64 = base64.urlsafe_b64encode(b"<html><body><p>Order 5 cases FISH-1</p></body></html>").decode()
    msg_doc = {
        "id": "msg_html_1",
        "threadId": "thr_html_1",
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [{"name": "From", "value": "buyer@harbor-bistro.com"}, {"name": "Subject", "value": "HTML PO"}],
            "mimeType": "text/html",
            "body": {"data": html_b64},
        },
    }
    monkeypatch.setattr(gmail_sync, "_request", lambda *args, **kwargs: msg_doc)
    res = gmail_sync.ingest_message(world.tenant_id, conn_id, "msg_html_1")
    assert res["status"] == "ingested"
    with tenant_tx(world.tenant_id, world.user_id) as session:
        saved = session.execute(select(gmail_sync.ChannelMessage).where(gmail_sync.ChannelMessage.external_message_id == f"{conn_id}:msg_html_1")).scalar_one()
        assert "Order 5 cases FISH-1" in saved.body

    # JWKS key rotation refreshes once on unknown kid
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "rotated-kid-1"
    jwk_dict["kty"] = "RSA"
    now_ts = int(utcnow().timestamp())
    token = jwt.encode(
        {
            "aud": "https://api.example.com/push",
            "iss": "https://accounts.google.com",
            "sub": "svc-sub",
            "email": "gmail-push@example.iam.gserviceaccount.com",
            "email_verified": True,
            "iat": now_ts,
            "exp": now_ts + 300,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "rotated-kid-1"},
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "gmail_push_audience", "https://api.example.com/push")
    monkeypatch.setattr(settings, "gmail_push_service_account", "gmail-push@example.iam.gserviceaccount.com")
    monkeypatch.setattr(gmail_sync, "_keys", lambda *, force_refresh=False: [jwk_dict] if force_refresh else [{"kid": "old-kid", "kty": "RSA"}])
    gmail_sync.verify_push(f"Bearer {token}")

    # Google transport/JSON failures raise GluonsError EXTERNAL_UNAVAILABLE
    class BadClient:
        def post(self, *args, **kwargs):
            raise httpx.ConnectTimeout("timeout")

        def close(self) -> None:
            pass

    monkeypatch.setattr(google, "GuardedClient", lambda *args, **kwargs: BadClient())
    with pytest.raises(GluonsError) as g_exc:
        google.refresh({"refresh_token": "tok"})
    assert g_exc.value.code == "EXTERNAL_UNAVAILABLE"


def test_connectors_and_commerce_error_attribution_and_mcp_schema(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. ErpOrderConnector closes client and uses UTC dates
    closed_count = 0

    class TrackingClient(net.GuardedClient):
        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1
            super().close()

    def erp_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"data": {"name": "SO-001", "docstatus": 0}})
        return httpx.Response(200, json={"data": {"name": "SO-001", "docstatus": 0, "customer": "C1", "po_no": "ref-1", "currency": "USD", "items": [{"item_code": "FISH-1", "qty": 1, "rate": 10.0, "delivery_date": (utcnow().date() + timedelta(days=1)).isoformat()}]}})

    conn = erp_connector.ErpOrderConnector()
    monkeypatch.setattr(conn, "client", lambda ctx: TrackingClient(("erp.example",), transport=httpx.MockTransport(erp_handler)))
    ctx = ConnectorContext(
        tenant_id=world.tenant_id, connection_id="con_1", provider="erpnext", environment="sandbox",
        external_account_id="https://erp.example", metadata={"base_url": "https://erp.example"},
        credentials=lambda: {"api_key": "k", "api_secret": "s"},
    )
    payload = erp_connector.CreateErpOrder(
        customer="C1", reference="ref-1", delivery_date=(utcnow().date() + timedelta(days=1)).isoformat(), items=[erp_connector.ErpOrderItem(sku="FISH-1", quantity=1, unit_price_minor=1000)]
    )
    with net.write_permit("test_erp"):
        res = conn.execute(ctx, payload, "idem-1")
    assert res.provider_object_id == "SO-001"
    conn.verify(ctx, payload, res)
    assert closed_count == 2

    # 2. Shippo 401 raises ProviderError("permanent"), NOT "auth"
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.add(
            ActionReceipt(
                id="rcp_ship_test", tenant_id=world.tenant_id, run_id="run_ship", step_id="stp_ship",
                action="shipping.shipment.dispatch", mode="live", environment="sandbox",
                idempotency_key="ship-1", payload_hash="0" * 64,
                status="succeeded", verified=True,
                readback={"order_id": "gid://shopify/Order/1", "tracking_number": "TRK1", "carrier": "usps", "physical_handoff_verified": True},
            )
        )
    monkeypatch.setattr(get_settings(), "shippo_api_token", "bad-shippo-token")
    ship_ctx = ConnectorContext(
        tenant_id=world.tenant_id, connection_id="con_shop", provider="shopify", environment="sandbox",
        external_account_id="shop-1", metadata={"shop": "test.myshopify.com"},
        credentials=lambda: {"access_token": "tok"},
        transport=httpx.MockTransport(lambda req: httpx.Response(401, json={"detail": "bad key"})),
    )
    fc = shopify_connector.FulfillmentConnector()
    with pytest.raises(ProviderError) as ship_exc:
        fc._shipment(
            ship_ctx,
            shopify_connector.RecordFulfillment(
                order_id="gid://shopify/Order/1",
                fulfillment_order_id="gid://shopify/FulfillmentOrder/1",
                shipment_receipt_id="rcp_ship_test",
                tracking_number="TRK1",
                carrier="usps",
                line_items=[shopify_connector.FulfillmentLine(id="gid://shopify/FulfillmentOrderLineItem/1", quantity=1)],
            ),
        )
    assert ship_exc.value.kind == "permanent"

    # 3. Commerce verify_connection marks needs_reauth on auth ProviderError & add_supplier returns 422 on bad email
    with tenant_tx(world.tenant_id, world.user_id) as session:
        cred = vault.store(session, world.tenant_id, "shopify", {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600})
        shop_conn = Connection(
            id=new_id("con"), tenant_id=world.tenant_id, provider="shopify", environment="sandbox",
            external_account_id="gid://shopify/Shop/1", account_display="test.myshopify.com",
            status="connected", granted_scopes=["read_products"], credential_ref=cred,
            metadata_json={"shop": "test.myshopify.com"}, created_by=world.user_id,
        )
        session.add(shop_conn)
        shop_id = shop_conn.id
    plan_id = launch.create_plan(world.owner, goal="Sell fish online")["id"]

    monkeypatch.setattr(commerce_service.shopify, "identity", lambda shop, tok: (_ for _ in ()).throw(ProviderError("auth", "Shopify token revoked", status=401)))
    with pytest.raises(GluonsError) as v_exc:
        connection_service.verify_connection(world.owner, shop_id)
    assert v_exc.value.code == "CONNECTION_REAUTH_REQUIRED"
    assert v_exc.value.status == 409
    with tenant_tx(world.tenant_id, world.user_id) as session:
        assert session.get(Connection, shop_id).status == "needs_reauth"

    with pytest.raises(GluonsError) as sup_exc:
        commerce_service.add_supplier(world.owner, plan_id=plan_id, name="Supplier", email="not-an-email", source_url="https://supplier.example")
    assert sup_exc.value.status == 422

    # 4. MCP connect_service / connection_begin schema exposes supported provider enum
    tools = {t.name: t for t in anyio.run(create_server().list_tools)}
    for tool_name in ("connect_service", "connection_begin"):
        provider_schema = tools[tool_name].input_schema["properties"]["provider"]
        # Native providers plus the owner key connections (ADR-058); each must be one a connection session accepts.
        assert set(provider_schema["enum"]) == set(connection_service.PROVIDER_REQUIREMENTS) | set(keyed.KEYED)

    # Clean up system_tx usage of deleted org test state is handled by per-test worlds
    with public_tx():
        assert oauth_service.resource() is not None
    assert connection_health.REAUTH_CODES


def test_gmail_concurrent_refresh_reuses_refreshed_token(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    with tenant_tx(world.tenant_id, world.user_id) as session:
        cred_ref = vault.store(
            session,
            world.tenant_id,
            "gmail",
            {"access_token": "expired-token", "refresh_token": "refresh-tok", "expires_in": 3600},
        )
        conn = Connection(
            id=new_id("con"),
            tenant_id=world.tenant_id,
            provider="gmail",
            external_account_id="sub-concurrent-1",
            account_display="owner@example.com",
            status="connected",
            granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            credential_ref=cred_ref,
            token_expires_at=utcnow() - timedelta(minutes=5),
            created_by=world.user_id,
        )
        session.add(conn)
        conn_id = conn.id

    refresh_entered = threading.Event()
    allow_refresh_finish = threading.Event()
    refresh_calls: list[str] = []

    def fake_refresh(credential: dict) -> dict:
        refresh_calls.append(credential["access_token"])
        refresh_entered.set()
        assert allow_refresh_finish.wait(timeout=5)
        return {"access_token": "fresh-token", "refresh_token": "refresh-tok", "expires_in": 3600}

    monkeypatch.setattr(google, "refresh", fake_refresh)

    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def worker_one() -> None:
        try:
            with tenant_tx(world.tenant_id, world.user_id) as session:
                row = session.get(Connection, conn_id)
                results["t1"] = connection_service.get_credential(session, world.tenant_id, row)
        except BaseException as exc:
            errors.append(exc)

    def worker_two() -> None:
        try:
            with tenant_tx(world.tenant_id, world.user_id) as session:
                # Stale pre-refresh ORM snapshot before acquiring the FOR UPDATE row lock.
                row = session.get(Connection, conn_id)
                assert refresh_entered.wait(timeout=5)
                t2_waiting_timer = threading.Timer(0.15, allow_refresh_finish.set)
                t2_waiting_timer.start()
                try:
                    results["t2"] = connection_service.get_credential(session, world.tenant_id, row)
                finally:
                    t2_waiting_timer.cancel()
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker_one)
    t2 = threading.Thread(target=worker_two)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not errors
    assert refresh_calls == ["expired-token"]
    assert results["t1"]["access_token"] == "fresh-token"
    assert results["t2"]["access_token"] == "fresh-token"
