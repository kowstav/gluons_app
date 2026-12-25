"""Shippo shipments and label purchases.

Shippo's API lives at `https://api.goshippo.com` for test and live mode alike; the token decides the
mode. Tokens start with `shippo_test_` or `shippo_live_` and authenticate as `ShippoToken <token>`,
and a token from the wrong mode is refused before any request. Requests pin `SHIPPO-API-VERSION:
2018-02-08`, the version Shippo's reference documents. Shippo OAuth for platforms is not used yet.

Creating a shipment (R1) asks Shippo for rates and buys nothing. Buying a label for one of those
rates (R3) charges the Shippo account in live mode; test labels are free. Gluons reads the rate first
and refuses if it costs more than the approved amount or is in another currency, and asks for the
label synchronously (`async: false`). A label still queued at readback is reported as pending and
read again, never bought again.

Shippo has no idempotency key, so each write carries a hash of the gateway key in `metadata` (at most
100 characters), and a lookup after a lost response pages through recent shipments or transactions
for that marker. Readback proves the label exists at Shippo, never that it was used or delivered.
The label URL is a signed link to a document with the customer's address, so it is kept out of
receipts; the owner downloads labels in Shippo.

An unused label can be given back (R2). Shippo decides the refund over days, so readback proves the
request was accepted for that label and says separately whether the credit has arrived. A label the
carrier has already scanned is refused before anything is sent.

Real Shippo accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against docs.goshippo.com (authentication, versioning,
shipments, transactions, refunds, filtering and rate limits) and 2026-12-25 (tracking, refunds).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_serializer

from gluons.actions import (
    ActionSpec,
    ConnectorContext,
    ProviderError,
    ProviderResult,
    Readback,
    register_action,
    register_connector,
)
from gluons.core import sha256_hex, utcnow
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI
from gluons.providers.money import to_minor

PROVIDER = "shippo"
SHIPMENT = "shippo.shipment.create"
LABEL = "shippo.label.purchase"
LABEL_REFUND = "shippo.label.refund"
API_VERSION = "2018-02-08"
LOOKUP_PAGES = 3
PAGE_SIZE = 25
_KEY_PREFIX = {"production": "shippo_live_", "sandbox": "shippo_test_", "simulator": simulator.SIM_PREFIX}
_OBJECT_ID = re.compile(r"^[A-Za-z0-9_]{8,64}$")
_PENDING = ("QUEUED", "WAITING")
_LINE = r"^[^\r\n]+$"
ORDER_ID = r"^[A-Za-z0-9:/_.\-]+$"
TRACKING_NUMBER = r"^[A-Za-z0-9-]{3,100}$"


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    token = credentials.get("api_key")
    if not isinstance(token, str) or not token:
        raise ProviderError("auth", "The stored Shippo token is incomplete. Reconnect the account.")
    return {"Authorization": f"ShippoToken {token}"}


SHIPPO = ProviderAPI(PROVIDER, production="https://api.goshippo.com", sandbox="https://api.goshippo.com", headers=_auth,
                     static_headers=(("SHIPPO-API-VERSION", API_VERSION),))


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:32]


def _check_key(ctx: ConnectorContext) -> None:
    token = ctx.credentials().get("api_key")
    if not isinstance(token, str) or not token.startswith(_KEY_PREFIX.get(ctx.environment, "\0")):
        raise ProviderError("auth", "The stored Shippo token does not match this connection's mode. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return SHIPPO.call(ctx, method, path, **kwargs)


def _get(ctx: ConnectorContext, kind: str, object_id: str) -> dict[str, Any] | None:
    if not _OBJECT_ID.fullmatch(object_id):
        raise ProviderError("permanent", "Shippo object identity is invalid.")
    found = _call(ctx, "GET", f"/{kind}/{object_id}", allow_404=True)
    return found if isinstance(found, dict) and found.get("object_id") == object_id else None


def _find(ctx: ConnectorContext, kind: str, marker: str, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Page through recent objects for the metadata marker. Shippo cannot filter on metadata."""
    for page in range(1, LOOKUP_PAGES + 1):
        listing = _call(ctx, "GET", f"/{kind}/", params={"results": PAGE_SIZE, "page": page}) or {}
        rows = [row for row in listing.get("results") or [] if isinstance(row, dict) and row.get("metadata") == marker
                and all(_ref(row.get(name)) == value for name, value in (extra or {}).items())]
        if len(rows) > 1:
            raise ProviderError("ambiguous", "Shippo holds more than one object for this attempt. Reconcile it by hand.")
        if rows:
            return rows[0]
        if not listing.get("next"):
            return None
    raise ProviderError("ambiguous", "Shippo lookup is inconclusive. Reconcile the earlier attempt before retrying.")


