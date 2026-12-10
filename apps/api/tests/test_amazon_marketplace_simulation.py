"""GitHub Actions Amazon marketplace event simulation (no AWS, separate from real sandbox evidence)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from amazon_marketplace_simulator import (
    SIMULATOR_HOST,
    SIMULATOR_TOKEN,
    AmazonMarketplaceSimulator,
    sign_event,
)
from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderError, ProviderResult, Readback, classify_http
from gluons.core import new_id, utcnow
from gluons.db.models import ActionReceipt, Automation, Connection
from gluons.db.session import tenant_tx
from gluons.gateway import ActionRequest
from gluons.net import GuardedClient
from helpers import World

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evidence_gate import EvidenceGateError, build_simulation_manifest, validate_manifest  # noqa: E402

SYNC_INVENTORY = "amazon_sim.listing.sync_inventory"


class SyncAmazonInventory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str
    quantity: int
    status: str


class AmazonSimulatorConnector:
    """ActionConnector talking strictly to in-process MockTransport (zero AWS network calls)."""

    def __init__(self, sim: AmazonMarketplaceSimulator) -> None:
        self.sim = sim

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        assert ctx.environment == "simulator" and ctx.transport is not None
        return GuardedClient((SIMULATOR_HOST,), transport=ctx.transport)

    def prepare(self, ctx: ConnectorContext, payload: SyncAmazonInventory) -> dict:
        return {"would_sync_amazon_listing": payload.model_dump()}

    def _read_listing(self, ctx: ConnectorContext, sku: str) -> dict | None:
        client = self.client(ctx)
        try:
            resp = client.get(
                f"https://{SIMULATOR_HOST}/listings/2021-08-01/items/{self.sim.scenario['seller_id']}/{sku}",
                headers={"Authorization": f"Bearer {ctx.credentials()['lwa_access_token']}"},
            )
            if resp.status_code == 404:
                return None
            if resp.status_code >= 400:
                raise classify_http(resp.status_code, resp.text)
            return resp.json()
        finally:
            client.close()

    def execute(self, ctx: ConnectorContext, payload: SyncAmazonInventory, idempotency_key: str) -> ProviderResult:
        client = self.client(ctx)
        try:
            resp = client.request(
                "PATCH",
                f"https://{SIMULATOR_HOST}/listings/2021-08-01/items/{self.sim.scenario['seller_id']}/{payload.sku}",
                headers={
                    "Authorization": f"Bearer {ctx.credentials()['lwa_access_token']}",
                    "Idempotency-Key": idempotency_key,
                },
                json={"quantity": payload.quantity, "status": payload.status},
            )
            if resp.status_code >= 400:
                raise classify_http(resp.status_code, resp.text)
            data = resp.json()
            return ProviderResult(provider_object_id=data["asin"], receipt=data)
        finally:
            client.close()

    def lookup(self, ctx: ConnectorContext, payload: SyncAmazonInventory, idempotency_key: str) -> ProviderResult | None:
        data = self._read_listing(ctx, payload.sku)
        if data and data.get("quantity") == payload.quantity and data.get("status") == payload.status:
            return ProviderResult(provider_object_id=data["asin"], receipt=data)
        return None

    def verify(self, ctx: ConnectorContext, payload: SyncAmazonInventory, result: ProviderResult) -> Readback:
        try:
            data = self._read_listing(ctx, payload.sku)
        except ProviderError:
            raise
        if data is None:
            return Readback(found=False, matches=False)
        mismatches: list[str] = []
        if data.get("asin") != result.provider_object_id:
            mismatches.append("asin")
        if data.get("quantity") != payload.quantity:
            mismatches.append("quantity")
        if data.get("status") != payload.status:
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, record=data, mismatches=tuple(mismatches))


def _register_sim_connector(monkeypatch, sim: AmazonMarketplaceSimulator) -> None:
    spec = ActionSpec(
        name=SYNC_INVENTORY,
        permission="update_inventory",
        risk_tier="R2",
        capability="amazon_sp_api",
        input_model=SyncAmazonInventory,
        description="Sync simulated Amazon marketplace listing quantity and active status",
        required_scopes={"amazon_sp_api": ("inventory_sync",)},
    )
    monkeypatch.setitem(actions._ACTIONS, SYNC_INVENTORY, spec)
    monkeypatch.setitem(actions._CONNECTORS, ("amazon_sp_api", SYNC_INVENTORY), AmazonSimulatorConnector(sim))


def _setup_supervised_world(world: World) -> tuple[str, str]:
    automation = world.order_automation()
    with tenant_tx(world.tenant_id, world.user_id) as session:
        cred_ref = vault.store(
            session,
            world.tenant_id,
            "amazon_sp_api",
            {"lwa_access_token": SIMULATOR_TOKEN},
        )
        conn = Connection(
            id=new_id("con"),
            tenant_id=world.tenant_id,
            provider="amazon_sp_api",
            environment="simulator",
            external_account_id="A1FICTIONALAMZ01",
            account_display="Fictional Amazon US Simulator",
            account_confirmed_at=utcnow(),
            granted_scopes=["inventory_sync"],
            credential_ref=cred_ref,
            metadata_json={"seller_id": "A1FICTIONALAMZ01", "mode": "github_simulated"},
            created_by=world.user_id,
        )
        session.add(conn)
        session.flush()
        row = session.get(Automation, automation["id"])
        row.mode = "supervised"
        row.status = "active"
        pol = policy.propose(
            session,
            world.owner,
            row.id,
            {"mode": "supervised", "allowed_actions": [SYNC_INVENTORY], "connection_ids": [conn.id]},
        )
        policy.sign(session, world.owner, pol.id)
    return automation["id"], conn.id


def test_amazon_marketplace_events_enforce_safety_floor_recovery_and_evidence_gate(world: World, monkeypatch) -> None:
    sim = AmazonMarketplaceSimulator()
    _register_sim_connector(monkeypatch, sim)
    automation_id, conn_id = _setup_supervised_world(world)

    ok_bad, reason_bad, _ = sim.ingest_event(sim.scenario["events"][0], "bad-sig")
    assert not ok_bad and reason_bad == "invalid_signature"

    outcomes: list[tuple[bool, str, dict | None]] = []
    for event in sim.scenario["events"]:
        sig = sign_event(json.dumps(event, sort_keys=True).encode("utf-8"))
        outcomes.append(sim.ingest_event(event, sig))

    assert [o[1] for o in outcomes] == [
        "accepted",
        "duplicate_suppressed",
        "accepted",
        "stale_sequence_suppressed",
        "accepted",
    ]
    pause_plan = outcomes[0][2]
    sync_plan = outcomes[2][2]
    assert pause_plan == {
        "sku": "GLU-BLK-HOODIE-M",
        "hub_quantity": 2,
        "sellable_quantity": 0,
        "target_status": "INACTIVE",
        "reason": "below_safety_floor",
    }
    assert sync_plan["sellable_quantity"] == 6 and sync_plan["target_status"] == "ACTIVE"

    # Drop the first 200 response after the upstream mutation succeeds, then recover cleanly via lookup().
    sim.drop_next_patch_response = True
    req_pause = ActionRequest(
        tenant_id=world.tenant_id,
        action=SYNC_INVENTORY,
        input={"sku": "GLU-BLK-HOODIE-M", "quantity": 0, "status": "INACTIVE"},
        idempotency_key="amz-sim-pause-1",
        mode="supervised",
        actor=world.owner.actor_id,
        automation_id=automation_id,
        connection_id=conn_id,
        transport=sim.transport(),
    )
    first = gateway.execute(req_pause)
    assert first.status == "waiting_approval" and first.approval_id
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approvals.decide(session, world.owner, first.approval_id, "approve")

    ambiguous = gateway.execute(req_pause)
    assert ambiguous.status == "retry"

    recovered = gateway.execute(req_pause)
    assert recovered.status == "success" and recovered.verified
    assert len(sim.write_attempts) == 1
    assert sim.listings["GLU-BLK-HOODIE-M"] == {
        "sku": "GLU-BLK-HOODIE-M",
        "asin": "B0FICT0001",
        "quantity": 0,
        "status": "INACTIVE",
        "seller_id": "A1FICTIONALAMZ01",
    }

    req_qty = ActionRequest(
        tenant_id=world.tenant_id,
        action=SYNC_INVENTORY,
        input={"sku": "GLU-OFFWHT-TEE-L", "quantity": 6, "status": "ACTIVE"},
        idempotency_key="amz-sim-qty-2",
        mode="supervised",
        actor=world.owner.actor_id,
        automation_id=automation_id,
        connection_id=conn_id,
        transport=sim.transport(),
    )
    second = gateway.execute(req_qty)
    assert second.status == "waiting_approval" and second.approval_id
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approvals.decide(session, world.owner, second.approval_id, "approve")

    done_second = gateway.execute(req_qty)
    assert done_second.status == "success" and done_second.verified
    assert sim.listings["GLU-OFFWHT-TEE-L"]["quantity"] == 6

    other = World.create("Unrelated Marketplace Business")
    with tenant_tx(world.tenant_id, world.user_id) as session:
        receipts = session.query(ActionReceipt).filter(ActionReceipt.tenant_id == world.tenant_id).all()
        assert len(receipts) == 2
        assert all(r.environment == "simulator" for r in receipts)
    with tenant_tx(other.tenant_id, other.user_id) as session:
        assert session.query(ActionReceipt).all() == []

    manifest = build_simulation_manifest(
        commit_sha="test-sha",
        suites=["amazon_marketplace_simulation"],
        tests_passed=1,
        tests_failed=0,
    )
    validate_manifest(manifest, expected_class="simulator")
    try:
        validate_manifest(manifest, expected_class="real_sandbox")
    except EvidenceGateError:
        pass
    else:
        raise AssertionError("Expected EvidenceGateError when labelling simulator output as real_sandbox")
