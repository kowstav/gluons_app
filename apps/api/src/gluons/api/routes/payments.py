"""Customer payments: make a page, see what the provider shows, and ask for a refund."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from gluons.api.deps import IdempotencyKey, PrincipalDep
from gluons.commerce import payments

router = APIRouter(prefix="/v1/payments", tags=["payments"])


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PageRequest(_Request):
    automation_id: str = Field(min_length=3, max_length=40)
    connection_id: str = Field(min_length=3, max_length=40)
    page: dict[str, Any] = Field(description="The page input of the connected provider, checked again by its action")


class RefundRequest(_Request):
    amount_minor: int = Field(ge=1, le=99_999_999)
    reason: str = Field(min_length=3, max_length=200, pattern=r"^[^\r\n\[\]]*\S[^\r\n\[\]]*$")


@router.post("/pages")
def create_page(body: PageRequest, principal: PrincipalDep, key: IdempotencyKey) -> dict[str, Any]:
    return asdict(payments.create_page(principal, automation_id=body.automation_id, connection_id=body.connection_id, payload=body.page,
                                       idempotency_key=key))


@router.post("/pages/{page_receipt_id}/check")
def check(page_receipt_id: str, principal: PrincipalDep) -> dict[str, Any]:
    """Read the provider now. Keeps one receipt each for the payment, every refund, every dispute and the settlement."""
    return payments.check(principal, page_receipt_id)


@router.post("/pages/{page_receipt_id}/refunds")
def refund(page_receipt_id: str, body: RefundRequest, principal: PrincipalDep, key: IdempotencyKey) -> dict[str, Any]:
    return asdict(payments.refund(principal, page_receipt_id=page_receipt_id, amount_minor=body.amount_minor, reason=body.reason, idempotency_key=key))
