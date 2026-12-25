"""Amazon listing stock in the offline simulator: set one SKU's merchant-fulfilled quantity.

Release 1 keeps Amazon simulated. Gluons does not connect to Amazon seller accounts, so this
connector refuses every environment but `simulator` before any request, and its host is a reserved
`.invalid` name. Requests and responses follow Amazon's Listings Items API 2021-08-01, so the
simulator exercises the same quantity-only rules a live connector would need.

The write is one JSON Patch `merge` on `/attributes/fulfillment_availability` for the `DEFAULT`
(merchant-fulfilled) channel. Merge changes only the quantity and keeps restock dates and lead times;
no other attribute is ever sent. A listing that Amazon fulfils has no `DEFAULT` entry and is refused,
because Amazon counts that stock itself. The owner approves a change from the quantity they saw, so a
listing whose quantity moved since is refused before sending.

Amazon answers `ACCEPTED` when it takes a submission for processing, not when the listing changes,
so readback stays pending until the listing shows the new quantity, and fails if anything besides
that quantity changed. Setting a quantity is safe to repeat, so after a lost response the change is
sent again unless the listing already shows the target. Safety buffers and the stock-out pause are
decided by the marketplace skill from server-side configuration; to this connector a pause is
quantity 0.

Facts checked 2026-12-11 against developer-docs.amazon.com (Listings Items API v2021-08-01 use case
guide, merge a listing, getListingsItem and patchListingsItem references, Listings Items rate limits).
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, unquote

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
from gluons.core import sha256_hex
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "amazon_sp_api"
SET_QUANTITY = "amazon_sp_api.listing.set_quantity"
API_VERSION = "2021-08-01"
SIMULATOR_HOST = "https://amazon-simulator.gluons.invalid"
SIMULATOR_SELLER = "ASIMSELLER0001"
MERCHANT_CHANNEL = "DEFAULT"
READ_PARTS = "summaries,attributes,fulfillmentAvailability,issues"
AMAZON = ProviderAPI(PROVIDER, production=SIMULATOR_HOST, sandbox=None)


def _ensure_simulator(ctx: ConnectorContext) -> None:
    if ctx.environment != "simulator":
        raise ProviderError("permanent", "Amazon runs only in the offline simulator in this release. "
                                         "Gluons does not connect to Amazon seller accounts.")
    key = ctx.credentials().get("api_key")
    if not isinstance(key, str) or not key.startswith(simulator.SIM_PREFIX):
        raise ProviderError("auth", "The stored Amazon simulator credential is incomplete. Reconnect the simulator.")


def _path(sku: str) -> str:
    return f"/listings/{API_VERSION}/items/{SIMULATOR_SELLER}/{quote(sku, safe='')}"


class SetListingQuantity(BaseModel):
    """One merchant-fulfilled quantity on one SKU in one marketplace."""

    model_config = ConfigDict(extra="forbid")
    sku: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,39}$")
    marketplace_id: str = Field(pattern=r"^[A-Z0-9]{10,14}$", description="Such as ATVPDKIKX0DER for amazon.com")
    quantity: int = Field(ge=0, le=99_999, description="0 pauses the listing")
    expected_quantity: int = Field(ge=0, le=99_999, description="The quantity the owner saw when approving")

    @property
    def object_id(self) -> str:
        return f"{self.marketplace_id}:{self.sku}"


def _read(ctx: ConnectorContext, payload: SetListingQuantity) -> dict[str, Any] | None:
    _ensure_simulator(ctx)
    item = AMAZON.call(ctx, "GET", _path(payload.sku), params={"marketplaceIds": payload.marketplace_id,
                                                                "includedData": READ_PARTS}, allow_404=True)
    if item is not None and (not isinstance(item, dict) or item.get("sku") != payload.sku):
        raise ProviderError("permanent", "Amazon returned a different listing.")
    return item


def _merchant_quantity(item: dict[str, Any]) -> int | None:
    rows = [row for row in item.get("fulfillmentAvailability") or []
            if isinstance(row, dict) and row.get("fulfillmentChannelCode") == MERCHANT_CHANNEL]
    quantity = rows[0].get("quantity") if len(rows) == 1 else None
    return quantity if isinstance(quantity, int) and not isinstance(quantity, bool) else None


def _summary(item: dict[str, Any], marketplace_id: str) -> dict[str, Any] | None:
    return next((row for row in item.get("summaries") or []
                 if isinstance(row, dict) and row.get("marketplaceId") == marketplace_id), None)


def _fingerprint(item: dict[str, Any]) -> str:
    """Every attribute except the merchant quantity, so readback can prove nothing else moved."""
    attributes = json.loads(json.dumps(item.get("attributes") or {}))
    kept = []
    for entry in attributes.pop("fulfillment_availability", None) or []:
        if isinstance(entry, dict) and entry.get("fulfillment_channel_code") == MERCHANT_CHANNEL:
            entry = {key: value for key, value in entry.items() if key != "quantity"}
        kept.append(entry)
    return sha256_hex(json.dumps({"attributes": attributes, "fulfillment_availability": kept}, sort_keys=True))[:32]


class SetListingQuantityConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return AMAZON.client(ctx)

    def _check(self, ctx: ConnectorContext, payload: SetListingQuantity) -> dict[str, Any]:
        item = _read(ctx, payload)
        if not item:
            raise ProviderError("permanent", "Amazon has no listing with this SKU in this marketplace.")
        summary, current = _summary(item, payload.marketplace_id), _merchant_quantity(item)
        problems = []
        if summary is None:
            problems.append("not_listed_in_marketplace")
        if current is None:
            problems.append("not_merchant_fulfilled")
        elif current != payload.expected_quantity:
            problems.append("quantity_changed")
        return {"sku": payload.sku, "marketplace_id": payload.marketplace_id, "product_type": (summary or {}).get("productType"),
                "listing_status": (summary or {}).get("status"), "current_quantity": current,
                "open_issues": len(item.get("issues") or []), "others_fingerprint": _fingerprint(item), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: SetListingQuantity) -> dict:
        check = self._check(ctx, payload)
        return {"would_set_quantity": payload.quantity, "listing": {key: value for key, value in check.items()
                                                                    if key != "others_fingerprint"},
                "sends": "fulfillment_availability merge for the DEFAULT channel only", "environment": "simulator",
                "notice": "Amazon runs only in the offline simulator in this release. No Amazon account is touched."}

    def execute(self, ctx: ConnectorContext, payload: SetListingQuantity, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Amazon quantity change refused before sending: " + ", ".join(check["problems"]) + ".")
        receipt = {"from_quantity": check["current_quantity"], "others_fingerprint": check["others_fingerprint"]}
        if check["current_quantity"] == payload.quantity:
            return ProviderResult(payload.object_id, {**receipt, "sent": False, "unchanged": True})
        body = {"productType": check["product_type"], "patches": [{
            "op": "merge", "path": "/attributes/fulfillment_availability",
            "value": [{"fulfillment_channel_code": MERCHANT_CHANNEL, "quantity": payload.quantity}]}]}
        reply = AMAZON.call(ctx, "PATCH", _path(payload.sku), json=body,
                            params={"marketplaceIds": payload.marketplace_id, "includedData": "issues"}) or {}
        issues = [row for row in reply.get("issues") or [] if isinstance(row, dict)]
        if reply.get("status") == "INVALID":
            codes = sorted({str(row.get("code")) for row in issues if row.get("severity") == "ERROR"})
            raise ProviderError("permanent", "Amazon refused the change: " + (", ".join(codes) or "invalid submission") + ".")
        submission = reply.get("submissionId")
        if reply.get("status") != "ACCEPTED" or reply.get("sku") != payload.sku or not isinstance(submission, str):
            raise ProviderError("ambiguous", "Amazon did not confirm the submission.")
        return ProviderResult(payload.object_id, {**receipt, "sent": True, "submission_id": submission,
                                                  "warnings": sorted({str(row.get("code")) for row in issues})})

    def lookup(self, ctx: ConnectorContext, payload: SetListingQuantity, idempotency_key: str) -> ProviderResult | None:
        item = _read(ctx, payload)
        current = _merchant_quantity(item) if item else None
        if item and current == payload.quantity:
            return ProviderResult(payload.object_id, {"from_quantity": payload.expected_quantity, "sent": True,
                                                      "others_fingerprint": _fingerprint(item), "recovered_by_lookup": True})
        if current == payload.expected_quantity:
            return None  # Not applied yet, or still processing; setting the same quantity again is harmless.
        raise ProviderError("ambiguous", "The listing quantity changed in another way. Check it before trying again.")

    def verify(self, ctx: ConnectorContext, payload: SetListingQuantity, result: ProviderResult) -> Readback:
        item = _read(ctx, payload)
        if not item:
            return Readback(found=False, matches=False, mismatches=("listing not found",))
        current = _merchant_quantity(item)
        if result.receipt.get("sent") and current != payload.quantity and current == result.receipt.get("from_quantity"):
            raise ProviderError("retryable", "Amazon accepted the change but has not applied it yet.")
        mismatches = []
        if current != payload.quantity:
            mismatches.append("quantity")
        if _fingerprint(item) != result.receipt.get("others_fingerprint"):
            mismatches.append("other_fields_changed")
        summary = _summary(item, payload.marketplace_id) or {}
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "sku": payload.sku, "marketplace_id": payload.marketplace_id, "quantity": current, "status": summary.get("status"),
            "submission_id": result.receipt.get("submission_id"), "environment": "simulator"})


register_action(ActionSpec(
    name=SET_QUANTITY, permission="update_inventory", risk_tier="R2", capability="inventory", input_model=SetListingQuantity,
    description="Set one Amazon SKU's merchant-fulfilled quantity in the offline simulator, quantity only",
    irreversible=False, resources=lambda payload: {"sku": payload.sku, "marketplace": payload.marketplace_id}))
register_connector(PROVIDER, SET_QUANTITY, SetListingQuantityConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers getListingsItem and patchListingsItem with Amazon's shapes: the
# `includedData` parts, `errors[]` for HTTP errors, and `ACCEPTED`, `INVALID` or `VALID` with
# `issues[]` for a submission. It allows only top-level attribute paths, allows `merge` only on
# `fulfillment_availability` and `purchasable_offer`, and requires the channel code in a merge. A
# listing can apply an accepted submission only after a number of reads, as Amazon processes
# submissions after accepting them. Issue codes it invents start with `SIMULATOR_`. Every
# submission id carries `sim`, and its seller id is not an Amazon seller.
# ---------------------------------------------------------------------------------------------

_MERGEABLE = ("fulfillment_availability", "purchasable_offer")


def _errors(status: int, code: str) -> httpx.Response:
    return simulator.json_response(status, {"errors": [{"code": code, "message": f"Simulated {code}.", "details": ""}]})


def _invalid(sku: str, code: str, attribute: str | None = None) -> httpx.Response:
    issue: dict[str, Any] = {"code": code, "message": f"Simulated issue {code}.", "severity": "ERROR",
                             "categories": ["INVALID_ATTRIBUTE"]}
    if attribute:
        issue["attributeNames"] = [attribute]
    return simulator.json_response(200, {"sku": sku, "status": "INVALID", "submissionId": "", "issues": [issue]})


def _stamp(state: simulator.SimState) -> str:
    state.counters["clock"] = state.counters.get("clock", 0) + 1
    return f"2026-12-11T03:{state.counters['clock'] // 60 % 60:02d}:{state.counters['clock'] % 60:02d}Z"


def _apply(listing: dict[str, Any], patches: list[dict[str, Any]], stamp: str) -> None:
    attributes = listing["attributes"]
    for patch in patches:
        name = patch["path"].split("/")[2]
        if patch["op"] == "delete":
            attributes.pop(name, None)
        elif patch["op"] in ("add", "replace"):
            attributes[name] = json.loads(json.dumps(patch["value"]))
        else:
            selector = "fulfillment_channel_code" if name == "fulfillment_availability" else "audience"
            entries = attributes.setdefault(name, [])
            for value in patch["value"]:
                entry = next((row for row in entries if row.get(selector) == value.get(selector)), None)
                if entry is None:
                    entries.append({key: item for key, item in value.items() if item is not None})
                    continue
                for key, item in value.items():
                    if item is None:
                        entry.pop(key, None)
                    else:
                        entry[key] = item
    merchant = sum(row.get("quantity", 0) for row in attributes.get("fulfillment_availability") or []
                   if row.get("fulfillment_channel_code") == MERCHANT_CHANNEL)
    for summary in listing["summaries"].values():
        summary["lastUpdatedDate"] = stamp
        if listing["merchant_fulfilled"]:
            summary["status"] = ["BUYABLE", "DISCOVERABLE"] if merchant > 0 else ["DISCOVERABLE"]


class AmazonListingsSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        match = re.fullmatch(rf"/listings/{API_VERSION}/items/([A-Za-z0-9]+)/([^/]+)", request.url.path)
        if match is None:
            return _errors(404, "NotFound")
        if match.group(1) != SIMULATOR_SELLER:
            return _errors(403, "Unauthorized")
        sku = unquote(match.group(2))
        marketplaces = [value for value in (request.url.params.get("marketplaceIds") or "").split(",") if value]
        if len(marketplaces) != 1:
            return _errors(400, "InvalidInput")
        listing = state.objects.get(f"lst:{sku}")
        if listing is None or marketplaces[0] not in listing["summaries"]:
            return _errors(404, "NotFound")
        if request.method == "GET":
            return self._get(listing, marketplaces[0], request.url.params, state)
        if request.method == "PATCH":
            return self._patch(listing, request.url.params, simulator.body(request), state)
        return _errors(400, "InvalidInput")

    @staticmethod
    def _get(listing: dict[str, Any], marketplace: str, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        for submission in list(listing["pending"]):
            if submission["reads_left"] <= 0:
                _apply(listing, submission["patches"], _stamp(state))
                listing["pending"].remove(submission)
            else:
                submission["reads_left"] -= 1
        parts = set((params.get("includedData") or "summaries").split(","))
        item: dict[str, Any] = {"sku": listing["sku"]}
        if "summaries" in parts:
            item["summaries"] = [listing["summaries"][marketplace]]
        if "attributes" in parts:
            item["attributes"] = json.loads(json.dumps(listing["attributes"]))
        if "fulfillmentAvailability" in parts:
            item["fulfillmentAvailability"] = [
                {"fulfillmentChannelCode": row["fulfillment_channel_code"], "quantity": row.get("quantity", 0)}
                for row in listing["attributes"].get("fulfillment_availability") or []]
        if "issues" in parts:
            item["issues"] = []
        return simulator.json_response(200, item)

    @staticmethod
    def _patch(listing: dict[str, Any], params: httpx.QueryParams, body: dict[str, Any],
               state: simulator.SimState) -> httpx.Response:
        sku, patches = listing["sku"], body.get("patches")
        if not isinstance(body.get("productType"), str) or not isinstance(patches, list) or not patches:
            return _errors(400, "InvalidInput")
        if body["productType"] != listing["productType"]:
            return _invalid(sku, "SIMULATOR_PRODUCT_TYPE_MISMATCH")
        for patch in patches:
            path = patch.get("path") if isinstance(patch, dict) else None
            if not isinstance(path, str) or patch.get("op") not in ("add", "replace", "merge", "delete"):
                return _errors(400, "InvalidInput")
            name = path[len("/attributes/"):] if path.startswith("/attributes/") else ""
            if not re.fullmatch(r"[a-z_]+", name):
                return _invalid(sku, "SIMULATOR_NESTED_PATH", name or None)
            if patch["op"] != "delete" and not isinstance(patch.get("value"), list):
                return _errors(400, "InvalidInput")
            if patch["op"] == "merge":
                if name not in _MERGEABLE:
                    return _invalid(sku, "SIMULATOR_MERGE_UNSUPPORTED", name)
                selector = "fulfillment_channel_code" if name == "fulfillment_availability" else "audience"
                if any(not isinstance(value, dict) or not value.get(selector) for value in patch["value"]):
                    return _invalid(sku, "SIMULATOR_SELECTOR_REQUIRED", name)
                if name == "fulfillment_availability" and any(
                        not isinstance(value.get("quantity", 0), int) or value.get("quantity", 0) < 0 for value in patch["value"]):
                    return _invalid(sku, "SIMULATOR_QUANTITY_INVALID", name)
        if params.get("mode") == "VALIDATION_PREVIEW":
            return simulator.json_response(200, {"sku": sku, "status": "VALID", "submissionId": "", "issues": []})
        submission_id = state.next_id("submission")
        if listing["lag_reads"] <= 0:
            _apply(listing, patches, _stamp(state))
        else:
            listing["pending"].append({"id": submission_id, "patches": json.loads(json.dumps(patches)),
                                       "reads_left": listing["lag_reads"]})
        return simulator.json_response(200, {"sku": sku, "status": "ACCEPTED", "submissionId": submission_id, "issues": []})


def seed_listing(tenant_id: str, sku: str, *, quantity: int = 10, marketplace_id: str = "ATVPDKIKX0DER",
                 merchant_fulfilled: bool = True, lag_reads: int = 0, product_type: str = "PRODUCT") -> str:
    """Add one listing to the simulated seller. `lag_reads` delays applying accepted changes. Tests and demos only."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        state.counters["asin"] = state.counters.get("asin", 0) + 1
        stamp = _stamp(state)
        channel = MERCHANT_CHANNEL if merchant_fulfilled else "AMAZON_NA"
        availability: dict[str, Any] = {"fulfillment_channel_code": channel, "quantity": quantity}
        if merchant_fulfilled:
            availability["lead_time_to_ship_max_days"] = 2
        state.objects[f"lst:{sku}"] = {
            "sku": sku, "productType": product_type, "merchant_fulfilled": merchant_fulfilled, "lag_reads": lag_reads,
            "pending": [],
            "summaries": {marketplace_id: {
                "marketplaceId": marketplace_id, "asin": f"B0SIM{state.counters['asin']:05d}", "productType": product_type,
                "conditionType": "new_new", "status": ["BUYABLE", "DISCOVERABLE"] if quantity > 0 else ["DISCOVERABLE"],
                "itemName": f"Simulated item {sku}", "createdDate": stamp, "lastUpdatedDate": stamp}},
            "attributes": {
                "item_name": [{"value": f"Simulated item {sku}", "marketplace_id": marketplace_id}],
                "fulfillment_availability": [availability],
                "purchasable_offer": [{"marketplace_id": marketplace_id, "currency": "USD", "audience": "ALL",
                                       "our_price": [{"schedule": [{"value_with_tax": 24.99}]}]}]}}
        return sku


def listing(tenant_id: str, sku: str) -> dict[str, Any]:
    """Read a simulated listing as stored. Tests only."""
    with simulator._LOCK:
        return json.loads(json.dumps(simulator.state(PROVIDER, tenant_id).objects[f"lst:{sku}"]))


def edit_listing(tenant_id: str, sku: str, **attributes: Any) -> None:
    """Play a seller editing other listing attributes in Seller Central. Tests only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"lst:{sku}"]["attributes"].update(json.loads(json.dumps(attributes)))


def sell(tenant_id: str, sku: str, units: int = 1) -> None:
    """Play a customer order that lowers the merchant quantity. Tests only."""
    with simulator._LOCK:
        entries = simulator.state(PROVIDER, tenant_id).objects[f"lst:{sku}"]["attributes"]["fulfillment_availability"]
        for entry in entries:
            if entry["fulfillment_channel_code"] == MERCHANT_CHANNEL:
                entry["quantity"] = max(entry["quantity"] - units, 0)


simulator.register(PROVIDER, AmazonListingsSimulator)
