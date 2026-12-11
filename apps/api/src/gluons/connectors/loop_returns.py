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

Closing a return (R2) ends it without fulfilling anything; the items cannot be returned again and the
return also closes in the store. Neither action proves a refund or gift card reached the customer,
and readback says so. Loop reports a refused action as HTTP 200 with an `errors` object, which Gluons
treats as a failure.

Real Loop accounts cannot be connected yet, so these actions run only against the offline simulator
below. Facts checked 2026-12-11 against docs.loopreturns.com (authentication and scopes, versioning,
return details and list, process, close, error codes and rate limits).
"""
from __future__ import annotations

import re
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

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
    found = _call(ctx, "GET", "/warehouse/return/details", params={"return_id": return_id}, allow_404=True)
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


def _summary(found: dict[str, Any]) -> dict[str, Any]:
    currency = str(found.get("currency") or "")
    return {"state": found.get("state"), "outcome": found.get("outcome"), "currency": found.get("currency"),
            "total_minor": to_minor(found.get("total"), currency), "order_name": found.get("order_name"),
            "type": found.get("type")}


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
        problems = []
        if found.get("state") == "review":
            problems.append("return_flagged_for_review")
        elif found.get("state") != "open":
            problems.append("return_not_open")
        if found.get("currency") != payload.currency:
            problems.append("currency_mismatch")
        if summary["total_minor"] != payload.total_minor:
            problems.append("total_changed")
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
        found = _details(ctx, payload.return_id)
        if not found:
            raise ProviderError("ambiguous", "Loop no longer shows this return. Reconcile it by hand.")
        if found.get("state") == "closed":
            return ProviderResult(str(payload.return_id), {**_summary(found), "recovered_by_lookup": True})
        raise ProviderError("ambiguous", "Loop has not closed this return yet. If processing was queued it closes on its "
                                         "own; check Loop before trying again.")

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
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": found.get("id"), **summary, "exchange_orders": len(found.get("exchange_order_name") or []),
            "gift_card_issued": bool(found.get("gift_card")), "refund_verified": False, "customer_received_verified": False})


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


register_action(ActionSpec(
    name=PROCESS, permission="process_return", risk_tier="R3", capability="returns", input_model=ProcessReturn,
    description="Process one open Loop return, fulfilling its exchanges, credits or refunds, for an approved total",
    required_scopes={PROVIDER: ("returns",)}, irreversible=True,
    resources=lambda payload: {"return": payload.return_id}, amount_minor=lambda payload: payload.total_minor))
register_connector(PROVIDER, PROCESS, ProcessReturnConnector())
register_action(ActionSpec(
    name=CLOSE, permission="close_return", risk_tier="R2", capability="returns", input_model=CloseReturn,
    description="Close one Loop return without fulfilling it", required_scopes={PROVIDER: ("returns",)}, irreversible=True,
    resources=lambda payload: {"return": payload.return_id}))
register_connector(PROVIDER, CLOSE, CloseReturnConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above under the pinned version prefix with Loop's return
# shape (string amounts, `state`, `outcome`), the `true` reply for queued work, and Loop's documented
# error codes (UNPROCESSABLE_RETURN, UNPROCESSABLE_FLAGGED_RETURN) inside an HTTP 200 `errors` body.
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
        if method == "GET" and path == "/warehouse/return/details":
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
    def _close(row: dict[str, Any]) -> httpx.Response:
        if row["state"] not in ("open", "review"):
            return _refused("Return cannot be closed.", "UNPROCESSABLE_RETURN")
        row["state"] = "closed"
        return simulator.json_response(200, True)


def seed_return(tenant_id: str, *, total: str, currency: str = "USD", outcome: str = "exchange+credit",
                state: str = "open") -> int:
    """Put one return into a simulated Loop shop. Tests and demos only."""
    with simulator._LOCK:
        sim = simulator.state(PROVIDER, tenant_id)
        sim.counters["return"] = sim.counters.get("return", 0) + 1
        return_id = 910_000_000 + sim.counters["return"]
        sim.objects[f"return:{return_id}"] = {
            "id": return_id, "state": state, "order_name": f"#SIM{sim.counters['return']:04d}", "currency": currency,
            "total": total, "outcome": outcome, "type": "standard", "gift_card": None, "exchange_order_name": [],
            "line_items": [{"line_item_id": 1, "sku": "SIM-SKU", "title": "Simulated item", "price": total,
                            "return_reason": "Too small"}], "simulator": True}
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
                done += 1
        return done


simulator.register(PROVIDER, LoopSimulator)