def _ref(value: Any) -> Any:
    """A transaction's `rate` may be an id or the rate object."""
    return value.get("object_id") if isinstance(value, dict) else value


def carrier_token(name: Any) -> str | None:
    """A rate names its carrier for people ("DHL Express"); tracking wants the token (`dhl_express`)."""
    token = re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")
    return token if re.fullmatch(r"[a-z][a-z0-9_]{1,39}", token) else None


def label_carrier(ctx: ConnectorContext, transaction: dict[str, Any]) -> str | None:
    rate = transaction.get("rate")
    if not isinstance(rate, dict) or not rate.get("provider"):
        rate = _get(ctx, "rates", str(_ref(rate) or ""))
    return carrier_token((rate or {}).get("provider"))


def read_label(ctx: ConnectorContext, transaction_id: str) -> dict[str, Any] | None:
    return _get(ctx, "transactions", transaction_id)


def read_tracking(ctx: ConnectorContext, carrier: str, tracking_number: str) -> dict[str, Any] | None:
    found = _call(ctx, "GET", f"/tracks/{carrier}/{tracking_number}", allow_404=True)
    if found is None:
        return None
    if not isinstance(found, dict) or found.get("carrier") != carrier or found.get("tracking_number") != tracking_number:
        raise ProviderError("permanent", "Shippo answered with tracking for a different parcel.")
    return found


class _ShippoConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return SHIPPO.client(ctx)


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, pattern=_LINE)
    company: str | None = Field(default=None, max_length=200, pattern=_LINE)
    street1: str = Field(min_length=1, max_length=200, pattern=_LINE)
    street2: str | None = Field(default=None, max_length=200, pattern=_LINE)
    city: str = Field(min_length=1, max_length=100, pattern=_LINE)
    state: str | None = Field(default=None, max_length=100, pattern=_LINE)
    zip: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9 \-]+$")
    country: str = Field(pattern=r"^[A-Z]{2}$")
    phone: str | None = Field(default=None, max_length=40, pattern=r"^[0-9+()\- ]+$")
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Parcel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    length: str = Field(pattern=r"^\d{1,4}(\.\d{1,2})?$")
    width: str = Field(pattern=r"^\d{1,4}(\.\d{1,2})?$")
    height: str = Field(pattern=r"^\d{1,4}(\.\d{1,2})?$")
    distance_unit: str = Field(pattern=r"^(cm|in|ft|m|mm|yd)$")
    weight: str = Field(pattern=r"^\d{1,5}(\.\d{1,3})?$")
    mass_unit: str = Field(pattern=r"^(g|kg|lb|oz)$")


class Shipment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address_from: Address
    address_to: Address
    parcels: list[Parcel] = Field(min_length=1, max_length=10)
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


def _rates(shipment: dict[str, Any]) -> list[dict[str, Any]]:
    rates = []
    for rate in (shipment.get("rates") or [])[:20]:
        if isinstance(rate, dict):
            level = rate.get("servicelevel") or {}
            rates.append({"rate_id": rate.get("object_id"), "provider": rate.get("provider"), "service": level.get("name"),
                          "amount_minor": to_minor(rate.get("amount"), str(rate.get("currency") or "")),
                          "currency": rate.get("currency"), "estimated_days": rate.get("estimated_days")})
    return rates


