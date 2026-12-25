"""Paddle subscription pause, cancel and scheduled-change removal through the real gateway.

Simulator evidence only: no Paddle account, key or network call is involved. The simulator follows
Paddle's documented scheduled-change rules, so these tests prove connector, gateway and readback
behaviour, not that Paddle changed any subscription.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from gluons import gateway
from gluons.connectors import paddle
from gluons.providers import accounts, simulator
from provider_flow import approve_and_run, automation, connect, receipt_environment, request

ACTIONS = [paddle.PAUSE, paddle.CANCEL, paddle.UNDO_CHANGE]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "paddle")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _sub(world, subscription_id: str) -> dict:
    return simulator.state("paddle", world.tenant_id).objects[f"sub:{subscription_id}"]


def _changes(world) -> list[tuple[str, str]]:
    return [(method, path) for method, path in simulator.state("paddle", world.tenant_id).requests
            if method in ("POST", "PATCH") and path.startswith("/subscriptions/")]


def _run(world, connection_id, automation_id, action, key, **data) -> gateway.ActionResult:
    return approve_and_run(world, request(world, automation_id, connection_id, action, {"reason": "Owner asked", **data}, key))


def test_subscription_actions_declare_paddle_subscription_scopes():
    assert {"subscription.read", "subscription.write"} <= set(accounts.simulator_scopes("paddle"))


def test_a_pause_at_the_next_billing_date_is_scheduled_then_withdrawn(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id)
    billed_at = _sub(world, subscription_id)["next_billed_at"]
    paused = _run(world, connection_id, automation_id, paddle.PAUSE, "pause", subscription_id=subscription_id)
    assert paused.verified and paused.status == "success", paused.reasons
    assert receipt_environment(world, paused.receipt_id) == "simulator"
    sub = _sub(world, subscription_id)
    assert sub["status"] == "active" and sub["scheduled_change"] == {"action": "pause", "effective_at": billed_at, "resume_at": None}
    undo = approve_and_run(world, request(world, automation_id, connection_id, paddle.UNDO_CHANGE,
                                          {"subscription_id": subscription_id, "action": "pause"}, "undo"))
    assert undo.verified and undo.status == "success", undo.reasons
    assert sub["scheduled_change"] is None and sub["status"] == "active" and len(_changes(world)) == 2


def test_an_immediate_pause_with_a_resume_date_is_read_back(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id)
    resume = (datetime.now(UTC) + timedelta(days=45)).replace(microsecond=0)
    paused = _run(world, connection_id, automation_id, paddle.PAUSE, "now", subscription_id=subscription_id,
                  effective_from="immediately", resume_at=resume.isoformat())
    assert paused.verified and paused.status == "success", paused.reasons
    sub = _sub(world, subscription_id)
    assert sub["status"] == "paused" and sub["scheduled_change"]["action"] == "resume"


def test_a_cancel_at_the_next_billing_date_is_scheduled_and_takes_effect_then(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id)
    canceled = _run(world, connection_id, automation_id, paddle.CANCEL, "cancel", subscription_id=subscription_id)
    assert canceled.verified and canceled.status == "success", canceled.reasons
    assert _sub(world, subscription_id)["scheduled_change"]["action"] == "cancel"
    paddle.finish_billing_period(world.tenant_id, subscription_id)
    assert _sub(world, subscription_id)["status"] == "canceled"


def test_a_paused_subscription_cancels_only_immediately(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id, status="paused")
    later = _run(world, connection_id, automation_id, paddle.CANCEL, "later", subscription_id=subscription_id)
    assert later.status == "failed" and "paused_cancels_immediately_only" in later.warnings[0]
    now = _run(world, connection_id, automation_id, paddle.CANCEL, "now", subscription_id=subscription_id,
               effective_from="immediately")
    assert now.verified and _sub(world, subscription_id)["status"] == "canceled"
    assert len(_changes(world)) == 1


def test_changes_near_billing_or_on_top_of_a_scheduled_change_are_refused_before_sending(world):
    connection_id, automation_id = _setup(world)
    close = paddle.seed_subscription(world.tenant_id, next_billed_in=timedelta(minutes=10))
    near = _run(world, connection_id, automation_id, paddle.PAUSE, "near", subscription_id=close)
    assert near.status == "failed" and "too_close_to_billing" in near.warnings[0]
    busy = paddle.seed_subscription(world.tenant_id)
    assert _run(world, connection_id, automation_id, paddle.CANCEL, "first", subscription_id=busy).verified
    second = _run(world, connection_id, automation_id, paddle.PAUSE, "second", subscription_id=busy)
    assert second.status == "failed" and "scheduled_change_pending" in second.warnings[0]
    wrong = approve_and_run(world, request(world, automation_id, connection_id, paddle.UNDO_CHANGE,
                                           {"subscription_id": busy, "action": "pause"}, "wrong-undo"))
    assert wrong.status == "failed" and "no_such_scheduled_change" in wrong.warnings[0]
    assert len(_changes(world)) == 1


def test_a_resume_date_before_the_pause_starts_is_refused(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id, next_billed_in=timedelta(days=10))
    early = (datetime.now(UTC) + timedelta(days=5)).replace(microsecond=0)
    refused = _run(world, connection_id, automation_id, paddle.PAUSE, "early", subscription_id=subscription_id,
                   resume_at=early.isoformat())
    assert refused.status == "failed" and "resume_before_pause" in refused.warnings[0] and _changes(world) == []


def test_shadow_reads_the_subscription_and_changes_nothing(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, paddle.CANCEL,
                                              {"subscription_id": subscription_id, "reason": "Owner asked"}, "shadow"),
                                      mode="shadow"))
    assert preview.status == "preview" and preview.preview["subscription"]["problems"] == []
    assert _changes(world) == [] and _sub(world, subscription_id)["scheduled_change"] is None


def test_a_lost_pause_response_is_read_back_and_never_resent(world):
    connection_id, automation_id = _setup(world)
    subscription_id = paddle.seed_subscription(world.tenant_id)
    action = request(world, automation_id, connection_id, paddle.PAUSE,
                     {"subscription_id": subscription_id, "reason": "Owner asked"}, "lost")
    simulator.inject_fault("paddle", world.tenant_id, "POST", r"/subscriptions/.+/pause", 0)
    assert approve_and_run(world, action).status == "retry"
    recovered = gateway.execute(action)
    assert recovered.verified and recovered.receipt.get("recovered_by_lookup") is True, recovered.reasons
    assert len(_changes(world)) == 1
