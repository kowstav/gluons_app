"""Parcels for an order. Buying and refunding a label go through approval; the rest only reads the carrier."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from gluons.api.deps import IdempotencyKey, PrincipalDep
from gluons.commerce import shipping
from gluons.connectors import shippo, shiprocket

router = APIRouter(prefix="/v1/shipping", tags=["shipping"])


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RatesRequest(_Request):
    automation_id: str = Field(min_length=3, max_length=40)
    connection_id: str = Field(min_length=3, max_length=40)
    shipment: shippo.Shipment


class LabelRequest(_Request):
    automation_id: str = Field(min_length=3, max_length=40)
    connection_id: str = Field(min_length=3, max_length=40)
    label: shippo.LabelPurchase


class CourierRequest(_Request):
    automation_id: str = Field(min_length=3, max_length=40)
    connection_id: str = Field(min_length=3, max_length=40)
    courier: shiprocket.AssignCourier


class ParcelRequest(_Request):
    label_receipt_id: str = Field(min_length=5, max_length=40)


class LabelRefundRequest(ParcelRequest):
    reason: Literal["order_cancelled", "address_corrected", "duplicate_label", "other"]


@router.post("/rates")
def rates(body: RatesRequest, principal: PrincipalDep, key: IdempotencyKey) -> dict[str, Any]:
    return asdict(shipping.execute(principal, action=shippo.SHIPMENT, automation_id=body.automation_id, connection_id=body.connection_id,
                                   payload=body.shipment.model_dump(), idempotency_key=key))


@router.post("/labels")
def buy_label(body: LabelRequest, principal: PrincipalDep, key: IdempotencyKey) -> dict[str, Any]:
    return asdict(shipping.execute(principal, action=shippo.LABEL, automation_id=body.automation_id, connection_id=body.connection_id,
                                   payload=body.label.model_dump(), idempotency_key=key))


@router.post("/couriers")
def assign_courier(body: CourierRequest, principal: PrincipalDep, key: IdempotencyKey) -> dict[str, Any]:
    """Shiprocket, for deliveries in India. Gluons then looks at the parcel every six hours, for up to 30 days."""
    return asdict(shipping.execute(principal, action=shiprocket.AWB, automation_id=body.automation_id, connection_id=body.connection_id,
                                   payload=body.courier.model_dump(mode="json"), idempotency_key=key))


@router.post("/labels/refunds")
def refund_label(body: LabelRefundRequest, principal: PrincipalDep) -> dict[str, Any]:
    return asdict(shipping.refund_label(principal, label_receipt_id=body.label_receipt_id, reason=body.reason))


@router.post("/dispatches")
def confirm_dispatch(body: ParcelRequest, principal: PrincipalDep) -> dict[str, Any]:
    return asdict(shipping.record(principal, label_receipt_id=body.label_receipt_id, fact="dispatch"))


@router.post("/deliveries")
def confirm_delivery(body: ParcelRequest, principal: PrincipalDep) -> dict[str, Any]:
    return asdict(shipping.record(principal, label_receipt_id=body.label_receipt_id, fact="delivery"))


@router.get("/parcels")
def parcels(principal: PrincipalDep, order_id: str = Query(min_length=1, max_length=200, pattern=shippo.ORDER_ID)) -> dict[str, Any]:
    return shipping.order_parcels(principal, order_id)