class ShipmentConnector(_ShippoConnector):
    def prepare(self, ctx: ConnectorContext, payload: Shipment) -> dict:
        _check_key(ctx)
        return {"would_create": "Shippo shipment to fetch rates", "parcels": len(payload.parcels),
                "from_country": payload.address_from.country, "to_country": payload.address_to.country, "charges": False,
                "notice": "A shipment only asks carriers for rates. Buying a label is a separate approval."}

    def execute(self, ctx: ConnectorContext, payload: Shipment, idempotency_key: str) -> ProviderResult:
        marker = _marker(idempotency_key)
        body = {"address_from": payload.address_from.model_dump(exclude_none=True),
                "address_to": payload.address_to.model_dump(exclude_none=True),
                "parcels": [parcel.model_dump() for parcel in payload.parcels], "async": False, "metadata": marker}
        return self._result(_call(ctx, "POST", "/shipments/", json=body) or {}, marker)

    def _result(self, shipment: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _OBJECT_ID.fullmatch(str(shipment.get("object_id", ""))) or shipment.get("metadata") != marker:
            raise ProviderError("ambiguous", "Shippo did not confirm the shipment.")
        receipt = {"gluons_key": marker, "status": shipment.get("status"), "rates": _rates(shipment), "charged": False}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(shipment["object_id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: Shipment, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = _find(ctx, "shipments", marker)
        return self._result(found, marker, recovered=True) if found else None

    def verify(self, ctx: ConnectorContext, payload: Shipment, result: ProviderResult) -> Readback:
        shipment = _get(ctx, "shipments", result.provider_object_id or "")
        if not shipment:
            return Readback(found=False, matches=False, mismatches=("shipment not found",))
        if shipment.get("status") in _PENDING:
            raise ProviderError("retryable", "Shippo is still collecting rates.")
        mismatches = []
        if shipment.get("metadata") != result.receipt.get("gluons_key"):
            mismatches.append("metadata")
        if shipment.get("status") != "SUCCESS":
            mismatches.append("status")
        to = shipment.get("address_to") or {}
        if not isinstance(to, dict) or to.get("country") != payload.address_to.country or to.get("zip") != payload.address_to.zip:
            mismatches.append("address_to")
        if len(shipment.get("parcels") or []) != len(payload.parcels):
            mismatches.append("parcels")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": shipment.get("object_id"), "status": shipment.get("status"), "rates": len(shipment.get("rates") or []),
            "charged": False})


class LabelPurchase(BaseModel):
    """Buy the label for one rate. `max_amount_minor` is the most the owner agreed to pay for it."""

    model_config = ConfigDict(extra="forbid")
    rate_id: str = Field(pattern=r"^[A-Za-z0-9_]{8,64}$")
    max_amount_minor: int = Field(ge=1, le=1_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="ISO 4217, as in the signed policy")
    label_file_type: str = Field(default="PDF_4x6", pattern=r"^(PNG|PNG_2\.3x7\.5|PDF|PDF_2\.3x7\.5|PDF_4x6|PDF_4x8|PDF_A4|PDF_A5|PDF_A6|ZPLII)$")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")
    order_id: str | None = Field(default=None, min_length=1, max_length=200, pattern=ORDER_ID,
                                 description="The store order this parcel is for. Dispatch evidence needs it.")

    @model_serializer(mode="wrap")
    def stable_approval_payload(self, serialize):
        """Leave the order out when unused, so requests approved before it existed keep their hash."""
        payload = serialize(self)
        if payload.get("order_id") is None:
            payload.pop("order_id", None)
        return payload


class LabelConnector(_ShippoConnector):
    def _rate(self, ctx: ConnectorContext, payload: LabelPurchase) -> dict[str, Any]:
        rate = _get(ctx, "rates", payload.rate_id)
        if not rate:
            raise ProviderError("permanent", "Shippo has no such rate on this account.")
        amount = to_minor(rate.get("amount"), str(rate.get("currency") or ""))
        problems = []
        if rate.get("currency") != payload.currency:
            problems.append("currency_mismatch")
        if amount is None:
            problems.append("rate_amount_unreadable")
        elif amount > payload.max_amount_minor:
            problems.append("amount_exceeds_approved")
        level = rate.get("servicelevel") or {}
        return {"provider": rate.get("provider"), "service": level.get("name"), "amount_minor": amount,
                "currency": rate.get("currency"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: LabelPurchase) -> dict:
        return {"would_buy_label_for_rate": payload.rate_id, "rate": self._rate(ctx, payload),
                "test_mode": ctx.environment != "production",
                "notice": "A live label is charged to your Shippo account. An unused label can be refunded within 90 days."}

    def execute(self, ctx: ConnectorContext, payload: LabelPurchase, idempotency_key: str) -> ProviderResult:
        rate = self._rate(ctx, payload)
        if rate["problems"]:
            raise ProviderError("permanent", "Shippo label purchase refused before sending: " + ", ".join(rate["problems"]) + ".")
        marker = _marker(idempotency_key)
        body = {"rate": payload.rate_id, "label_file_type": payload.label_file_type, "async": False, "metadata": marker}
        transaction = _call(ctx, "POST", "/transactions/", json=body) or {}
        if transaction.get("status") == "ERROR":
            raise ProviderError("permanent", "Shippo could not buy the label (status ERROR). Nothing was charged for it.")
        return self._result(transaction, marker, rate["amount_minor"])

    def _result(self, transaction: dict[str, Any], marker: str, amount_minor: int | None, *,
                recovered: bool = False) -> ProviderResult:
        if not _OBJECT_ID.fullmatch(str(transaction.get("object_id", ""))) or transaction.get("metadata") != marker:
            raise ProviderError("ambiguous", "Shippo did not confirm the label purchase.")
        receipt = {"gluons_key": marker, "status": transaction.get("status"), "tracking_number": transaction.get("tracking_number"),
                   "amount_minor": amount_minor}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(transaction["object_id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: LabelPurchase, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        found = _find(ctx, "transactions", marker, {"rate": payload.rate_id})
        return self._result(found, marker, None, recovered=True) if found else None

    def verify(self, ctx: ConnectorContext, payload: LabelPurchase, result: ProviderResult) -> Readback:
        transaction = _get(ctx, "transactions", result.provider_object_id or "")
        if not transaction:
            return Readback(found=False, matches=False, mismatches=("label not found",))
        if transaction.get("status") in _PENDING:
            raise ProviderError("retryable", "Shippo is still creating the label.")
        mismatches = []
        if transaction.get("status") != "SUCCESS":
            mismatches.append("status")
        if _ref(transaction.get("rate")) != payload.rate_id:
            mismatches.append("rate")
        if transaction.get("metadata") != result.receipt.get("gluons_key"):
            mismatches.append("metadata")
        if not str(transaction.get("label_url") or "").startswith("https://"):
            mismatches.append("label")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": transaction.get("object_id"), "status": transaction.get("status"),
            "tracking_number": transaction.get("tracking_number"), "carrier": label_carrier(ctx, transaction),
            "label_available": bool(transaction.get("label_url")),
            "test_mode": ctx.environment != "production", "delivered_verified": False})


class LabelRefund(BaseModel):
    """Give back one unused label, for a cancelled order or a corrected address."""

    model_config = ConfigDict(extra="forbid")
    transaction_id: str = Field(pattern=r"^[A-Za-z0-9_]{8,64}$", description="The label's Shippo transaction")
    tracking_number: str = Field(pattern=TRACKING_NUMBER)
    reason: str = Field(pattern=r"^(order_cancelled|address_corrected|duplicate_label|other)$")


class LabelRefundConnector(_ShippoConnector):
    def _label(self, ctx: ConnectorContext, payload: LabelRefund) -> dict[str, Any]:
        label = read_label(ctx, payload.transaction_id)
        if not label or label.get("tracking_number") != payload.tracking_number:
            raise ProviderError("permanent", "Shippo has no such label with this tracking number on this account.")
        return label

    def _movement(self, ctx: ConnectorContext, payload: LabelRefund, label: dict[str, Any]) -> str:
        carrier = label_carrier(ctx, label)
        track = read_tracking(ctx, carrier, payload.tracking_number) if carrier else None
        return str(((track or {}).get("tracking_status") or {}).get("status") or label.get("tracking_status") or "UNKNOWN")

    def prepare(self, ctx: ConnectorContext, payload: LabelRefund) -> dict:
        label = self._label(ctx, payload)
        return {"would_refund_label": payload.transaction_id, "label_status": label.get("status"),
                "carrier_status": self._movement(ctx, payload, label), "reason": payload.reason,
                "notice": "A refunded label can no longer be used. Shippo may take 14 business days to decide."}

    def execute(self, ctx: ConnectorContext, payload: LabelRefund, idempotency_key: str) -> ProviderResult:
        label = self._label(ctx, payload)
        if label.get("status") != "SUCCESS":
            raise ProviderError("permanent", f"This label cannot be refunded in its current state ({label.get('status')}).")
        if self._movement(ctx, payload, label) not in ("UNKNOWN", "PRE_TRANSIT"):
            raise ProviderError("permanent", "The carrier has already scanned this parcel, so its label cannot be refunded.")
        refund = _call(ctx, "POST", "/refunds/", json={"transaction": payload.transaction_id, "async": False}) or {}
        if refund.get("status") == "ERROR":
            raise ProviderError("permanent", "Shippo refused to refund this label.")
        return self._result(refund, payload)

    def _result(self, refund: dict[str, Any], payload: LabelRefund, *, recovered: bool = False) -> ProviderResult:
        if not _OBJECT_ID.fullmatch(str(refund.get("object_id", ""))) or _ref(refund.get("transaction")) != payload.transaction_id:
            raise ProviderError("ambiguous", "Shippo did not confirm the label refund.")
        receipt = {"status": refund.get("status"), "transaction_id": payload.transaction_id}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(refund["object_id"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: LabelRefund, idempotency_key: str) -> ProviderResult | None:
        """A label has at most one live refund, so the label itself identifies an earlier attempt."""
        for page in range(1, LOOKUP_PAGES + 1):
            listing = _call(ctx, "GET", "/refunds/", params={"results": PAGE_SIZE, "page": page}) or {}
            for row in listing.get("results") or []:
                if isinstance(row, dict) and _ref(row.get("transaction")) == payload.transaction_id and row.get("status") != "ERROR":
                    return self._result(row, payload, recovered=True)
            if not listing.get("next"):
                return None
        raise ProviderError("ambiguous", "Shippo refund lookup is inconclusive. Reconcile the earlier attempt before retrying.")

    def verify(self, ctx: ConnectorContext, payload: LabelRefund, result: ProviderResult) -> Readback:
        refund = _get(ctx, "refunds", result.provider_object_id or "")
        if not refund:
            return Readback(found=False, matches=False, mismatches=("refund not found",))
        mismatches = []
        if _ref(refund.get("transaction")) != payload.transaction_id:
            mismatches.append("transaction")
        if refund.get("status") not in ("QUEUED", "PENDING", "SUCCESS"):
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "id": refund.get("object_id"), "status": refund.get("status"), "transaction_id": payload.transaction_id,
            "label_withdrawn": not mismatches, "credit_confirmed": refund.get("status") == "SUCCESS",
            "test_mode": ctx.environment != "production"})


register_action(ActionSpec(
    name=SHIPMENT, permission="draft", risk_tier="R1", capability="shipping", input_model=Shipment,
    description="Create a Shippo shipment to get carrier rates, without buying a label",
    irreversible=False, resources=lambda payload: {"reference": payload.reference, "to_country": payload.address_to.country}))
register_connector(PROVIDER, SHIPMENT, ShipmentConnector())
register_action(ActionSpec(
    name=LABEL, permission="purchase", risk_tier="R3", capability="shipping", input_model=LabelPurchase,
    description="Buy one Shippo shipping label for a chosen rate, up to an approved amount",
    irreversible=False, resources=lambda payload: {"rate": payload.rate_id, "reference": payload.reference},
    amount_minor=lambda payload: payload.max_amount_minor))
register_connector(PROVIDER, LABEL, LabelConnector())
register_action(ActionSpec(
    name=LABEL_REFUND, permission="refund", risk_tier="R2", capability="shipping", input_model=LabelRefund,
    description="Give back one unused Shippo label so its cost can be credited",
    irreversible=True, resources=lambda payload: {"transaction": payload.transaction_id}))
register_connector(PROVIDER, LABEL_REFUND, LabelRefundConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Shippo's object shapes (`object_id`, string
# amounts, `results`/`next` pages, transaction statuses), requires the `ShippoToken` scheme, accepts
# only the pinned API version, and quotes two fictional carriers from parcel weight. A rate can be
# bought once. Tracking starts at PRE_TRANSIT when a label exists, `simulate_scan` plays the carrier,
# and a refund is refused once the carrier has scanned. Codes Shippo does not document start with `simulator_`. Ids carry `sim`, carriers
# are named `Simulated …`, and labels point at a reserved `.invalid` host.
# ---------------------------------------------------------------------------------------------

SIM_LABEL_HOST = "https://simulator.gluons.invalid/shippo/labels/"
SIM_CARRIER = "Simulated Carrier"
SIM_SERVICES = (("simground", "Simulated Ground", "4.25", 5), ("simexpress", "Simulated Express", "11.80", 2))


def _error(status: int, code: str) -> httpx.Response:
    return simulator.json_response(status, {"detail": code, "error": {"code": code}})


class ShippoSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.headers.get("authorization", "").startswith("ShippoToken "):
            return simulator.json_response(401, {"detail": "Authentication credentials were not provided."})
        version = request.headers.get("shippo-api-version")
        if version is not None and version != API_VERSION:
            return _error(400, "simulator_unknown_api_version")
        path, method = request.url.path.rstrip("/"), request.method
        if method == "POST" and path == "/shipments":
            return self._shipment(simulator.body(request), state)
        if method == "POST" and path == "/transactions":
            return self._transaction(simulator.body(request), state)
        if method == "POST" and path == "/refunds":
            return self._refund(simulator.body(request), state)
        if method != "GET":
            return _error(405, "simulator_method_not_allowed")
        tracked = re.fullmatch(r"/tracks/([a-z0-9_]+)/([A-Za-z0-9-]+)", path)
        if tracked:
            row = state.objects.get(f"tracks:{tracked.group(2)}")
            if row is None or row["carrier"] != tracked.group(1):
                return simulator.json_response(404, {"detail": "Not found."})
            return simulator.json_response(200, row)
        match = re.fullmatch(r"/(shipments|rates|transactions|refunds)(?:/([A-Za-z0-9_]+))?", path)
        if not match:
            return _error(404, "simulator_not_found")
        kind, object_id = match.group(1), match.group(2)
        if object_id:
            row = state.objects.get(f"{kind}:{object_id}")
            return simulator.json_response(200, row) if row else simulator.json_response(404, {"detail": "Not found."})
        return self._list(kind, request.url.params, state)

    def _shipment(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        metadata = body.get("metadata", "")
        if not isinstance(metadata, str) or len(metadata) > 100:
            return _error(400, "simulator_metadata_too_long")
        to, origin, parcels = body.get("address_to"), body.get("address_from"), body.get("parcels")
        if not isinstance(to, dict) or not isinstance(origin, dict) or not to.get("country") or not origin.get("country"):
            return _error(400, "simulator_address_required")
        if not isinstance(parcels, list) or not parcels or any(not isinstance(p, dict) or not p.get("weight") for p in parcels):
            return _error(400, "simulator_parcel_required")
        shipment_id = state.next_id("shp")
        weight_units = sum(float(p["weight"]) for p in parcels)
        rates = []
        for token, name, base, days in SIM_SERVICES:
            rate_id = state.next_id("rate")
            amount = f"{float(base) + round(weight_units, 2):.2f}"
            rate = {"object_id": rate_id, "shipment": shipment_id, "amount": amount, "currency": "USD", "provider": SIM_CARRIER,
                    "servicelevel": {"token": token, "name": name}, "estimated_days": days, "object_owner": "simulator"}
            state.objects[f"rates:{rate_id}"] = rate
            rates.append(rate)
        shipment = {"object_id": shipment_id, "status": "SUCCESS", "address_from": origin, "address_to": to, "parcels": parcels,
                    "rates": rates, "metadata": metadata, "object_created": len(state.objects), "simulator": True}
        state.objects[f"shipments:{shipment_id}"] = shipment
        return simulator.json_response(201, shipment)

    def _transaction(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        rate = state.objects.get(f"rates:{body.get('rate')}")
        metadata = body.get("metadata", "")
        if not isinstance(metadata, str) or len(metadata) > 100:
            return _error(400, "simulator_metadata_too_long")
        if rate is None:
            return _error(400, "simulator_rate_not_found")
        if any(row.get("rate") == rate["object_id"] and row["status"] == "SUCCESS"
               for key, row in state.objects.items() if key.startswith("transactions:")):
            return _error(400, "simulator_rate_already_purchased")
        transaction_id = state.next_id("txn")
        transaction = {"object_id": transaction_id, "status": "SUCCESS", "rate": rate["object_id"], "metadata": metadata,
                       "tracking_number": f"SIM{state.counters['txn']:012d}", "label_url": f"{SIM_LABEL_HOST}{transaction_id}.pdf",
                       "label_file_type": body.get("label_file_type", "PDF_4x6"), "messages": [], "object_created": len(state.objects),
                       "simulator": True}
        if body.get("async", True) is not False:
            transaction.update(status="QUEUED", tracking_number=None, label_url=None)
        state.objects[f"transactions:{transaction_id}"] = transaction
        if transaction["tracking_number"]:
            _open_track(state, transaction)
        return simulator.json_response(201, transaction)

    @staticmethod
    def _refund(body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        label = state.objects.get(f"transactions:{body.get('transaction')}")
        if label is None or label["status"] != "SUCCESS":
            return _error(400, "simulator_label_not_refundable")
        track = state.objects.get(f"tracks:{label['tracking_number']}") or {}
        used = (track.get("tracking_status") or {}).get("status") not in (None, "PRE_TRANSIT", "UNKNOWN")
        refund_id = state.next_id("rfd")
        refund = {"object_id": refund_id, "transaction": label["object_id"], "status": "ERROR" if used else "PENDING", "test": True,
                  "object_created": len(state.objects), "simulator": True}
        state.objects[f"refunds:{refund_id}"] = refund
        if not used:
            label["status"] = "REFUNDPENDING"
        return simulator.json_response(201, refund)

    @staticmethod
    def _list(kind: str, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        results, page = int(params.get("results", 25)), int(params.get("page", 1))
        if not 1 <= results <= 200 or page < 1:
            return _error(400, "simulator_bad_page")
        rows = sorted((row for key, row in state.objects.items() if key.startswith(f"{kind}:")),
                      key=lambda row: row.get("object_created", 0), reverse=True)
        chunk = rows[(page - 1) * results: page * results]
        more = len(rows) > page * results
        return simulator.json_response(200, {"next": f"?page={page + 1}" if more else None,
                                             "previous": f"?page={page - 1}" if page > 1 else None, "results": chunk})


def finish_queued_labels(tenant_id: str) -> int:
    """Play Shippo finishing labels bought asynchronously. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        done = 0
        for key, row in state.objects.items():
            if key.startswith("transactions:") and row["status"] in _PENDING:
                number = int(row["object_id"].rsplit("sim", 1)[-1])
                row.update(status="SUCCESS", tracking_number=f"SIM{number:012d}", label_url=f"{SIM_LABEL_HOST}{row['object_id']}.pdf")
                done += 1
        for row in [row for key, row in state.objects.items() if key.startswith("transactions:") and row["status"] == "SUCCESS"]:
            _open_track(state, row)
        return done


def _open_track(state: simulator.SimState, transaction: dict[str, Any]) -> None:
    key = f"tracks:{transaction['tracking_number']}"
    if key in state.objects:
        return
    state.objects[key] = {
        "carrier": carrier_token(SIM_CARRIER), "tracking_number": transaction["tracking_number"], "messages": [], "test": True,
        "transaction": transaction["object_id"], "simulator": True, "tracking_status": None, "tracking_history": []}
    _add_scan(state, state.objects[key], "PRE_TRANSIT", "information_received", utcnow(), None)


def _add_scan(state: simulator.SimState, track: dict[str, Any], status: str, substatus: str | None, at: datetime,
              event_id: str | None) -> None:
    if event_id and any(row["object_id"] == event_id for row in track["tracking_history"]):
        return  # Carriers resend scans. The provider keeps one.
    event = {"object_id": event_id or state.next_id("scan"), "status": status, "status_date": at.isoformat(),
             "status_details": "Simulated carrier scan.",
             "substatus": {"code": substatus, "text": substatus, "action_required": False} if substatus else None}
    track["tracking_history"] = sorted([*track["tracking_history"], event], key=lambda row: row["status_date"])
    track["tracking_status"] = track["tracking_history"][-1]


def simulate_scan(tenant_id: str, tracking_number: str, status: str, *, substatus: str | None = None,
                  at: datetime | None = None, event_id: str | None = None) -> None:
    """Play the carrier scanning a simulated parcel. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        _add_scan(state, state.objects[f"tracks:{tracking_number}"], status, substatus, at or utcnow(), event_id)


simulator.register(PROVIDER, ShippoSimulator)
