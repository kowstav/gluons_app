"""Teachable course access: enrol one student in one course, or remove that enrolment.

Teachable's public API lives at `https://developers.teachable.com/v1` and needs a school on the
Growth plan or higher. It authenticates with a school API key in an `apiKey` header; Teachable's
separate OAuth API acts for a signed-in student, not for the school, so it is not used. Teachable has
no sandbox, so a connection is either production or the offline simulator, and a simulator key is
refused anywhere else.

Teachable finds a student only by an `email` query parameter. Gluons keeps HTTP client request
logging off (see `observability`), and receipts and readback records hold Teachable's numeric ids,
not the request URL, so the address does not reach logs.

Enrolling (R2) creates the student if Teachable has no user with that email, then enrols them.
Enrolment and unenrolment return no body and carry no reference, so the connector refuses to enrol
someone who is already enrolled or to unenrol someone who is not: a success then always means
Gluons made the change. A lookup after a lost response reads the student's enrolment instead of
sending again. Readback checks Teachable's own enrolment flag; it does not prove the student signed
in or was charged anything.

Real Teachable schools cannot be connected yet, so these actions run only against the offline
simulator below. Facts checked 2026-12-11 against docs.teachable.com (quickstart, list and create
users, show user, enroll, unenroll, course enrollments). Teachable marks every endpoint "subject to
change".
"""
from __future__ import annotations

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
from gluons.core import sha256_hex
from gluons.net import GuardedClient
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI

PROVIDER = "teachable"
GRANT = "teachable.enrollment.grant"
REVOKE = "teachable.enrollment.revoke"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _auth(credentials: dict[str, Any]) -> dict[str, str]:
    key = credentials.get("api_key")
    if not isinstance(key, str) or not key:
        raise ProviderError("auth", "The stored Teachable API key is incomplete. Reconnect the school.")
    return {"apiKey": key}


TEACHABLE = ProviderAPI(PROVIDER, production="https://developers.teachable.com", headers=_auth)


def _marker(idempotency_key: str) -> str:
    return "gluons-" + sha256_hex(idempotency_key)[:16]


def _check_key(ctx: ConnectorContext) -> None:
    key = ctx.credentials().get("api_key")
    is_sim = isinstance(key, str) and key.startswith(simulator.SIM_PREFIX)
    if not isinstance(key, str) or is_sim != (ctx.environment == "simulator"):
        raise ProviderError("auth", "The stored Teachable API key does not match this connection. Reconnect the school.")


def _call(ctx: ConnectorContext, method: str, path: str, **kwargs: Any) -> Any:
    _check_key(ctx)
    return TEACHABLE.call(ctx, method, path, **kwargs)


def _find(ctx: ConnectorContext, email: str) -> int | None:
    listing = _call(ctx, "GET", "/v1/users", params={"email": email}) or {}
    rows = [row for row in listing.get("users") or [] if isinstance(row, dict)
            and str(row.get("email", "")).lower() == email and isinstance(row.get("id"), int)]
    if len(rows) > 1:
        raise ProviderError("ambiguous", "Teachable holds more than one user with this email. Resolve it in Teachable.")
    return rows[0]["id"] if rows else None


def _user(ctx: ConnectorContext, user_id: int) -> dict[str, Any] | None:
    found = _call(ctx, "GET", f"/v1/users/{user_id}", allow_404=True)
    return found if isinstance(found, dict) and found.get("id") == user_id else None


def _enrolment(user: dict[str, Any] | None, course_id: int) -> dict[str, Any] | None:
    for row in (user or {}).get("courses") or []:
        if isinstance(row, dict) and row.get("course_id") == course_id:
            return row
    return None


def _active(user: dict[str, Any] | None, course_id: int) -> bool:
    return bool((_enrolment(user, course_id) or {}).get("is_active_enrollment"))


class _TeachableConnector:
    def client(self, ctx: ConnectorContext) -> GuardedClient:
        return TEACHABLE.client(ctx)


