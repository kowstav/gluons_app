"""Razorpay settlement reconciliation through the real gateway against the offline simulator.

Simulator evidence only: no Razorpay account, key or network call is involved. The simulator plays
Razorpay settling payments and refunds and answers the documented settlement and reconciliation
paths, so these tests prove the read, the arithmetic and the second-read check, not Razorpay's
real figures.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from pydantic import ValidationError

from gluons import gateway
from gluons.connectors import razorpay
from gluons.providers import simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [razorpay.LINK, razorpay.REFUND, razorpay.RECONCILE]
DAY = date(2026, 12, 9)


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "razorpay")
    return connection_id, automation(world, ACTIONS, [connection_id], currency="INR", limit_minor=500_000)


def _paid(world, connection_id: str, automation_id: str, amount: int, key: str) -> str:
    link = approve_and_run(world, request(world, automation_id, connection_id, razorpay.LINK, {
        "amount_minor": amount, "currency": "INR", "description": "Order", "reference": key}, key))
    return razorpay.simulate_customer_payment(world.tenant_id, link.provider_object_id)["id"]


def _reconcile(world, connection_id: str, automation_id: str, key: str, **period) -> gateway.ActionResult:
    return gateway.execute(request(world, automation_id, connection_id, razorpay.RECONCILE, period, key))


def test_a_day_of_settlements_reconciles_without_approval_or_writes(world):
    connection_id, automation_id = _setup(world)
    first = _paid(world, connection_id, automation_id, 100_000, "order-1")
    _paid(world, connection_id, automation_id, 50_000, "order-2")
    refund = approve_and_run(world, request(world, automation_id, connection_id, razorpay.REFUND,
                                            {"payment_id": first, "amount_minor": 20_000, "currency": "INR",
                                             "reference": "return-1"}, "refund-1"))
    assert refund.verified
    settlement_id = razorpay.simulate_settlement(world.tenant_id, DAY)
    writes_before = len(posted("razorpay", world.tenant_id, "/"))
    result = _reconcile(world, connection_id, automation_id, "recon-day", year=2026, month=12, day=9)
    assert result.status == "success" and result.verified, result.reasons
    assert receipt_environment(world, result.receipt_id) == "simulator"
    report = result.receipt
    assert report["period"] == "2026-12-09" and report["rows"] == 3 and report["problems"] == []
    [settlement] = report["settlements"]
    # 2% fee plus 18% GST on each payment: 2,360 on 100,000 and 1,180 on 50,000.
    assert settlement | {"utr": None} == {
        "id": settlement_id, "found": True, "status": "processed", "utr": None, "amount_minor": 126_460,
        "reported_fees_minor": 3_540, "reported_tax_minor": 540, "rows": 3, "credit_minor": 146_460, "debit_minor": 20_000,
        "fee_minor": 3_540, "tax_minor": 540, "net_of_rows_minor": 126_460, "difference_minor": 0}
    assert report["by_type"]["refund"]["debit_minor"] == 20_000 and report["by_type"]["payment"]["rows"] == 2
    assert "Gluons computed" in report["basis"]
    assert len(posted("razorpay", world.tenant_id, "/")) == writes_before


def test_a_month_read_covers_each_settlement_and_a_quiet_day_is_empty(world):
    connection_id, automation_id = _setup(world)
    _paid(world, connection_id, automation_id, 100_000, "order-1")
    razorpay.simulate_settlement(world.tenant_id, date(2026, 12, 2))
    _paid(world, connection_id, automation_id, 30_000, "order-2")
    razorpay.simulate_settlement(world.tenant_id, date(2026, 12, 3))
    month = _reconcile(world, connection_id, automation_id, "recon-month", year=2026, month=12)
    assert month.verified and len(month.receipt["settlements"]) == 2 and month.receipt["problems"] == []
    quiet = _reconcile(world, connection_id, automation_id, "recon-quiet", year=2026, month=12, day=1)
    assert quiet.verified and quiet.receipt["settlements"] == [] and quiet.receipt["rows"] == 0


def test_a_settlement_that_does_not_match_its_rows_is_reported_not_corrected(world):
    connection_id, automation_id = _setup(world)
    _paid(world, connection_id, automation_id, 100_000, "order-1")
    settlement_id = razorpay.simulate_settlement(world.tenant_id, DAY)
    simulator.state("razorpay", world.tenant_id).objects[f"setl:{settlement_id}"]["amount"] -= 500
    result = _reconcile(world, connection_id, automation_id, "recon-short", year=2026, month=12, day=9)
    assert result.verified and result.receipt["problems"] == ["unexplained_difference"]
    assert result.receipt["settlements"][0]["difference_minor"] == -500


def test_settled_figures_that_move_between_reads_stop_for_review(world, monkeypatch):
    connection_id, automation_id = _setup(world)
    _paid(world, connection_id, automation_id, 100_000, "order-1")
    settlement_id = razorpay.simulate_settlement(world.tenant_id, DAY)
    real = razorpay._reconcile
    calls = []

    def moving(ctx, payload):
        calls.append(1)
        if len(calls) == 2:
            simulator.state("razorpay", world.tenant_id).objects[f"setl:{settlement_id}"]["amount"] += 1
        return real(ctx, payload)

    monkeypatch.setattr(razorpay, "_reconcile", moving)
    result = _reconcile(world, connection_id, automation_id, "recon-moving", year=2026, month=12, day=9)
    assert not result.verified and result.status != "success"


def test_shadow_reads_and_labels_the_report_unverified(world):
    connection_id, automation_id = _setup(world)
    _paid(world, connection_id, automation_id, 100_000, "order-1")
    razorpay.simulate_settlement(world.tenant_id, DAY)
    preview = gateway.execute(replace(request(world, automation_id, connection_id, razorpay.RECONCILE,
                                              {"year": 2026, "month": 12, "day": 9}, "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["verified"] is False
    assert preview.preview["settlements"][0]["difference_minor"] == 0


def test_periods_must_be_real_and_already_started():
    with pytest.raises(ValidationError):
        razorpay.SettlementReconciliation(year=2026, month=2, day=30)
    with pytest.raises(ValidationError):
        razorpay.SettlementReconciliation(year=2099, month=1)
    assert razorpay.SettlementReconciliation(year=2026, month=12).period == "2026-12"
