"""Every provider write against every failure in the shared pack, through the real gateway.

The rules each one must keep, whatever the provider does:

- the provider never does the same thing twice;
- Gluons never says something is verified until a separate read shows it;
- when Gluons cannot tell whether a write landed, it looks, and if looking cannot tell, it stops.

Simulator evidence only. See provider_failures.py for what that does and does not show.
"""
from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest
from sqlalchemy import delete, func, select

from gluons import gateway, provider_webhooks, vault
from gluons.actions import all_actions, get_action, get_connector
from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Connection, Notification, ProviderWebhookEndpoint, ProviderWebhookEvent
from gluons.db.session import tenant_tx
from gluons.providers import accounts, catalog, simulator, webhooks
from provider_failures import SCENARIOS, Kit, ready, settle
from provider_flow import approve_and_run


@pytest.fixture(autouse=True)
def no_leftover_alerts(world):
    """Removed access alerts the owner. Unsent alerts would fill the delivery pass of a later test."""
    yield
    with tenant_tx(world.tenant_id) as db:
        db.execute(delete(Notification))


every_write = pytest.mark.parametrize("scenario", SCENARIOS, ids=str)


def _receipt(kit: Kit, result: gateway.ActionResult) -> ActionReceipt:
    with tenant_tx(kit.tenant) as db:
        row = db.get(ActionReceipt, result.receipt_id)
        db.expunge(row)
    return row


def _connection_status(kit: Kit) -> str:
    with tenant_tx(kit.tenant) as db:
        return db.get(Connection, kit.connection_id).status


def test_no_provider_write_is_missing_from_the_pack():
    simulated = {(provider, name) for name, spec in all_actions().items() if spec.is_write
                 for provider in simulator.SIMULATORS if get_connector(provider, name)}
    assert simulated == {(scenario.provider, scenario.action) for scenario in SCENARIOS}


@every_write
def test_a_busy_or_silent_provider_gets_one_write_in_the_end(world, scenario):
    """Rate limited, then down, then a request that vanished. None of these did anything."""
    kit, payload = ready(world, scenario)
    action = kit.request(payload)
    kit.fail("rate_limited")
    limited = approve_and_run(world, action)
    # The provider answered with a refusal to process, so it is also counted as unreachable for the outage alert.
    assert limited.status == "retry" and limited.reasons == ("PROVIDER_UNAVAILABLE", gateway.PROVIDER_UNREACHABLE)
    assert _receipt(kit, limited).status == "not_applied"
    kit.fail("unavailable")
    assert gateway.execute(action).reasons == ("PROVIDER_UNAVAILABLE", gateway.PROVIDER_UNREACHABLE)
    kit.fail("lost_request")
    lost = gateway.execute(action)
    assert lost.status == "retry" and lost.reasons == ("OUTCOME_UNCERTAIN",) and kit.writes() == 0
    done = settle(kit, action, lost)
    if scenario.stops_when_unsure:
        assert not done.verified and _receipt(kit, done).status == "uncertain" and kit.writes() == 0
        return
    assert done.verified and kit.writes() == 1, (done.status, done.reasons, done.warnings)
    assert gateway.execute(action).duplicate and kit.writes() == 1


@every_write
@pytest.mark.parametrize("failure", ["lost_response", "failed_after_acting", "unreadable_reply"])
def test_a_write_whose_answer_is_lost_is_found_and_not_repeated(world, scenario, failure):
    kit, payload = ready(world, scenario)
    kit.fail(failure)
    action = kit.request(payload)
    first = approve_and_run(world, action)
    assert first.status == "retry" and not first.verified and first.reasons == ("OUTCOME_UNCERTAIN",)
    assert kit.writes() == 1
    done = settle(kit, action, first)
    assert done.verified, (done.status, done.reasons, done.warnings)
    assert kit.writes() == 1 or (scenario.repeat_is_harmless and kit.writes() == 2)


@every_write
def test_a_provider_that_still_shows_the_old_state_is_never_called_verified(world, scenario):
    """Today most connectors call this a mismatch at once. That is safe but final, so the runtime owner
    decides whether to look again first. This test holds either way."""
    kit, payload = ready(world, scenario)
    kit.fail("stale_reads", times=3)
    result = approve_and_run(world, kit.request(payload))
    assert not result.verified and result.status in ("mismatch", "retry")
    assert not _receipt(kit, result).verified
    gateway.execute(kit.request(payload))
    assert kit.writes() == 1


@every_write
def test_removed_access_stops_work_before_the_write(world, scenario):
    kit, payload = ready(world, scenario)
    simulator.revoke_key(scenario.provider, kit.tenant)
    action = kit.request(payload)
    result = approve_and_run(world, action)
    assert result.status == "waiting_external" and result.reasons == ("CONNECTION_REAUTH_REQUIRED",)
    assert _connection_status(kit) == "needs_reauth"
    simulator.revoke_key(scenario.provider, kit.tenant, False)
    again = gateway.execute(action)
    # Nobody refused the work, so it waits for the owner to reconnect instead of failing. Nothing is written meanwhile.
    assert again.status == "waiting_external" and "CONNECTION_NOT_HEALTHY" in again.reasons and kit.writes() == 0


