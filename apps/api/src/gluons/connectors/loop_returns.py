"""Loop Returns: process or close one return the owner has reviewed.

Loop's API is versioned by date; Gluons pins `https://api.loopreturns.com/api/2026-10`, the current
stable version, because an unpinned request falls back to the oldest supported one. Requests
authenticate with an API key in `X-Authorization`, created in Loop Admin with the `returns` scope.
Loop has no sandbox, so a connection is either production or the offline simulator, and a simulator
key is refused anywhere else.

Processing a return (R3) archives it and fulfils its outcomes, such as exchange orders and gift
cards, so it can move money or stock. Gluons sends it only for an open return whose total and
currency are exactly what the owner approved. Loop answers `true` when the work is queued, not when
it is done, so readback stays pending until the return is closed and is read again, never sent again.
Loop refuses to process a closed return, but does not say what a second call does while the first is
still queued. So after a lost response Gluons waits for the return to close rather than resend; if
Loop's background job fails, the return stays open and the owner resolves it in Loop.

Cash refunds have their own approval. Loop's docs do not say whether `process` refunds the original
payment, and Loop has no refund-only call, so plain processing refuses a return that still has a cash
refund outstanding (its `refund` amount less what `refunds[]` already records). Such a return is
processed only by `process_with_refund`, which needs its own permission and the exact refund amount
the owner approved. Its readback waits until `refunds[]` records exactly that amount; more than that is
a mismatch. A return refunded in part before processing is refused, for the owner to reconcile in Loop.
Every read passes `currency_type=shop`, because Loop documents `refund` in the shopper's currency
unless asked otherwise, while `currency` is the store's.

Closing a return (R2) ends it without fulfilling anything; the items cannot be returned again and the
return also closes in the store. Neither action proves a gift card or exchange reached the customer,
and readback says so. Loop reports a refused action as HTTP 200 with an `errors` object, which Gluons
treats as a failure.

Item dispositions (R2) record what happens to each received item: `back_to_stock`, `resale_hold`,
`recycle`, `donate` or `missing`, through `POST /dispositioning/assess`. Gluons sends them only for
line items of the named return and reads each one back from the return's `line_items[].disposition`.
Loop does not say whether `back_to_stock` restocks the store, or what a second assessment does.

A real Loop shop connects with the owner's API key (ADR-058) when the deployment switches Loop on;
otherwise these actions run against the offline simulator below. Facts checked 2026-12-11 and
2026-12-12 against docs.loopreturns.com (authentication and scopes, versioning, return details and
list, process, close, assess dispositions, error codes and rate limits).
"""
from __future__ import annotations

import json
import re
from typing import Any

import httpx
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
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI
from gluons.providers.money import from_minor, to_minor

PROVIDER = "loop_returns"
PROCESS = "loop_returns.return.process"
CLOSE = "loop_returns.return.close"
PROCESS_WITH_REFUND = "loop_returns.return.process_with_refund"
ASSESS = "loop_returns.items.assess"
DISPOSITIONS = ("back_to_stock", "resale_hold", "recycle", "donate", "missing")
API_VERSION = "2026-10"
_CODE = re.compile(r"^[A-Z_]{1,64}$")


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    key = credentials.get("api_key")
    if not isinstance(key, str) or not key:
        raise ProviderError("auth", "The stored Loop API key is incomplete. Reconnect the account.")
    return {"X-Authorization": key}


LOOP = ProviderAPI(PROVIDER, production=f"https://api.loopreturns.com/api/{API_VERSION}", headers=_auth)


