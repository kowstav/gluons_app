"""Amazon listing quantity changes through the real gateway against the offline simulator.

Simulator evidence only, by design: Release 1 does not connect to Amazon, and the connector refuses
every other environment. The simulator answers the Listings Items API 2021-08-01 shapes, so these
tests prove quantity-only writes, approval, readback and recovery, not anything about Amazon.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from gluons import gateway
from gluons.actions import ConnectorContext, ProviderError
from gluons.connectors import amazon_sp_api as amazon
from gluons.providers import accounts, catalog, simulator
from provider_flow import approve_and_run, automation, connect, receipt_environment, request

ACTIONS = [amazon.SET_QUANTITY]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "amazon_sp_api")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _set(sku: str, quantity: int, expected: int) -> dict:
    return {"sku": sku, "marketplace_id": "ATVPDKIKX0DER", "quantity": quantity, "expected_quantity": expected}


def _patches(world) -> list[tuple[str, str]]:
    return [row for row in simulator.state("amazon_sp_api", world.tenant_id).requests if row[0] == "PATCH"]


def _merchant(world, sku: str) -> dict:
    return amazon.listing(world.tenant_id, sku)["attributes"]["fulfillment_availability"][0]


def test_the_catalog_offers_amazon_only_as_a_simulator():
    view = catalog.get("amazon_sp_api").view()
    assert view["kind"] == "simulator_only" and view["live_connection"] is False
    assert view["connector_available"] and view["simulator_available"]
    assert accounts.simulator_scopes("amazon_sp_api") == []


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_every_environment_but_the_simulator_is_refused_before_any_request(environment):
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Amazon must not be contacted")

    ctx = ConnectorContext(tenant_id="org_x", connection_id="con_x", provider="amazon_sp_api", environment=environment,
                           external_account_id="seller", metadata={}, credentials=lambda: {"api_key": "live-key"},
                           transport=httpx.MockTransport(never))
    payload = amazon.SetListingQuantity(**_set("MUG-1", 4, 10))
    with pytest.raises(ProviderError) as refused:
        amazon.SetListingQuantityConnector().prepare(ctx, payload)
    assert refused.value.kind == "permanent" and "simulator" in str(refused.value)


def test_a_quantity_change_needs_approval_sends_only_the_quantity_and_reads_back(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10)
    before = amazon.listing(world.tenant_id, "MUG-1")
    result = approve_and_run(world, request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 4, 10), "set"))
    assert result.verified and result.status == "success", result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    assert result.receipt["sent"] is True and result.receipt["submission_id"].startswith("submission_sim")
    after = amazon.listing(world.tenant_id, "MUG-1")
    assert _merchant(world, "MUG-1") == {"fulfillment_channel_code": "DEFAULT", "quantity": 4, "lead_time_to_ship_max_days": 2}
    assert after["attributes"]["purchasable_offer"] == before["attributes"]["purchasable_offer"]
    assert after["attributes"]["item_name"] == before["attributes"]["item_name"]
    assert len(_patches(world)) == 1


def test_quantity_zero_pauses_the_listing(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=3)
    result = approve_and_run(world, request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 0, 3), "pause"))
    assert result.verified and result.status == "success", result.reasons
    assert amazon.listing(world.tenant_id, "MUG-1")["summaries"]["ATVPDKIKX0DER"]["status"] == ["DISCOVERABLE"]


def test_a_listing_that_sold_since_approval_or_that_amazon_fulfils_is_refused(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10)
    amazon.sell(world.tenant_id, "MUG-1")
    moved = approve_and_run(world, request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 4, 10), "moved"))
    assert moved.status == "failed" and "quantity_changed" in moved.warnings[0]
    amazon.seed_listing(world.tenant_id, "MUG-FBA", quantity=50, merchant_fulfilled=False)
    fba = approve_and_run(world, request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-FBA", 4, 50), "fba"))
    assert fba.status == "failed" and "not_merchant_fulfilled" in fba.warnings[0]
    assert _patches(world) == []


def test_readback_waits_until_amazon_applies_an_accepted_change(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10, lag_reads=1)
    action = request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 6, 10), "slow")
    pending = approve_and_run(world, action)
    assert pending.status == "retry" and "VERIFICATION_PENDING" in pending.reasons
    done = gateway.execute(action)
    assert done.verified and done.status == "success", done.reasons
    assert _merchant(world, "MUG-1")["quantity"] == 6 and len(_patches(world)) == 1


def test_a_change_to_other_attributes_before_readback_is_a_mismatch(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10, lag_reads=1)
    action = request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 6, 10), "edited")
    assert approve_and_run(world, action).status == "retry"
    amazon.edit_listing(world.tenant_id, "MUG-1", item_name=[{"value": "Renamed", "marketplace_id": "ATVPDKIKX0DER"}])
    checked = gateway.execute(action)
    assert not checked.verified and checked.status == "mismatch"
    assert any("other_fields_changed" in warning for warning in checked.warnings)


def test_a_lost_response_is_found_by_reading_the_listing(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10)
    action = request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 7, 10), "lost")
    simulator.inject_fault("amazon_sp_api", world.tenant_id, "PATCH", r"/listings/.+", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_patches(world)) == 1


def test_a_lost_response_while_amazon_is_still_processing_resends_the_same_quantity(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10, lag_reads=3)
    action = request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 7, 10), "lost-slow")
    simulator.inject_fault("amazon_sp_api", world.tenant_id, "PATCH", r"/listings/.+", 0)
    assert approve_and_run(world, action).status == "retry"
    result = gateway.execute(action)
    for _ in range(4):
        if result.verified:
            break
        result = gateway.execute(action)
    assert result.verified, result.reasons
    assert _merchant(world, "MUG-1")["quantity"] == 7 and len(_patches(world)) == 2


def test_an_unchanged_quantity_sends_nothing(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=5)
    result = approve_and_run(world, request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 5, 5), "same"))
    assert result.verified and result.receipt["sent"] is False and _patches(world) == []


def test_shadow_previews_the_listing_and_writes_nothing(world):
    connection_id, automation_id = _setup(world)
    amazon.seed_listing(world.tenant_id, "MUG-1", quantity=10)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, amazon.SET_QUANTITY, _set("MUG-1", 4, 10),
                                              "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["listing"]["current_quantity"] == 10
    assert preview.preview["environment"] == "simulator" and _patches(world) == []


def test_the_simulator_refuses_merge_outside_offer_and_stock_attributes(world):
    connect(world, "amazon_sp_api")
    amazon.seed_listing(world.tenant_id, "MUG-1")
    transport = simulator.transport("amazon_sp_api", world.tenant_id)
    with httpx.Client(transport=transport, base_url=amazon.SIMULATOR_HOST,
                      headers={"Authorization": f"Bearer {simulator.credential('amazon_sp_api')['api_key']}"}) as client:
        reply = client.patch(amazon._path("MUG-1"), params={"marketplaceIds": "ATVPDKIKX0DER"}, json={
            "productType": "PRODUCT", "patches": [{"op": "merge", "path": "/attributes/item_name", "value": [{"value": "x"}]}]})
        preview = client.patch(amazon._path("MUG-1"), params={"marketplaceIds": "ATVPDKIKX0DER", "mode": "VALIDATION_PREVIEW"},
                               json={"productType": "PRODUCT", "patches": [{"op": "merge", "path": "/attributes/fulfillment_availability",
                                                                             "value": [{"fulfillment_channel_code": "DEFAULT", "quantity": 1}]}]})
    assert reply.json()["status"] == "INVALID" and reply.json()["issues"][0]["code"] == "SIMULATOR_MERGE_UNSUPPORTED"
    assert preview.json()["status"] == "VALID" and _merchant(world, "MUG-1")["quantity"] == 10