@every_write
def test_access_removed_right_after_the_write_leaves_it_unconfirmed(world, scenario):
    kit, payload = ready(world, scenario)
    kit.fail("access_removed")
    action = kit.request(payload)
    first = approve_and_run(world, action)
    assert first.status == "retry" and first.reasons == ("VERIFICATION_PENDING",) and not first.verified
    simulator.revoke_key(scenario.provider, kit.tenant, False)
    done = settle(kit, action, first)
    assert done.verified and kit.writes() == 1, (done.status, done.reasons, done.warnings)


def _amount(scenario, payload) -> int | None:
    spec = get_action(scenario.action)
    return spec.amount_minor(spec.input_model.model_validate(payload)) if spec.amount_minor else None


MONEY = [scenario for scenario in SCENARIOS if get_action(scenario.action).amount_minor]


@pytest.mark.parametrize("scenario", MONEY, ids=str)
def test_money_over_the_limit_or_in_another_currency_never_reaches_the_provider(world, scenario):
    kit, payload = ready(world, scenario)
    amount = _amount(scenario, payload)
    assert amount
    sent = len(kit.state.requests)
    over = gateway.execute(kit.request(payload, "over", automation_id=kit.policy(amount - 1)))
    assert over.status == "denied" and over.reasons == ("PER_ACTION_LIMIT_EXCEEDED",)
    foreign = gateway.execute(kit.request(payload, "foreign", automation_id=kit.policy(amount * 2, "EUR")))
    assert foreign.status == "denied" and foreign.reasons == ("POLICY_CURRENCY_MISMATCH",)
    assert len(kit.state.requests) == sent


# Where each provider keeps the amount it recorded. A provider that quietly records another one must be caught.
RECORDED_AMOUNT = {
    "stripe.checkout.create_session": ("cs:", ("amount_total",)),
    "stripe.refund.create": ("re:", ("amount",)),
    "razorpay.payment_link.create": ("plink:", ("amount",)),
    "razorpay.refund.create": ("rfnd:", ("amount",)),
}


@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if s.action in RECORDED_AMOUNT], ids=str)
def test_a_provider_that_records_a_different_amount_is_a_mismatch(world, scenario, monkeypatch):
    kit, payload = ready(world, scenario)
    prefix, fields = RECORDED_AMOUNT[scenario.action]
    connector = type(get_connector(scenario.provider, scenario.action))
    original = connector.execute

    def altered(self, ctx, data, key):
        result = original(self, ctx, data, key)
        row = kit.state.objects[f"{prefix}{result.provider_object_id}"]
        for name in fields:
            row[name] += 1
        return result

    monkeypatch.setattr(connector, "execute", altered)
    result = approve_and_run(world, kit.request(payload))
    assert result.status == "mismatch" and not result.verified and kit.writes() == 1


# --- Events --------------------------------------------------------------------------------------

EVENT_PROVIDERS = [info.id for info in catalog.PROVIDERS.values() if info.kind == "connector" and webhooks.get(info.id)]


@pytest.mark.parametrize("provider", EVENT_PROVIDERS)
def test_events_count_once_and_forged_or_replayed_ones_not_at_all(world, provider):
    browser = replace(world.owner, session_id="owner-browser")
    connection = accounts.connect_simulator(browser, provider)
    endpoint = provider_webhooks.create_endpoint(browser, provider, connection_id=connection["id"])["id"]
    spec = webhooks.get(provider)
    with tenant_tx(world.tenant_id) as db:
        secret = vault.read(db, world.tenant_id, db.get(ProviderWebhookEndpoint, endpoint).secret_ref)["secret"]
    payload, extra = spec.sample((spec.recommended_events or ("campaign.sent",))[0], {"id": "obj_1"})
    raw = json.dumps(payload).encode()

    def deliver(body: bytes, key: str = secret, at: float | None = None):
        signed = time.time() if at is None else at
        return provider_webhooks.receive(provider, endpoint, body, {**extra, **webhooks.sign(spec.scheme, body, key, signed)})

    def refused(**kwargs) -> str:
        with pytest.raises(GluonsError) as error:
            deliver(raw, **kwargs)
        return error.value.code

    assert refused(key=webhooks.issue_secret(spec.scheme)) == "WEBHOOK_SIGNATURE_INVALID"
    good = webhooks.sign(spec.scheme, raw, secret, time.time())
    with pytest.raises(GluonsError):
        provider_webhooks.receive(provider, endpoint, raw + b" ", {**extra, **good})
    assert deliver(raw)["status"] == "accepted"
    # Providers resend for days. An old signature is either outside the window or recognised as the same event.
    assert deliver(raw)["status"] == "duplicate"
    try:
        assert deliver(raw, at=time.time() - 86_400)["status"] == "duplicate"
    except GluonsError as error:
        assert error.code == "WEBHOOK_SIGNATURE_INVALID"
    with tenant_tx(world.tenant_id) as db:
        assert db.scalar(select(func.count()).select_from(ProviderWebhookEvent)) == 1
        event = db.scalar(select(ProviderWebhookEvent))
        assert event.environment == "simulator" and event.payload_hash


def test_every_failure_in_the_pack_is_described():
    with pytest.raises(ValueError, match="unknown failure"):
        simulator.inject_failure("stripe", "org_x", "explodes", "POST", ".*")
    assert all(text.endswith(".") for text in simulator.FAILURES.values())