def _check_key(ctx: ConnectorContext) -> None:
    key = ctx.credentials().get("api_key")
    is_sim = isinstance(key, str) and key.startswith(simulator.SIM_PREFIX)
    if not isinstance(key, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Loop API key does not match this connection. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return LOOP.call(ctx, method, path, **kwargs)


def _details(ctx: ConnectorContext, return_id: int) -> dict[str, Any] | None:
    found = _call(ctx, "GET", "/warehouse/return/details", params={"return_id": return_id, "currency_type": "shop"}, allow_404=True)
    return found if isinstance(found, dict) and found.get("id") == return_id else None


def _act(ctx: ConnectorContext, return_id: int, action: str) -> None:
    answer = _call(ctx, "POST", f"/warehouse/return/{return_id}/{action}")
    if answer is True:
        return
    errors = answer.get("errors") if isinstance(answer, dict) else None
    code = errors.get("code") if isinstance(errors, dict) else None
    if isinstance(code, str) and _CODE.fullmatch(code):
        raise ProviderError("permanent", f"Loop refused to {action} the return ({code}).")
    raise ProviderError("ambiguous", f"Loop did not confirm that it accepted the {action} request.")


def _refunds(found: dict[str, Any]) -> tuple[int | None, int | None]:
    """The return's cash refund and what Loop already records as refunded, in minor units of its currency.
    None means Gluons cannot tell, which always blocks a write."""
    currency = str(found.get("currency") or "")
    raw = found.get("refund")
    if raw in (None, "") and "refund" not in str(found.get("outcome") or ""):
        raw = "0"
    refund = to_minor(raw, currency) if raw not in (None, "") else None
    rows = found.get("refunds") or []
    refunded: int | None = 0
    if not isinstance(rows, list):
        return refund, None
    for row in rows:
        amount = to_minor(row.get("amount"), currency) if isinstance(row, dict) and row.get("currency") == currency else None
        if amount is None:
            return refund, None
        refunded += amount
    return refund, refunded


def _summary(found: dict[str, Any]) -> dict[str, Any]:
    currency = str(found.get("currency") or "")
    refund, refunded = _refunds(found)
    return {"state": found.get("state"), "outcome": found.get("outcome"), "currency": found.get("currency"),
            "total_minor": to_minor(found.get("total"), currency), "order_name": found.get("order_name"),
            "type": found.get("type"), "refund_minor": refund, "refunded_minor": refunded}


def _open_problems(found: dict[str, Any], summary: dict[str, Any], total_minor: int, currency: str) -> list[str]:
    problems = []
    if found.get("state") == "review":
        problems.append("return_flagged_for_review")
    elif found.get("state") != "open":
        problems.append("return_not_open")
    if found.get("currency") != currency:
        problems.append("currency_mismatch")
    if summary["total_minor"] != total_minor:
        problems.append("total_changed")
    if summary["refund_minor"] is None or summary["refunded_minor"] is None:
        problems.append("refund_amount_unreadable")
    return problems


def _closed_lookup(ctx: ConnectorContext, return_id: int) -> ProviderResult:
    """After a lost process reply, wait for Loop to close the return rather than send it again."""
    found = _details(ctx, return_id)
    if not found:
        raise ProviderError("ambiguous", "Loop no longer shows this return. Reconcile it by hand.")
    if found.get("state") == "closed":
        return ProviderResult(str(return_id), {**_summary(found), "recovered_by_lookup": True})
    raise ProviderError("ambiguous", "Loop has not closed this return yet. If processing was queued it closes on its "
                                     "own; check Loop before trying again.")


class _LoopConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return LOOP.client(ctx)


class ProcessReturn(BaseModel):
    """Fulfil one open return. `total_minor` must equal the return's total in Loop."""

    model_config = ConfigDict(extra="forbid")
    return_id: int = Field(ge=1)
    total_minor: int = Field(ge=0, le=100_000_000)
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")


class ProcessReturnConnector(_LoopConnector):
    def _check(self, ctx: ConnectorContext, payload: ProcessReturn) -> dict[str, Any]:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("permanent", "Loop has no such return.")
        summary = _summary(found)
        problems = _open_problems(found, summary, payload.total_minor, payload.currency)
        if "refund_amount_unreadable" not in problems:
            if summary["refund_minor"] > summary["refunded_minor"]:
                # Processing may refund the original payment; that needs the separate refund approval.
                problems.append("cash_refund_needs_separate_approval")
            elif summary["refund_minor"] < summary["refunded_minor"]:
                problems.append("refunds_exceed_return_reconcile_in_loop")
        return {**summary, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: ProcessReturn) -> dict:
        return {"would_process_return": payload.return_id, "return": self._check(ctx, payload),
                "approved_total": from_minor(payload.total_minor, payload.currency),
                "notice": "Processing fulfils the return's outcomes, such as exchanges and gift cards, and archives it. "
                          "It cannot be undone in Gluons."}

    def execute(self, ctx: ConnectorContext, payload: ProcessReturn, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Loop processing refused before sending: " + ", ".join(check["problems"]) + ".")
        _act(ctx, payload.return_id, "process")
        return ProviderResult(str(payload.return_id), {"queued": True, "outcome": check["outcome"],
                                                       "total_minor": check["total_minor"], "currency": check["currency"]})

    def lookup(self, ctx: ConnectorContext, payload: ProcessReturn, idempotency_key: str) -> ProviderResult | None:
        return _closed_lookup(ctx, payload.return_id)

    def verify(self, ctx: ConnectorContext, payload: ProcessReturn, result: ProviderResult) -> Readback:
        found = _details(ctx, payload.return_id)
        if not found:
            return Readback(found=False, matches=False, mismatches=("return not found",))
        if found.get("state") == "open":
            raise ProviderError("retryable", "Loop has queued the return and is still processing it.")
        summary = _summary(found)
        mismatches = []
        if found.get("state") != "closed":
            mismatches.append("state")
        if summary["total_minor"] != payload.total_minor or found.get("currency") != payload.currency:
            mismatches.append("total")
        if summary["refunded_minor"] is None or summary["refunded_minor"] != summary["refund_minor"]:
            # Recorded refunds must still equal the return's refund, which was already settled before sending.
            mismatches.append("unapproved_refund")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": found.get("id"), **summary, "exchange_orders": len(found.get("exchange_order_name") or []),
            "gift_card_issued": bool(found.get("gift_card")), "cash_refund_sent_by_gluons": False,
            "customer_received_verified": False})


