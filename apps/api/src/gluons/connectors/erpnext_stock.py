"""Read-only ERPNext stock levels for the reorder review.

The read goes through the gateway like any action so it is policy-checked, receipted and tied
to the automation's own ERP connection, but it changes nothing (`is_write=False`). Frappe keeps
one `Bin` per item and warehouse with `actual_qty`, `ordered_qty` (open purchase orders),
`reserved_qty` (open sales orders) and `projected_qty`. Its readback is a second, independent
read of the same bins: when stock moves between the two reads the result is a mismatch for the
owner to review, never a silently chosen number. In shadow and replay only the first read runs
(through `prepare`), so those results are labelled unverified.

Fields checked 2026-12-11 against the ERPNext projected-quantity documentation. The same request
works against a real ERPNext site and against `apps/sandbox_erp`, which is labelled a simulator.
"""
from __future__ import annotations

import json
from contextlib import closing
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.connectors.erpnext import ErpOrderConnector, _response_data
from gluons.core import sha256_hex, utcnow

ACTION = "erp.stock.read"
BIN_FIELDS = ("item_code", "warehouse", "actual_qty", "ordered_qty", "reserved_qty", "projected_qty")
QUANTITIES = BIN_FIELDS[2:]
Sku = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")]


class StockRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse: str = Field(min_length=1, max_length=140, pattern=r"^[^\r\n\"\\]+$")
    skus: list[Sku] = Field(min_length=1, max_length=30)

    @field_validator("skus")
    @classmethod
    def distinct(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("List each SKU once.")
        return sorted(values)


def _quantity(value: Any) -> int | None:
    """Whole units only. A fractional or missing quantity is left for the owner to review."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return int(number) if number == number.to_integral_value() else None


class ErpStockReadConnector(ErpOrderConnector):
    def _read(self, ctx: ConnectorContext, payload: StockRead) -> dict[str, Any]:
        params = {"fields": json.dumps(list(BIN_FIELDS)), "limit_page_length": len(payload.skus) + 1,
                  "filters": json.dumps([["warehouse", "=", payload.warehouse], ["item_code", "in", payload.skus]])}
        with closing(self.client(ctx)) as client:
            response = self._send(lambda: client.get(self._url(ctx, "/api/resource/Bin"), headers=self._headers(ctx), params=params))
        rows = _response_data(response)
        if not isinstance(rows, list) or len(rows) > len(payload.skus):
            raise ProviderError("permanent", "ERP returned an unexpected stock listing.")
        stock: dict[str, dict[str, int | None]] = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("warehouse") != payload.warehouse or row.get("item_code") not in payload.skus:
                raise ProviderError("permanent", "ERP returned stock for a different item or warehouse.")
            if row["item_code"] in stock:
                raise ProviderError("permanent", "ERP returned two stock records for one item and warehouse.")
            stock[row["item_code"]] = {name: _quantity(row.get(name)) for name in QUANTITIES}
        return {"warehouse": payload.warehouse, "read_at": utcnow().isoformat(), "environment": ctx.environment,
                "stock": {sku: stock.get(sku) for sku in payload.skus}}

    def prepare(self, ctx: ConnectorContext, payload: StockRead) -> dict[str, Any]:
        return {**self._read(ctx, payload), "verified": False}

    def execute(self, ctx: ConnectorContext, payload: StockRead, idempotency_key: str) -> ProviderResult:
        first = self._read(ctx, payload)
        return ProviderResult(f"stock:{sha256_hex(idempotency_key)[:32]}", first)

    def lookup(self, ctx: ConnectorContext, payload: StockRead, idempotency_key: str) -> ProviderResult | None:
        return None  # A read changes nothing, so reading again is always safe.

    def verify(self, ctx: ConnectorContext, payload: StockRead, result: ProviderResult) -> Readback:
        second = self._read(ctx, payload)
        moved = tuple(sorted(f"{sku} changed between reads" for sku in payload.skus
                             if second["stock"].get(sku) != result.receipt.get("stock", {}).get(sku)))
        return Readback(found=True, matches=not moved, mismatches=moved,
                        record={"warehouse": second["warehouse"], "read_at": second["read_at"], "skus": len(payload.skus)})


register_action(ActionSpec(
    name=ACTION, permission="read", risk_tier="R0", capability="erp", input_model=StockRead, is_write=False,
    description="Read stock levels for the configured SKUs at one ERP warehouse"))
register_connector("erpnext", ACTION, ErpStockReadConnector())