class _Student(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    course_id: int = Field(ge=1)

    @field_validator("email")
    @classmethod
    def plain_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not _EMAIL.fullmatch(value):
            raise ValueError("Use a single email address.")
        return value


class GrantEnrollment(_Student):
    name: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    reference: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")


class RevokeEnrollment(_Student):
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$", description="Kept in the Gluons receipt")


def _state(ctx: ConnectorContext, payload: _Student) -> tuple[int | None, dict[str, Any] | None]:
    user_id = _find(ctx, payload.email)
    return user_id, (_user(ctx, user_id) if user_id is not None else None)


class GrantConnector(_TeachableConnector):
    def prepare(self, ctx: ConnectorContext, payload: GrantEnrollment) -> dict:
        user_id, user = _state(ctx, payload)
        return {"would_enrol_in_course": payload.course_id, "student_exists": user_id is not None,
                "already_enrolled": _active(user, payload.course_id),
                "notice": "The student gets access to the course. Teachable may email them according to your school settings."}

    def execute(self, ctx: ConnectorContext, payload: GrantEnrollment, idempotency_key: str) -> ProviderResult:
        user_id, user = _state(ctx, payload)
        if _active(user, payload.course_id):
            raise ProviderError("permanent", "Teachable enrolment refused before sending: already_enrolled.")
        created = False
        if user_id is None:
            new = _call(ctx, "POST", "/v1/users", json={"email": payload.email, "name": payload.name,
                                                         "src": _marker(idempotency_key)}) or {}
            if not isinstance(new.get("id"), int):
                raise ProviderError("ambiguous", "Teachable did not confirm the new student.")
            user_id, created = new["id"], True
        _call(ctx, "POST", "/v1/enroll", json={"user_id": user_id, "course_id": payload.course_id})
        return ProviderResult(f"{user_id}:{payload.course_id}", {"user_id": user_id, "course_id": payload.course_id,
                                                                 "student_created": created})

    def lookup(self, ctx: ConnectorContext, payload: GrantEnrollment, idempotency_key: str) -> ProviderResult | None:
        user_id, user = _state(ctx, payload)
        if user_id is None or not _active(user, payload.course_id):
            return None
        return ProviderResult(f"{user_id}:{payload.course_id}", {"user_id": user_id, "course_id": payload.course_id,
                                                                 "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: GrantEnrollment, result: ProviderResult) -> Readback:
        user_id = result.receipt.get("user_id")
        user = _user(ctx, user_id) if isinstance(user_id, int) else None
        if not user:
            return Readback(found=False, matches=False, mismatches=("student not found",))
        mismatches = []
        if str(user.get("email", "")).lower() != payload.email:
            mismatches.append("email")
        enrolment = _enrolment(user, payload.course_id)
        if not _active(user, payload.course_id):
            mismatches.append("enrolment")
        return Readback(found=True, matches=not mismatches, mismatches=tuple(mismatches), record={
            "user_id": user.get("id"), "course_id": payload.course_id, "active": _active(user, payload.course_id),
            "enrolled_at": (enrolment or {}).get("enrolled_at"), "charged_verified": False})


class RevokeConnector(_TeachableConnector):
    def _check(self, ctx: ConnectorContext, payload: RevokeEnrollment) -> tuple[int, dict[str, Any]]:
        user_id, user = _state(ctx, payload)
        if user_id is None or user is None:
            raise ProviderError("permanent", "Teachable unenrolment refused before sending: no_such_student.")
        if not _active(user, payload.course_id):
            raise ProviderError("permanent", "Teachable unenrolment refused before sending: not_enrolled.")
        return user_id, user

    def prepare(self, ctx: ConnectorContext, payload: RevokeEnrollment) -> dict:
        user_id, user = _state(ctx, payload)
        enrolment = _enrolment(user, payload.course_id) or {}
        return {"would_unenrol_from_course": payload.course_id, "student_exists": user_id is not None,
                "enrolled": _active(user, payload.course_id), "percent_complete": enrolment.get("percent_complete"),
                "notice": "The student loses access to the course. Re-enrolling later may not restore their progress."}

    def execute(self, ctx: ConnectorContext, payload: RevokeEnrollment, idempotency_key: str) -> ProviderResult:
        user_id, _ = self._check(ctx, payload)
        _call(ctx, "POST", "/v1/unenroll", json={"user_id": user_id, "course_id": payload.course_id})
        return ProviderResult(f"{user_id}:{payload.course_id}", {"user_id": user_id, "course_id": payload.course_id,
                                                                 "reason": payload.reason})

    def lookup(self, ctx: ConnectorContext, payload: RevokeEnrollment, idempotency_key: str) -> ProviderResult | None:
        user_id, user = _state(ctx, payload)
        if user_id is None:
            raise ProviderError("ambiguous", "Teachable no longer shows this student. Reconcile it by hand.")
        if _active(user, payload.course_id):
            return None
        return ProviderResult(f"{user_id}:{payload.course_id}", {"user_id": user_id, "course_id": payload.course_id,
                                                                 "reason": payload.reason, "recovered_by_lookup": True})

    def verify(self, ctx: ConnectorContext, payload: RevokeEnrollment, result: ProviderResult) -> Readback:
        user_id = result.receipt.get("user_id")
        user = _user(ctx, user_id) if isinstance(user_id, int) else None
        if not user:
            return Readback(found=False, matches=False, mismatches=("student not found",))
        active = _active(user, payload.course_id)
        return Readback(found=True, matches=not active, mismatches=("enrolment",) if active else (), record={
            "user_id": user.get("id"), "course_id": payload.course_id, "active": active})


register_action(ActionSpec(
    name=GRANT, permission="grant_access", risk_tier="R2", capability="courses", input_model=GrantEnrollment,
    description="Enrol one student in one Teachable course, creating the student if needed",
    irreversible=False, resources=lambda payload: {"course": payload.course_id, "reference": payload.reference}))
register_connector(PROVIDER, GRANT, GrantConnector())
register_action(ActionSpec(
    name=REVOKE, permission="revoke_access", risk_tier="R2", capability="courses", input_model=RevokeEnrollment,
    description="Remove one student's enrolment from one Teachable course",
    irreversible=True, resources=lambda payload: {"course": payload.course_id}))
register_connector(PROVIDER, REVOKE, RevokeConnector())


# ---------------------------------------------------------------------------------------------
# Offline simulator. It answers the paths above with Teachable's shapes: `users` plus `meta` pages,
# the user record with `courses[]`, 204 replies to enrol and unenrol, and the `{message}` error body.
# Courses must be seeded first. Messages Teachable does not document start with `simulator_`. User
# ids start at 920000001 and every user carries `simulator: true`.
# ---------------------------------------------------------------------------------------------


def _message(status: int, message: str) -> httpx.Response:
    return simulator.json_response(status, {"message": message})


class TeachableSimulator:
    provider = PROVIDER

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not request.headers.get("apikey", "").startswith(simulator.SIM_PREFIX):
            return _message(401, "simulator_api_key_required")
        path, method = request.url.path.rstrip("/"), request.method
        if path == "/v1/users" and method == "GET":
            return self._list(request.url.params, state)
        if path == "/v1/users" and method == "POST":
            return self._create(simulator.body(request), state)
        match = re.fullmatch(r"/v1/users/(\d+)", path)
        if match and method == "GET":
            user = state.objects.get(f"user:{match.group(1)}")
            return simulator.json_response(200, user) if user else _message(404, "simulator_user_not_found")
        if path in ("/v1/enroll", "/v1/unenroll") and method == "POST":
            return self._enrolment(path.endswith("/enroll"), simulator.body(request), state)
        return _message(404, "simulator_not_found")

    @staticmethod
    def _users(state: simulator.SimState) -> list[dict[str, Any]]:
        return [row for key, row in state.objects.items() if key.startswith("user:")]

    def _list(self, params: httpx.QueryParams, state: simulator.SimState) -> httpx.Response:
        per, page = int(params.get("per", 20)), int(params.get("page", 1))
        if not 1 <= per <= 100 or page < 1:
            return _message(400, "simulator_bad_page")
        rows = [row for row in self._users(state) if not params.get("email") or row["email"] == params["email"].lower()]
        chunk = rows[(page - 1) * per: page * per]
        return simulator.json_response(200, {"users": [{"name": row["name"], "email": row["email"], "id": row["id"]} for row in chunk],
                                             "meta": {"total": len(rows), "page": page, "per_page": per,
                                                      "number_of_pages": max(1, -(-len(rows) // per))}})

    def _create(self, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        email = str(body.get("email") or "").lower()
        if not _EMAIL.fullmatch(email):
            return _message(400, "simulator_email_invalid")
        if any(row["email"] == email for row in self._users(state)):
            return _message(400, "simulator_email_taken")
        return simulator.json_response(201, _add_user(state, email, str(body.get("name") or ""), str(body.get("src") or "")))

    def _enrolment(self, enrol: bool, body: dict[str, Any], state: simulator.SimState) -> httpx.Response:
        user = state.objects.get(f"user:{body.get('user_id')}")
        course = state.objects.get(f"course:{body.get('course_id')}")
        if user is None or course is None:
            return _message(404, "simulator_user_or_course_not_found")
        row = _enrolment(user, course["id"])
        if enrol:
            if row and row["is_active_enrollment"]:
                return _message(422, "simulator_already_enrolled")
            if row is None:
                row = {"course_id": course["id"], "course_name": course["name"], "percent_complete": 0, "completed_at": None}
                user["courses"].append(row)
            state.counters["clock"] = state.counters.get("clock", 0) + 1
            row.update(is_active_enrollment=True, enrolled_at=f"2026-01-01T00:00:{state.counters['clock'] % 60:02d}Z")
            return httpx.Response(204)
        if not row or not row["is_active_enrollment"]:
            return _message(404, "simulator_not_enrolled")
        row["is_active_enrollment"] = False
        return httpx.Response(204)


def _add_user(state: simulator.SimState, email: str, name: str, src: str = "") -> dict[str, Any]:
    state.counters["user"] = state.counters.get("user", 0) + 1
    user = {"id": 920_000_000 + state.counters["user"], "email": email, "name": name, "role": "student", "src": src,
            "courses": [], "tags": [], "simulator": True}
    state.objects[f"user:{user['id']}"] = user
    return user


def seed_course(tenant_id: str, course_id: int, name: str = "Simulated course") -> None:
    """Add a course to a simulated Teachable school. Tests and demos only."""
    with simulator._LOCK:
        simulator.state(PROVIDER, tenant_id).objects[f"course:{course_id}"] = {"id": course_id, "name": name}


def seed_student(tenant_id: str, email: str, name: str = "Simulated student") -> int:
    """Add an existing student to a simulated Teachable school. Tests and demos only."""
    with simulator._LOCK:
        return _add_user(simulator.state(PROVIDER, tenant_id), email.lower(), name)["id"]


simulator.register(PROVIDER, TeachableSimulator)
