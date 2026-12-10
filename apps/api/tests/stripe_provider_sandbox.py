"""Opt-in real Stripe test-mode sandbox verification (no live keys, no charges).

Runs only under explicit `provider-sandbox` workflow dispatch when `GLUONS_STRIPE_SANDBOX_KEY`
is configured. Creates one inactive test product (`active=false`), verifies independent Stripe
API readback with `livemode=false`, and confirms an invalid credential fails closed (`401`).
"""
from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, ConfigDict

from gluons import actions, approvals, gateway, policy, vault
from gluons.actions import ActionSpec, ConnectorContext, ProviderError, ProviderResult, Readback, classify_http
from gluons.core import new_id, utcnow
from gluons.db.models import ActionReceipt, Automation, Connection
from gluons.db.session import tenant_tx
from gluons.gateway import ActionRequest
from gluons.net import GuardedClient

STRIPE_HOST = "api.stripe.com"
STRIPE_SANDBOX_ACTION = "stripe_sandbox.product.create_inactive"


def require_stripe_test_key(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        raise ValueError("GLUONS_STRIPE_SANDBOX_KEY is required for Stripe sandbox verification.")
    if value.startswith("sk_live_") or value.startswith("rk_live_"):
        raise ValueError("Refusing live Stripe credential in real-sandbox verification.")
    if not (value.startswith("sk_test_") or value.startswith("rk_test_")):
        raise ValueError("Stripe sandbox verification requires an explicit Stripe test-mode key (sk_test_ or rk_test_).")
    return value


class CreateInactiveTestProduct(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    sku_tag: str


class StripeSandboxConnector:
    """Real Stripe test-mode HTTP connector (transport injectable ONLY in local guard unit tests)."""

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return GuardedClient((STRIPE_HOST,), transport=ctx.transport)

    def prepare(self, ctx: ConnectorContext, payload: CreateInactiveTestProduct) -> dict[str, Any]:
        return {"would_create_inactive_stripe_test_product": payload.model_dump()}

    def _headers(self, ctx: ConnectorContext) -> dict[str, str]:
        token = require_stripe_test_key(ctx.credentials().get("api_key"))
        return {"Authorization": f"Bearer {token}"}

    def _get_product(self, ctx: ConnectorContext, product_id: str) -> dict[str, Any] | None:
        client = self.client(ctx)
        try:
            resp = client.get(f"https://{STRIPE_HOST}/v1/products/{product_id}", headers=self._headers(ctx))
            if resp.status_code == 404:
                return None
            if resp.status_code >= 400:
                raise classify_http(resp.status_code, resp.text)
            return resp.json()
        finally:
            client.close()

    def execute(
        self, ctx: ConnectorContext, payload: CreateInactiveTestProduct, idempotency_key: str
    ) -> ProviderResult:
        headers = {**self._headers(ctx), "Idempotency-Key": idempotency_key}
        client = self.client(ctx)
        try:
            resp = client.post(
                f"https://{STRIPE_HOST}/v1/products",
                headers=headers,
                data={
                    "name": payload.name,
                    "active": "false",
                    "metadata[gluons_proof]": "real_sandbox",
                    "metadata[sku_tag]": payload.sku_tag,
                },
            )
            if resp.status_code >= 400:
                raise classify_http(resp.status_code, resp.text)
            data = resp.json()
            if data.get("livemode") is not False:
                raise ProviderError("permanent", "Stripe returned livemode != false for sandbox check.")
            return ProviderResult(
                provider_object_id=data["id"],
                receipt={"id": data["id"], "livemode": data["livemode"], "active": data.get("active")},
            )
        finally:
            client.close()

    def lookup(
        self, ctx: ConnectorContext, payload: CreateInactiveTestProduct, idempotency_key: str
    ) -> ProviderResult | None:
        client = self.client(ctx)
        try:
            resp = client.get(
                f"https://{STRIPE_HOST}/v1/products/search",
                headers=self._headers(ctx),
                params={"query": f"metadata['sku_tag']:'{payload.sku_tag}'"},
            )
            if resp.status_code >= 400:
                return None
            items = resp.json().get("data") or []
            if len(items) == 1 and items[0].get("livemode") is False:
                return ProviderResult(provider_object_id=items[0]["id"], receipt={"id": items[0]["id"]})
            return None
        finally:
            client.close()

    def verify(
        self, ctx: ConnectorContext, payload: CreateInactiveTestProduct, result: ProviderResult
    ) -> Readback:
        if not result.provider_object_id:
            return Readback(found=False, matches=False)
        data = self._get_product(ctx, result.provider_object_id)
        if data is None:
            return Readback(found=False, matches=False)
        mismatches: list[str] = []
        if data.get("livemode") is not False:
            mismatches.append("livemode")
        if data.get("name") != payload.name:
            mismatches.append("name")
        if data.get("active") is not False:
            mismatches.append("active")
        if (data.get("metadata") or {}).get("sku_tag") != payload.sku_tag:
            mismatches.append("sku_tag")
        return Readback(
            found=True,
            matches=not mismatches,
            record={"id": data["id"], "livemode": data.get("livemode"), "active": data.get("active")},
            mismatches=tuple(mismatches),
        )


def register_stripe_sandbox_action() -> None:
    actions.register_action(
        ActionSpec(
            name=STRIPE_SANDBOX_ACTION,
            permission="write",
            risk_tier="R2",
            capability="stripe_connect",
            input_model=CreateInactiveTestProduct,
            description="Create one inactive test-mode Stripe product and verify readback",
            required_scopes={"stripe": ("sandbox_proof",)},
        )
    )
    actions.register_connector("stripe", STRIPE_SANDBOX_ACTION, StripeSandboxConnector())


def _setup_stripe_sandbox(world, api_key: str) -> tuple[str, str]:
    automation = world.order_automation()
    with tenant_tx(world.tenant_id, world.user_id) as session:
        cred_ref = vault.store(session, world.tenant_id, "stripe", {"api_key": api_key})
        conn = Connection(
            id=new_id("con"),
            tenant_id=world.tenant_id,
            provider="stripe",
            environment="sandbox",
            external_account_id="acct_sandbox_proof",
            account_display="Stripe Test-Mode Sandbox",
            account_confirmed_at=utcnow(),
            granted_scopes=["sandbox_proof"],
            credential_ref=cred_ref,
            metadata_json={"mode": "test"},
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
            {"mode": "supervised", "allowed_actions": [STRIPE_SANDBOX_ACTION], "connection_ids": [conn.id]},
        )
        policy.sign(session, world.owner, pol.id)
    return automation["id"], conn.id


def test_real_stripe_test_mode_product_and_readback(world) -> None:
    api_key = require_stripe_test_key(os.environ.get("GLUONS_STRIPE_SANDBOX_KEY"))
    register_stripe_sandbox_action()
    automation_id, conn_id = _setup_stripe_sandbox(world, api_key)
    sku_tag = new_id("sbx")

    req = ActionRequest(
        tenant_id=world.tenant_id,
        action=STRIPE_SANDBOX_ACTION,
        input={"name": f"Gluons Sandbox Proof {sku_tag}", "sku_tag": sku_tag},
        idempotency_key=f"stripe-sbx-{sku_tag}",
        mode="supervised",
        actor=world.owner.actor_id,
        automation_id=automation_id,
        connection_id=conn_id,
    )
    waiting = gateway.execute(req)
    assert waiting.status == "waiting_approval" and waiting.approval_id
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approvals.decide(session, world.owner, waiting.approval_id, "approve")

    done = gateway.execute(req)
    assert done.status == "success" and done.verified and done.provider_object_id
    with tenant_tx(world.tenant_id, world.user_id) as session:
        receipt = session.get(ActionReceipt, done.receipt_id)
        assert receipt is not None
        assert receipt.environment == "sandbox"
        assert receipt.verified is True
        assert receipt.readback.get("livemode") is False
        assert receipt.readback.get("active") is False

    # Fail-closed check with an invalid test-prefix key: must receive 401/wait without false success.
    bad_req = ActionRequest(
        tenant_id=world.tenant_id,
        action=STRIPE_SANDBOX_ACTION,
        input={"name": "Should Fail 401", "sku_tag": new_id("bad")},
        idempotency_key=new_id("idem"),
        mode="supervised",
        actor=world.owner.actor_id,
        automation_id=automation_id,
        connection_id=_setup_stripe_sandbox(world, "sk_test_" + "invalid_sandbox_token_check")[1],
    )
    wait_bad = gateway.execute(bad_req)
    assert wait_bad.status == "waiting_approval" and wait_bad.approval_id
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approvals.decide(session, world.owner, wait_bad.approval_id, "approve")
    rejected = gateway.execute(bad_req)
    assert rejected.status == "waiting_external"
