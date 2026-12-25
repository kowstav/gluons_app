"""Behaviour every system of record must show, run through the real gateway.

A new provider adds one `System` that points at its labelled sandbox double. The checks stay the same.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from gluons import gateway
from gluons.core import utcnow
from provider_flow import approve_and_run, automation, request

CREATE, STOCK = "erp.order.create", "erp.stock.read"
ORDER = {"customer": "Harbor Bistro", "reference": "PO-77", "currency": "USD",
         "items": [{"sku": "FISH-1", "quantity": 2, "unit_price_minor": 8_900}, {"sku": "RICE-2", "quantity": 1, "unit_price_minor": 3_100}],
         "delivery_date": (utcnow().date() + timedelta(days=3)).isoformat()}


@dataclass(frozen=True)
class System:
    provider: str
    connect: Callable[[Any, Any], str]
    orders: Callable[[Any], list[dict[str, Any]]]
    fault: Callable[..., Any]
    stock: Callable[[Any, dict[str, int]], None]


class Desk:
    def __init__(self, world, double, system: System):
        self.world, self.double, self.system = world, double, system
        self.connection_id = system.connect(world, double)
        self.automation_id = automation(world, [CREATE, STOCK], [self.connection_id], limit_minor=1_000_000)

    def request(self, action: str, payload: dict[str, Any], key: str) -> gateway.ActionRequest:
        return request(self.world, self.automation_id, self.connection_id, action, payload, key)


def one_draft_order_read_back(desk: Desk) -> None:
    action = desk.request(CREATE, ORDER, "order")
    made = approve_and_run(desk.world, action)
    assert made.verified, (made.status, made.reasons, made.warnings)
    assert gateway.execute(action).duplicate and len(desk.system.orders(desk.double)) == 1


def a_lost_answer_is_found_by_reference(desk: Desk) -> None:
    desk.system.fault(desk.double, drop_response_next=True)
    action = desk.request(CREATE, ORDER, "order")
    first = approve_and_run(desk.world, action)
    assert first.status == "retry" and not first.verified
    assert gateway.execute(action).verified and len(desk.system.orders(desk.double)) == 1


def a_changed_order_is_a_mismatch(desk: Desk) -> None:
    desk.system.fault(desk.double, alter_next=True)
    result = approve_and_run(desk.world, desk.request(CREATE, ORDER, "order"))
    assert result.status == "mismatch" and not result.verified


def a_preview_writes_nothing(desk: Desk) -> None:
    from dataclasses import replace

    result = gateway.execute(replace(desk.request(CREATE, ORDER, "order"), mode="shadow"))
    assert result.status == "preview" and desk.system.orders(desk.double) == []


def stock_is_read_twice(desk: Desk) -> None:
    desk.system.stock(desk.double, {"FISH-1": 7})
    read = {"warehouse": "Warehouse", "skus": ["FISH-1", "NONE-1"]}
    result = gateway.execute(desk.request(STOCK, read, "stock"))
    assert result.verified and result.receipt["stock"]["FISH-1"]["actual_qty"] == 7
    assert result.receipt["stock"]["NONE-1"] is None  # Unknown is not zero.
    desk.system.fault(desk.double, move_stock_after_read={"item_code": "FISH-1", "delta": -4})
    assert gateway.execute(desk.request(STOCK, read, "again")).status == "mismatch"


CHECKS = (one_draft_order_read_back, a_lost_answer_is_found_by_reference, a_changed_order_is_a_mismatch, a_preview_writes_nothing, stock_is_read_twice)
