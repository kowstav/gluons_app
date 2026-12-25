"""Cal.com bookings: book an approved slot on one event type, move one booking, or cancel one.

Cal.com API v2 needs a `cal-api-version` header per endpoint; a missing or unknown value silently
falls back to an older contract, so every call names the version its shapes were checked against.
API keys name their mode (`cal_live_` for live, other `cal_` keys for test mode). An OAuth token has
no test mode, so it is accepted only on a production connection.

Cal.com has no idempotency key. A booking carries a hash of the gateway key in its `metadata`, so a
lookup after a lost response lists that event type's bookings around the approved start and finds
the earlier attempt without booking again. The lookup never puts the attendee's email in a URL.

A booking emails the attendee and holds a host's time; it is not a payment or a confirmed meeting.
Readback reports `pending` when the event type needs the host to confirm.

Rescheduling makes a new booking with a new uid and cancels the old one, which then points at the
new one. Only accepted and pending bookings move, and Gluons also refuses when the booking no longer
starts at the time the owner saw, so an approval cannot move a booking someone else already moved.
A lookup after a lost response follows the old booking to its replacement instead of moving again.

Real Cal.com accounts cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against cal.com/docs/api-reference/v2 (introduction,
create, get, list, reschedule and cancel booking, get event type).
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
from gluons.core import sha256_hex, utcnow
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "calcom"
BOOK = "calcom.booking.create"
CANCEL = "calcom.booking.cancel"
RESCHEDULE = "calcom.booking.reschedule"
BOOKINGS_VERSION = "2026-02-25"  # create, get, reschedule and cancel booking
LIST_VERSION = "2026-05-01"  # list bookings
EVENT_TYPES_VERSION = "2026-06-12"  # get event type
CALCOM = ProviderAPI(PROVIDER, production="https://api.cal.com", sandbox="https://api.cal.com")
LOOKUP_PAGES = 3
_UID = re.compile(r"^[A-Za-z0-9_\-]{6,100}$")
_ACTIVE = ("accepted", "pending")


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:40]


def _check_key(ctx: ConnectorContext) -> None:
    credentials = ctx.credentials()
    oauth, key = credentials.get("access_token"), credentials.get("api_key")
    if ctx.environment == "simulator":
        fits = isinstance(key, str) and key.startswith(simulator.SIM_PREFIX)
    elif isinstance(oauth, str) and oauth:
        fits = ctx.environment == "production" and not oauth.startswith(simulator.SIM_PREFIX)
    elif isinstance(key, str):
        live = key.startswith("cal_live_")
        fits = key.startswith("cal_") and (live if ctx.environment == "production" else not live)
    else:
        fits = False
    if not fits:
        raise ProviderError("auth", "The stored Cal.com credential does not match this connection's mode. Reconnect the account.")


def _call(ctx: ConnectorContext, method: str, path: str, version: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return CALCOM.call(ctx, method, path, headers={"cal-api-version": version}, **kwargs)


def _booking_data(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, dict) or body.get("status") != "success":
        return None
    data = body.get("data")
    return data if isinstance(data, dict) else None


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_booking(ctx: ConnectorContext, uid: str) -> dict[str, Any] | None:
    if not _UID.fullmatch(uid):
        raise ProviderError("permanent", "Cal.com booking identity is invalid.")
    return _booking_data(_call(ctx, "GET", f"/v2/bookings/{uid}", BOOKINGS_VERSION, allow_404=True))


class _CalcomConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return CALCOM.client(ctx)


class Booking(BaseModel):
    """One approved slot for one attendee on one event type."""

    model_config = ConfigDict(extra="forbid")
    event_type_id: int = Field(ge=1, le=2**31 - 1)
    start: str = Field(description="Start time with an offset, stored as UTC, on a whole minute")
    attendee_name: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    attendee_email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    attendee_time_zone: str = Field(min_length=1, max_length=64)
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")

    @field_validator("start")
    @classmethod
    def utc_minute(cls, value: str) -> str:
        moment = _parse(value)
        if moment is None or moment.second or moment.microsecond:
            raise ValueError("Give the start as an ISO 8601 time with an offset, on a whole minute.")
        return _iso(moment)

    @field_validator("attendee_time_zone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA time zone such as Asia/Kolkata.") from exc
        return value


class BookingConnector(_CalcomConnector):
    def prepare(self, ctx: ConnectorContext, payload: Booking) -> dict:
        event = (_call(ctx, "GET", f"/v2/event-types/{payload.event_type_id}", EVENT_TYPES_VERSION, allow_404=True) or {})
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict):
            raise ProviderError("permanent", "Cal.com has no such event type on this account.")
        return {"would_book": {"event_type": data.get("title"), "length_minutes": data.get("lengthInMinutes"),
                               "start_utc": payload.start, "attendee_time_zone": payload.attendee_time_zone},
                "reference": payload.reference,
                "notice": "Cal.com emails the attendee and holds the host's time. A booking is not a payment."}

    def execute(self, ctx: ConnectorContext, payload: Booking, idempotency_key: str) -> ProviderResult:
        if (_parse(payload.start) or utcnow()) <= utcnow():
            raise ProviderError("permanent", "That slot has already started. Choose a future time.")
        marker = _marker(idempotency_key)
        body = {"start": payload.start, "eventTypeId": payload.event_type_id,
                "attendee": {"name": payload.attendee_name, "email": payload.attendee_email, "timeZone": payload.attendee_time_zone},
                "metadata": {"gluons_key": marker, "gluons_reference": payload.reference}}
        response = _call(ctx, "POST", "/v2/bookings", BOOKINGS_VERSION, json=body)
        if isinstance(response, dict) and isinstance(response.get("data"), list):
            raise ProviderError("ambiguous", "Cal.com created several bookings for a recurring event type. Reconcile them by hand.")
        return self._result(_booking_data(response) or {}, marker)

    def _result(self, booking: dict[str, Any], marker: str, *, recovered: bool = False) -> ProviderResult:
        if not _UID.fullmatch(str(booking.get("uid", ""))):
            raise ProviderError("ambiguous", "Cal.com did not confirm a booking.")
        receipt = {"gluons_key": marker, "status": booking.get("status"), "start": booking.get("start"), "end": booking.get("end")}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(booking["uid"], receipt)

    def lookup(self, ctx: ConnectorContext, payload: Booking, idempotency_key: str) -> ProviderResult | None:
        marker = _marker(idempotency_key)
        start = _parse(payload.start) or utcnow()
        params: dict[str, Any] = {"eventTypeId": payload.event_type_id, "afterStart": _iso(start - timedelta(minutes=1)),
                                  "beforeEnd": _iso(start + timedelta(days=1)), "limit": 100}
        for _ in range(LOOKUP_PAGES):
            page = _call(ctx, "GET", "/v2/bookings", LIST_VERSION, params=params) or {}
            rows = [row for row in page.get("data") or [] if isinstance(row, dict)]
            matches = [row for row in rows if (row.get("metadata") or {}).get("gluons_key") == marker]
            if len(matches) > 1:
                raise ProviderError("ambiguous", "Cal.com holds more than one booking for this attempt. Reconcile it by hand.")
            if matches:
                return self._result(matches[0], marker, recovered=True)
            pagination = page.get("pagination") or {}
            if not pagination.get("hasMore") or not pagination.get("nextCursor"):
                return None
            params["cursor"] = pagination["nextCursor"]
        raise ProviderError("ambiguous", "Cal.com lookup is inconclusive. Reconcile the earlier attempt before retrying.")

    def verify(self, ctx: ConnectorContext, payload: Booking, result: ProviderResult) -> Readback:
        booking = _read_booking(ctx, result.provider_object_id or "")
        if not booking:
            return Readback(found=False, matches=False, mismatches=("booking not found",))
        mismatches = []
        if _parse(booking.get("start")) != _parse(payload.start):
            mismatches.append("start")
        event_type = (booking.get("eventType") or {}).get("id", booking.get("eventTypeId"))
        if event_type != payload.event_type_id:
            mismatches.append("event_type")
        emails = {str(row.get("email", "")).lower() for row in booking.get("attendees") or [] if isinstance(row, dict)}
        if payload.attendee_email.lower() not in emails:
            mismatches.append("attendee")
        metadata = booking.get("metadata") or {}
        if metadata.get("gluons_key") != result.receipt.get("gluons_key") or metadata.get("gluons_reference") != payload.reference:
            mismatches.append("metadata")
        if booking.get("status") not in _ACTIVE:
            mismatches.append("status")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "uid": booking.get("uid"), "status": booking.get("status"), "start": booking.get("start"), "end": booking.get("end"),
            "host_confirmed": booking.get("status") == "accepted"})


class CancelBooking(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_uid: str = Field(pattern=_UID.pattern)
    reason: str = Field(min_length=3, max_length=500, pattern=r"^[^\r\n]*\S[^\r\n]*$")


class CancelConnector(_CalcomConnector):
    def _check(self, ctx: ConnectorContext, payload: CancelBooking) -> dict[str, Any]:
        booking = _read_booking(ctx, payload.booking_uid)
        if not booking:
            raise ProviderError("permanent", "Cal.com has no such booking on this account.")
        problems = []
        if booking.get("status") == "cancelled":
            problems.append("booking_already_cancelled")
        elif booking.get("status") not in _ACTIVE:
            problems.append("booking_not_active")
        start = _parse(booking.get("start"))
        if start is None or start <= utcnow():
            problems.append("booking_already_started")
        return {"status": booking.get("status"), "start": booking.get("start"), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: CancelBooking) -> dict:
        return {"would_cancel": payload.booking_uid, "booking": self._check(ctx, payload),
                "notice": "Cal.com tells the attendee their booking is cancelled. This cannot be undone."}

    def execute(self, ctx: ConnectorContext, payload: CancelBooking, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Cal.com cancellation refused before sending: " + ", ".join(check["problems"]) + ".")
        booking = _booking_data(_call(ctx, "POST", f"/v2/bookings/{payload.booking_uid}/cancel", BOOKINGS_VERSION,
                                      json={"cancellationReason": payload.reason})) or {}
        if booking.get("uid") != payload.booking_uid:
            raise ProviderError("ambiguous", "Cal.com did not confirm the cancellation.")
        return ProviderResult(payload.booking_uid, {"status": booking.get("status")})

    def lookup(self, ctx: ConnectorContext, payload: CancelBooking, idempotency_key: str) -> ProviderResult | None:
        """A cancelled booking is the approved end state; the reason shows whether this attempt set it."""
        booking = _read_booking(ctx, payload.booking_uid)
        if not booking or booking.get("status") != "cancelled":
            return None
        return ProviderResult(payload.booking_uid, {"status": "cancelled", "recovered_by_lookup": True,
                                                    "reason_matches": booking.get("cancellationReason") == payload.reason})

    def verify(self, ctx: ConnectorContext, payload: CancelBooking, result: ProviderResult) -> Readback:
        booking = _read_booking(ctx, payload.booking_uid)
        if not booking:
            return Readback(found=False, matches=False, mismatches=("booking not found",))
        matches = booking.get("status") == "cancelled"
        return Readback(found=True, matches=matches, mismatches=() if matches else ("status",), record={
            "uid": booking.get("uid"), "status": booking.get("status"), "start": booking.get("start")})


class RescheduleBooking(BaseModel):
    """Move one booking to an approved new start, if it still starts when the owner saw it."""

    model_config = ConfigDict(extra="forbid")
    booking_uid: str = Field(pattern=_UID.pattern)
    current_start: str = Field(description="The start the owner saw, with an offset")
    new_start: str = Field(description="The approved new start, with an offset, on a whole minute")
    reason: str = Field(min_length=3, max_length=500, pattern=r"^[^\r\n]*\S[^\r\n]*$", description="The attendee sees this")

    @field_validator("current_start", "new_start")
    @classmethod
    def utc_minute(cls, value: str) -> str:
        return Booking.utc_minute(value)


def _attendees(booking: dict[str, Any]) -> str:
    """A hash of the attendee emails, so a receipt can compare them without holding them."""
    emails = sorted(str(row.get("email", "")).lower() for row in booking.get("attendees") or [] if isinstance(row, dict))
    return sha256_hex("\n".join(emails))[:32]


def _event_type(booking: dict[str, Any]) -> Any:
    return (booking.get("eventType") or {}).get("id", booking.get("eventTypeId"))


class RescheduleConnector(_CalcomConnector):
    def _check(self, ctx: ConnectorContext, payload: RescheduleBooking) -> dict[str, Any]:
        booking = _read_booking(ctx, payload.booking_uid)
        if not booking:
            raise ProviderError("permanent", "Cal.com has no such booking on this account.")
        problems = []
        if booking.get("status") not in _ACTIVE:
            problems.append("booking_not_active")
        start = _parse(booking.get("start"))
        if start != _parse(payload.current_start):
            problems.append("booking_moved_since_approval")
        if start is None or start <= utcnow():
            problems.append("booking_already_started")
        if (_parse(payload.new_start) or utcnow()) <= utcnow():
            problems.append("new_start_in_past")
        if _parse(payload.new_start) == start:
            problems.append("same_start")
        return {"status": booking.get("status"), "start": booking.get("start"), "event_type": _event_type(booking),
                "attendees": _attendees(booking), "problems": problems}

    def prepare(self, ctx: ConnectorContext, payload: RescheduleBooking) -> dict:
        check = self._check(ctx, payload)
        return {"would_move": payload.booking_uid, "from": check["start"], "to": payload.new_start,
                "booking": {key: check[key] for key in ("status", "start", "problems")},
                "notice": "Cal.com emails the attendee the new time and cancels the old booking. A pending booking stays pending."}

    def execute(self, ctx: ConnectorContext, payload: RescheduleBooking, idempotency_key: str) -> ProviderResult:
        check = self._check(ctx, payload)
        if check["problems"]:
            raise ProviderError("permanent", "Cal.com reschedule refused before sending: " + ", ".join(check["problems"]) + ".")
        moved = _booking_data(_call(ctx, "POST", f"/v2/bookings/{payload.booking_uid}/reschedule", BOOKINGS_VERSION,
                                    json={"start": payload.new_start, "reschedulingReason": payload.reason})) or {}
        return self._result(moved, payload, check)

    def _result(self, moved: dict[str, Any], payload: RescheduleBooking, check: dict[str, Any], *,
                recovered: bool = False) -> ProviderResult:
        uid = str(moved.get("uid", ""))
        if not _UID.fullmatch(uid) or uid == payload.booking_uid:
            raise ProviderError("ambiguous", "Cal.com did not confirm the new booking.")
        receipt = {"from_uid": payload.booking_uid, "status": moved.get("status"), "start": moved.get("start"),
                   "end": moved.get("end"), "event_type": check["event_type"], "attendees": check["attendees"]}
        if recovered:
            receipt["recovered_by_lookup"] = True
        return ProviderResult(uid, receipt)

    def lookup(self, ctx: ConnectorContext, payload: RescheduleBooking, idempotency_key: str) -> ProviderResult | None:
        original = _read_booking(ctx, payload.booking_uid)
        if not original:
            raise ProviderError("ambiguous", "The booking can no longer be read. Check it in Cal.com before trying again.")
        if original.get("status") in _ACTIVE and _parse(original.get("start")) == _parse(payload.current_start):
            return None  # Nothing moved; sending again is safe.
        successor = original.get("rescheduledToUid")
        moved = _read_booking(ctx, successor) if isinstance(successor, str) and _UID.fullmatch(successor) else None
        if moved and _parse(moved.get("start")) == _parse(payload.new_start):
            return self._result(moved, payload, {"event_type": _event_type(original), "attendees": _attendees(original)},
                                recovered=True)
        raise ProviderError("ambiguous", "The booking changed in another way. Check it in Cal.com before trying again.")

    def verify(self, ctx: ConnectorContext, payload: RescheduleBooking, result: ProviderResult) -> Readback:
        moved = _read_booking(ctx, result.provider_object_id or "")
        if not moved:
            return Readback(found=False, matches=False, mismatches=("new booking not found",))
        expected = {"start": _parse(moved.get("start")) == _parse(payload.new_start),
                    "rescheduled_from": moved.get("rescheduledFromUid") == payload.booking_uid,
                    "event_type": _event_type(moved) == result.receipt.get("event_type"),
                    "attendees": _attendees(moved) == result.receipt.get("attendees"),
                    "status": moved.get("status") in _ACTIVE}
        original = _read_booking(ctx, payload.booking_uid) or {}
        expected["original_cancelled"] = original.get("status") == "cancelled"
        mismatches = tuple(name for name, ok in expected.items() if not ok)
        return Readback(found=True, matches=not mismatches, mismatches=mismatches, record={
            "uid": moved.get("uid"), "from_uid": payload.booking_uid, "status": moved.get("status"), "start": moved.get("start"),
            "end": moved.get("end"), "host_confirmed": moved.get("status") == "accepted"})


register_action(ActionSpec(
    name=BOOK, permission="create_booking", risk_tier="R2", capability="bookings", input_model=Booking,
    description="Book one approved slot on a Cal.com event type for one attendee",
    required_scopes={PROVIDER: ("BOOKING_READ", "BOOKING_WRITE", "EVENT_TYPE_READ")}, irreversible=False,
    resources=lambda payload: {"event_type": payload.event_type_id, "reference": payload.reference}))
register_connector(PROVIDER, BOOK, BookingConnector())
register_action(ActionSpec(
    name=CANCEL, permission="cancel_booking", risk_tier="R2", capability="bookings", input_model=CancelBooking,
    description="Cancel one upcoming Cal.com booking with a reason the attendee sees",
    required_scopes={PROVIDER: ("BOOKING_READ", "BOOKING_WRITE")}, irreversible=True,
    resources=lambda payload: {"booking": payload.booking_uid}))
register_connector(PROVIDER, CANCEL, CancelConnector())
register_action(ActionSpec(
    name=RESCHEDULE, permission="reschedule_booking", risk_tier="R2", capability="bookings", input_model=RescheduleBooking,
    description="Move one upcoming Cal.com booking to an approved new start, with a reason the attendee sees",
    required_scopes={PROVIDER: ("BOOKING_READ", "BOOKING_WRITE")}, irreversible=False,
    resources=lambda payload: {"booking": payload.booking_uid}))
register_connector(PROVIDER, RESCHEDULE, RescheduleConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Cal.com's `status`/`data` envelope and cursor
# pagination, enforces the API version each path was checked against, the documented metadata
# limits and one booking per slot. A reschedule copies the booking to a new uid, links the two with
# `rescheduledFromUid` and `rescheduledToUid`, and cancels the old one; cancelled, rejected and
# awaiting-host bookings are refused, as Cal.com documents. Error codes it invents where Cal.com
# documents none start with `simulator_`. Every uid carries `sim`.
# ---------------------------------------------------------------------------------------------

_VERSIONS = {("POST", "create"): BOOKINGS_VERSION, ("GET", "one"): BOOKINGS_VERSION, ("POST", "cancel"): BOOKINGS_VERSION,
             ("POST", "reschedule"): BOOKINGS_VERSION, ("GET", "list"): LIST_VERSION,
             ("GET", "event_type"): EVENT_TYPES_VERSION}


def _error(status: int, code: str) -> httpx.Response:
    return simulator.json_response(status, {"status": "error", "error": {"code": code}})


def _ok(data: Any, status: int = 200, **extra: Any) -> httpx.Response:
    return simulator.json_response(status, {"status": "success", "data": data, **extra})


class CalcomSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        path, method = request.url.path, request.method
        route = self._route(method, path)
        if route is None:
            return _error(404, "simulator_not_found")
        kind, ident = route
        if request.headers.get("cal-api-version") != _VERSIONS[(method, kind)]:
            return _error(400, "simulator_unknown_api_version")
        if kind == "event_type":
            event = state.objects.get(f"evt:{ident}")
            return _ok(event) if event else _error(404, "simulator_not_found")
        if kind == "create":
            return self._create(simulator.body(request), state)
        if kind == "list":
            return self._list(request.url.params, state)
        booking = state.objects.get(f"bk:{ident}")
        if booking is None:
            return _error(404, "simulator_not_found")
        if kind == "one":
            return _ok(booking)
        if kind == "reschedule":
            return self._reschedule(booking, simulator.body(request), state)
        if booking["status"] == "cancelled":
            return _error(400, "simulator_already_cancelled")
        booking.update(status="cancelled", cancellationReason=simulator.body(request).get("cancellationReason"))
        return _ok(booking)

    @staticmethod
    def _route(method: str, path: str) -> tuple[str, str] | None:
        if path == "/v2/bookings":
            return ("create", "") if method == "POST" else ("list", "") if method == "GET" else None
        if method == "GET" and (match := re.fullmatch(r"/v2/event-types/(\d+)", path)):
            return "event_type", match.group(1)
        if method == "POST" and (match := re.fullmatch(r"/v2/bookings/([A-Za-z0-9_\-]+)/(cancel|reschedule)", path)):
            return match.group(2), match.group(1)
        if method == "GET" and (match := re.fullmatch(r"/v2/bookings/([A-Za-z0-9_\-]+)", path)):
            return "one", match.group(1)
        return None

    def _create(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        event = state.objects.get(f"evt:{body.get('eventTypeId')}")
        start, attendee, metadata = _parse(body.get("start")), body.get("attendee"), body.get("metadata") or {}
        if event is None or start is None or not isinstance(attendee, dict):
            return _error(400, "simulator_invalid_booking")
        if not attendee.get("name") or not attendee.get("timeZone"):
            return _error(400, "simulator_invalid_attendee")
        if not isinstance(metadata, dict) or len(metadata) > 50 or any(
                len(str(key)) > 40 or not isinstance(value, str) or len(value) > 500 for key, value in metadata.items()):
            return _error(400, "simulator_invalid_metadata")
        end = start + timedelta(minutes=event["lengthInMinutes"])
        for other in state.objects.values():
            if other.get("object") == "booking" and other["eventTypeId"] == event["id"] and other["status"] in _ACTIVE:
                if _parse(other["start"]) < end and start < _parse(other["end"]):
                    return _error(409, "simulator_slot_taken")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        uid = state.next_id("bk")
        booking = {"object": "booking", "id": state.counters["clock"], "uid": uid, "title": event["title"],
                   "status": "pending" if event.get("requiresConfirmation") else "accepted", "start": _iso(start).replace("Z", ".000Z"),
                   "end": _iso(end).replace("Z", ".000Z"), "duration": event["lengthInMinutes"], "eventTypeId": event["id"],
                   "eventType": {"id": event["id"], "slug": event["slug"]}, "metadata": metadata, "created": state.counters["clock"],
                   "attendees": [{"name": attendee["name"], "email": attendee.get("email"), "timeZone": attendee["timeZone"]}]}
        state.objects[f"bk:{uid}"] = booking
        return _ok(booking, status=201)

    @staticmethod
    def _reschedule(booking: dict[str, Any], body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        if booking["status"] not in _ACTIVE:
            return _error(400, "simulator_booking_not_reschedulable")
        start = _parse(body.get("start"))
        if start is None:
            return _error(400, "simulator_invalid_booking")
        end = start + timedelta(minutes=booking["duration"])
        for other in state.objects.values():
            if (other.get("object") == "booking" and other is not booking and other["eventTypeId"] == booking["eventTypeId"]
                    and other["status"] in _ACTIVE and _parse(other["start"]) < end and start < _parse(other["end"])):
                return _error(409, "simulator_slot_taken")
        state.counters["clock"] = state.counters.get("clock", 0) + 1
        uid = state.next_id("bk")
        moved = {**json.loads(json.dumps(booking)), "id": state.counters["clock"], "uid": uid, "created": state.counters["clock"],
                 "start": _iso(start).replace("Z", ".000Z"), "end": _iso(end).replace("Z", ".000Z"),
                 "rescheduledFromUid": booking["uid"], "reschedulingReason": body.get("reschedulingReason")}
        moved.pop("rescheduledToUid", None)
        state.objects[f"bk:{uid}"] = moved
        booking.update(status="cancelled", rescheduled=True, rescheduledToUid=uid)
        return _ok(moved, status=201)

    def _list(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        rows = sorted((row for row in state.objects.values() if row.get("object") == "booking"), key=lambda row: row["created"])
        if params.get("eventTypeId"):
            rows = [row for row in rows if str(row["eventTypeId"]) == params["eventTypeId"]]
        after, before = _parse(params.get("afterStart")), _parse(params.get("beforeEnd"))
        rows = [row for row in rows if (after is None or _parse(row["start"]) >= after) and (before is None or _parse(row["end"]) <= before)]
        limit = int(params.get("limit", 50))
        if not 1 <= limit <= 100:
            return _error(400, "simulator_invalid_limit")
        offset = int(params.get("cursor", "0") or 0)
        page = rows[offset:offset + limit]
        more = len(rows) > offset + limit
        return _ok(page, pagination={"nextCursor": str(offset + limit) if more else None, "hasMore": more})


def seed_event_type(tenant_id: str, *, title: str = "Intro call", length_minutes: int = 30,
                    requires_confirmation: bool = False) -> int:
    """Add an event type to the simulated account. Tests and demos only; no API path."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        state.counters["event_type"] = state.counters.get("event_type", 0) + 1
        event_id = 9000 + state.counters["event_type"]
        state.objects[f"evt:{event_id}"] = {"id": event_id, "title": title, "slug": re.sub(r"[^a-z0-9]+", "-", title.lower()),
                                            "lengthInMinutes": length_minutes, "requiresConfirmation": requires_confirmation}
        return event_id


def booking(tenant_id: str, uid: str) -> dict[str, Any] | None:
    """Read a simulated booking. Tests only."""
    with simulator._LOCK:
        row = simulator.state(PROVIDER, tenant_id).objects.get(f"bk:{uid}")
        return json.loads(json.dumps(row)) if row else None


simulator.register(PROVIDER, CalcomSimulator)