class CloseReturn(BaseModel):
    """End one return without fulfilling it."""

    model_config = ConfigDict(extra="forbid")
    return_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$", description="Kept in the Gluons receipt")


class CloseReturnConnector(_LoopConnector):
    def _check(self, ctx: ConnectorContext, payload: CloseReturn) -> dict[str, Any]:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("permanent", "Loop has no such return.")
        summary = _summary(found)
        return {**summary, "problems": [] if found.get("state") in ("open", "review") else ["return_not_open"]}

    def prepare(self, ctx: ConnectorContext, payload: CloseReturn) -> dict:
        return {"would_close_return": payload.return_id, "return": self._check(ctx, payload),
                "notice": "Closing ends the return without any refund, exchange or credit. The customer cannot return "
                          "these items again, and the return also closes in your store."}

    def execute(self, ctx: ConnectorContext, payload: CloseReturn, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Loop close refused before sending: " + ", ".join(check["problems"]) + ".")
        _act(ctx, payload.return_id, "close")
        return ProviderResult(str(payload.return_id), {"reason": payload.reason, "state_before": check["state"]})

    def lookup(self, ctx: ConnectorContext, payload: CloseReturn, idempotency_key: str) -> ProviderResult | None:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("ambiguous", "Loop no longer shows this return. Reconcile it by hand.")
        if found.get("state") != "closed":
            return None
        return ProviderResult(str(payload.return_id), {"reason": payload.reason, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: CloseReturn, result: ProviderResult) -> Readback:
        found = _details(ctx, payload.return_id)
        if not found:
            return Readback(found=False, matches=False, mismatches=("return not found",))
        closed = found.get("state") == "closed"
        return Readback(found=True, matches=closed, mismatches=() if closed else ("state",), record={
            "id": found.get("id"), **_summary(found), "fulfilled_by_gluons": False})


class ProcessWithRefund(BaseModel):
    """Fulfil one open return that includes a cash refund. Both amounts must equal Loop's."""

    model_config = ConfigDict(extra="forbid")
    return_id: int = Field(ge=1)
    total_minor: int = Field(ge=0, le=100_000_000)
    refund_minor: int = Field(ge=1, le=100_000_000, description="The cash refund the owner approved, in minor units")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")


class ProcessWithRefundConnector(_LoopConnector):
    def _check(self, ctx: ConnectorContext, payload: ProcessWithRefund) -> dict[str, Any]:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("permanent", "Loop has no such return.")
        summary = _summary(found)
        problems = _open_problems(found, summary, payload.total_minor, payload.currency)
        if "refund_amount_unreadable" not in problems:
            if summary["refunded_minor"] and summary["refunded_minor"] >= summary["refund_minor"]:
                problems.append("refund_already_recorded_use_process")
            elif summary["refunded_minor"]:
                problems.append("refund_partly_recorded_reconcile_in_loop")
            elif summary["refund_minor"] != payload.refund_minor:
                problems.append("refund_changed")
        return {**summary, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: ProcessWithRefund) -> dict:
        return {"would_process_return": payload.return_id, "return": self._check(ctx, payload),
                "approved_total": from_minor(payload.total_minor, payload.currency),
                "approved_cash_refund": from_minor(payload.refund_minor, payload.currency),
                "notice": "Processing fulfils the return, including its cash refund to the original payment, and archives "
                          "it. Gluons confirms the refund only when Loop records it. It cannot be undone in Gluons."}

    def execute(self, ctx: ConnectorContext, payload: ProcessWithRefund, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Loop processing refused before sending: " + ", ".join(check["problems"]) + ".")
        _act(ctx, payload.return_id, "process")
        return ProviderResult(str(payload.return_id), {"queued": True, "outcome": check["outcome"], "total_minor": check["total_minor"],
                                                       "refund_minor": payload.refund_minor, "currency": check["currency"]})

    def lookup(self, ctx: ConnectorContext, payload: ProcessWithRefund, idempotency_key: str) -> ProviderResult | None:
        return _closed_lookup(ctx, payload.return_id)

    def verify(self, ctx: ConnectorContext, payload: ProcessWithRefund, result: ProviderResult) -> Readback:
        found = _details(ctx, payload.return_id)
        if not found:
            return Readback(found=False, matches=False, mismatches=("return not found",))
        if found.get("state") == "open":
            raise ProviderError("retryable", "Loop has queued the return and is still processing it.")
        summary = _summary(found)
        refunded = summary["refunded_minor"]
        if found.get("state") == "closed" and refunded is not None and refunded < payload.refund_minor:
            raise ProviderError("retryable", "Loop closed the return but has not recorded the whole refund yet.")
        mismatches = []
        if found.get("state") != "closed":
            mismatches.append("state")
        if summary["total_minor"] != payload.total_minor or found.get("currency") != payload.currency:
            mismatches.append("total")
        if refunded != payload.refund_minor or summary["refund_minor"] != payload.refund_minor:
            mismatches.append("refund")
        refund_ids = [str(row.get("provider_refund_id")) for row in found.get("refunds") or []
                      if isinstance(row, dict) and row.get("provider_refund_id") is not None]
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": found.get("id"), **summary, "provider_refund_ids": refund_ids[:10],
            "refund_recorded_by_loop": refunded == payload.refund_minor, "customer_received_verified": False})


class DispositionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_item_id: int = Field(ge=1)
    disposition_outcome: str = Field(pattern=r"^(back_to_stock|resale_hold|recycle|donate|missing)$")
    note: str | None = Field(default=None, max_length=500, pattern=r"^[^\r\n]*$")


class AssessItems(BaseModel):
    """Record what happens to received items of one return. Each line item must belong to that return."""

    model_config = ConfigDict(extra="forbid")
    return_id: int = Field(ge=1)
    items: list[DispositionItem] = Field(min_length=1, max_length=30)

    @field_validator("items")
    @classmethod
    def _unique(cls, items: list[DispositionItem]) -> list[DispositionItem]:
        if len({item.line_item_id for item in items}) != len(items):
            raise ValueError("each line item may appear once")
        return items


def _dispositions(found: dict[str, Any]) -> dict[int, str | None]:
    result: dict[int, str | None] = {}
    for line in found.get("line_items") or []:
        if isinstance(line, dict) and isinstance(line.get("line_item_id"), int):
            disposition = line.get("disposition")
            result[line["line_item_id"]] = disposition.get("disposition_outcome") if isinstance(disposition, dict) else None
    return result


class AssessItemsConnector(_LoopConnector):
    def _check(self, ctx: ConnectorContext, payload: AssessItems) -> dict[str, Any]:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("permanent", "Loop has no such return.")
        current = _dispositions(found)
        problems = []
        if found.get("state") in ("cancelled", "expired"):
            problems.append("return_not_active")
        if any(item.line_item_id not in current for item in payload.items):
            problems.append("line_item_not_in_return")
        return {"state": found.get("state"), "current": {str(k): v for k, v in current.items()}, "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: AssessItems) -> dict:
        return {"would_assess_return": payload.return_id, "return": self._check(ctx, payload),
                "items": [item.model_dump(exclude_none=True) for item in payload.items],
                "notice": "Loop records these dispositions. It does not say whether back_to_stock restocks your store."}

    def execute(self, ctx: ConnectorContext, payload: AssessItems, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Loop assessment refused before sending: " + ", ".join(check["problems"]) + ".")
        items = [{**item.model_dump(exclude_none=True), "return_processor": "Gluons"} for item in payload.items]
        try:
            answer = _call(ctx, "POST", "/dispositioning/assess", json={"items": items})
        except ProviderError as exc:
            if exc.status == 403:
                # Loop's 403 here means a line item is not in this shop, not that the key was refused.
                raise ProviderError("permanent", "Loop says these line items are not in this shop.", status=403) from exc
            raise
        echoed = {(row.get("line_item_id"), row.get("disposition_outcome")) for row in answer or [] if isinstance(row, dict)}
        if not isinstance(answer, list) or any((item.line_item_id, item.disposition_outcome) not in echoed for item in payload.items):
            raise ProviderError("ambiguous", "Loop did not confirm every disposition.")
        return ProviderResult(str(payload.return_id), {"assessed": len(payload.items)})

    def lookup(self, ctx: ConnectorContext, payload: AssessItems, idempotency_key: str) -> ProviderResult | None:
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("ambiguous", "Loop no longer shows this return. Reconcile it by hand.")
        current = _dispositions(found)
        if all(current.get(item.line_item_id) == item.disposition_outcome for item in payload.items):
            return ProviderResult(str(payload.return_id), {"assessed": len(payload.items), "recovered_by_lookup": True})
        return None

    def verify(self, ctx: ConnectorContext, payload: AssessItems, result: ProviderResult) -> Readback:
        found = _details(ctx, payload.return_id)
        if not found:
            return Readback(found=False, matches=False, mismatches=("return not found",))
        current = _dispositions(found)
        mismatches = tuple(f"line_item:{item.line_item_id}" for item in payload.items
                           if current.get(item.line_item_id) != item.disposition_outcome)
        return Readback(found=True, matches=not mismatches, mismatches=mismatches, record={
            "id": found.get("id"), "dispositions": {str(item.line_item_id): current.get(item.line_item_id) for item in payload.items},
            "store_restock_verified": False})


register_action(ActionSpec(
    name=PROCESS, permission="process_return", risk_tier="R3", capability="returns", input_model=ProcessReturn,
    description="Process one open Loop return with no cash refund outstanding, fulfilling its exchanges or credits, for an approved total",
    required_scopes={PROVIDER: ("returns",)}, irreversible=True,
    resources=lambda payload: {"return": payload.return_id}, amount_minor=lambda payload: payload.total_minor))
register_connector(PROVIDER, PROCESS, ProcessReturnConnector())
register_action(ActionSpec(
    name=CLOSE, permission="close_return", risk_tier="R2", capability="returns", input_model=CloseReturn,
    description="Close one Loop return without fulfilling it", required_scopes={PROVIDER: ("returns",)}, irreversible=True,
    resources=lambda payload: {"return": payload.return_id}))
register_connector(PROVIDER, CLOSE, CloseReturnConnector())
register_action(ActionSpec(
    name=PROCESS_WITH_REFUND, permission="refund_return", risk_tier="R3", capability="returns", input_model=ProcessWithRefund,
    description="Process one open Loop return including its cash refund, for an approved total and refund",
    required_scopes={PROVIDER: ("returns",)}, irreversible=True,
    resources=lambda payload: {"return": payload.return_id},
    amount_minor=lambda payload: max(payload.total_minor, payload.refund_minor)))
register_connector(PROVIDER, PROCESS_WITH_REFUND, ProcessWithRefundConnector())
register_action(ActionSpec(
    name=ASSESS, permission="assess_items", risk_tier="R2", capability="returns", input_model=AssessItems,
    description="Record dispositions for received items of one Loop return", required_scopes={PROVIDER: ("returns",)},
    irreversible=True, resources=lambda payload: {"return": payload.return_id}))
register_connector(PROVIDER, ASSESS, AssessItemsConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above under the pinned version prefix with Loop's return
# shape (string amounts, `state`, `outcome`, `refund`, `refunds[]`, `line_items[].disposition`), the
# `true` reply for queued work, Loop's documented error codes (UNPROCESSABLE_RETURN,
# UNPROCESSABLE_FLAGGED_RETURN) inside an HTTP 200 `errors` body, and `POST /dispositioning/assess`
# with its 403 for line items outside the shop.
# Processing is queued until `finish_processing` plays Loop's background job. Return ids start at
# 910000001 and every return carries `simulator: true`.
# ---------------------------------------------------------------------------------------------


def _refused(message: str, code: str) -> httpx.Response:
    return simulator.json_response(200, {"errors": {"message": message, "code": code}})


class LoopSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        prefix = f"/api/{API_VERSION}"
        if not request.url.path.startswith(prefix + "/"):
            return simulator.json_response(404, {"errors": {"message": "simulator_unknown_api_version", "code": "NOT_FOUND"}})
        path, method = request.url.path[len(prefix):], request.method
        if method == "POST" and path == "/dispositioning/assess":
            return self._assess(request, state)
        if method == "GET" and path == "/warehouse/return/details":
            if request.url.params.get("currency_type") not in (None, "shop", "presentment"):
                return simulator.json_response(422, {"message": "The selected currency type is invalid.", "errors": {}})
            raw = request.url.params.get("return_id")
            if not raw:
                return simulator.json_response(422, {"errors": {"message": "Missing parameter. Please pass in: return_id, "
                                                                           "order_name, or order_id."}})
            row = state.objects.get(f"return:{raw}")
            if row is None:
                return simulator.json_response(404, {"errors": {"message": "No return found with this ID.", "code": "NOT_FOUND"}})
            return simulator.json_response(200, {key: value for key, value in row.items() if not key.startswith("_")})
        match = re.fullmatch(r"/warehouse/return/(\d+)/(process|close)", path)
        if method == "POST" and match:
            row = state.objects.get(f"return:{match.group(1)}")
            if row is None:
                return simulator.json_response(404, {"errors": {"message": "No return found with this ID.", "code": "NOT_FOUND"}})
            return self._process(row, state) if match.group(2) == "process" else self._close(row)
        return simulator.json_response(404, {"errors": {"message": "Not found.", "code": "NOT_FOUND"}})

    @staticmethod
    def _process(row: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        if row["state"] == "review":
            return _refused("Return is open and therefore cannot be processed.", "UNPROCESSABLE_FLAGGED_RETURN")
        if row["state"] != "open":
            return _refused("Return cannot be processed.", "UNPROCESSABLE_RETURN")
        row["_queued"] = row.get("_queued", 0) + 1
        return simulator.json_response(200, True)

    @staticmethod
    def _assess(request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            body = None
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= 30 or not all(
                isinstance(item, dict) and isinstance(item.get("line_item_id"), int) and item.get("disposition_outcome") in DISPOSITIONS
                for item in items):
            return simulator.json_response(422, {"message": "The given data was invalid.", "errors": {}})
        lines = {line["line_item_id"]: line for key, row in state.objects.items() if key.startswith("return:")
                 for line in row.get("line_items", [])}
        if any(item["line_item_id"] not in lines for item in items):
            return simulator.json_response(403, {"message": "This action is unauthorized."})
        answer = []
        for item in items:
            disposition = {"disposition_outcome": item["disposition_outcome"], "return_processor": item.get("return_processor"),
                           "note": item.get("note"), "inspected_at": "2026-12-12T00:00:00+00:00"}
            lines[item["line_item_id"]]["disposition"] = disposition
            answer.append({"line_item_id": item["line_item_id"], **disposition})
        return simulator.json_response(200, answer)

    @staticmethod
    def _close(row: dict[str, Any]) -> httpx.Response:
        if row["state"] not in ("open", "review"):
            return _refused("Return cannot be closed.", "UNPROCESSABLE_RETURN")
        row["state"] = "closed"
        return simulator.json_response(200, True)


def seed_return(tenant_id: str, *, total: str, currency: str = "USD", outcome: str = "exchange+credit",
                state: str = "open", refund: str = "0.00", refunded: str | None = None) -> int:
    """Put one return into a simulated Loop shop. `refunded` plays a refund issued before inspection. Tests and demos only."""
    with simulator._LOCK:
        sim = simulator.state(PROVIDER, tenant_id)
        sim.counters["return"] = sim.counters.get("return", 0) + 1
        return_id = 910_000_000 + sim.counters["return"]
        sim.objects[f"return:{return_id}"] = {
            "id": return_id, "state": state, "order_name": f"#SIM{sim.counters['return']:04d}", "currency": currency,
            "total": total, "outcome": outcome, "type": "standard", "gift_card": None, "exchange_order_name": [],
            "refund": refund, "refunds": [] if refunded is None else [_sim_refund(refunded, currency)],
            "line_items": [{"line_item_id": 920_000_000 + sim.counters["return"], "sku": "SIM-SKU", "title": "Simulated item",
                            "price": total, "return_reason": "Too small", "disposition": None}], "simulator": True}
        return return_id


def finish_processing(tenant_id: str) -> int:
    """Play Loop's background job for every queued return. Tests and demos only; no API path."""
    with simulator._LOCK:
        done = 0
        for key, row in simulator.state(PROVIDER, tenant_id).objects.items():
            if key.startswith("return:") and row.get("_queued") and row["state"] == "open":
                row["state"] = "closed"
                if "credit" in row["outcome"]:
                    row["gift_card"] = row["total"]
                if "exchange" in row["outcome"]:
                    row["exchange_order_name"] = [f"{row['order_name']}-EX"]
                if "refund" in row["outcome"] and not row["refunds"] and row.get("_refund_on_close", True):
                    row["refunds"] = [_sim_refund(row["refund"], row["currency"])]
                done += 1
        return done


def _sim_refund(amount: str, currency: str) -> dict[str, Any]:
    return {"gateway": "simulator", "amount": amount, "currency": currency, "provider_refund_id": None, "provider": "simulator"}


simulator.register(PROVIDER, LoopSimulator)
