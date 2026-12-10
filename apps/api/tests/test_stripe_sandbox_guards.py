"""Offline guard tests for the opt-in Stripe real-sandbox proof (never calls live Stripe)."""
from __future__ import annotations

import json

import httpx
import pytest

from gluons import actions
from gluons.actions import ConnectorContext, ProviderError
from gluons.net import SideEffectBlocked, write_permit
from stripe_provider_sandbox import (
    CreateInactiveTestProduct,
    StripeSandboxConnector,
    require_stripe_test_key,
)


def test_stripe_sandbox_rejects_live_and_malformed_keys() -> None:
    assert require_stripe_test_key("sk_test_" + "unit_only") == "sk_test_" + "unit_only"
    assert require_stripe_test_key("rk_test_" + "unit_only") == "rk_test_" + "unit_only"
    for bad in ("", "   ", "sk_" + "live_blocked", "rk_" + "live_blocked", "arbitrary_secret"):
        with pytest.raises(ValueError):
            require_stripe_test_key(bad)


def test_stripe_sandbox_connector_contract_and_livemode_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    connector = StripeSandboxConnector()
    payload = CreateInactiveTestProduct(name="Offline Check", sku_tag="sbx_1")

    def fake_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                json={"id": "prod_test123", "livemode": True, "active": False, "name": payload.name},
            )
        return httpx.Response(
            200,
            content=json.dumps(
                {
                    "id": "prod_test123",
                    "livemode": False,
                    "active": False,
                    "name": payload.name,
                    "metadata": {"sku_tag": payload.sku_tag},
                }
            ).encode("utf-8"),
        )

    ctx = ConnectorContext(
        tenant_id="org_1",
        connection_id="con_1",
        provider="stripe",
        environment="sandbox",
        external_account_id="acct_1",
        metadata={},
        credentials=lambda: {"api_key": "sk_test_" + "unit_only"},
        transport=httpx.MockTransport(fake_handler),
    )

    with pytest.raises(SideEffectBlocked):
        connector.execute(ctx, payload, "idem-1")

    with write_permit("unit-test"), pytest.raises(ProviderError, match="livemode"):
        connector.execute(ctx, payload, "idem-1")

    readback = connector.verify(ctx, payload, actions.ProviderResult(provider_object_id="prod_test123"))
    assert readback.found and readback.matches
