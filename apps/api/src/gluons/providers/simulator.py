"""Registry of deterministic, offline provider simulators.

Connector modules register a simulator for their provider. A simulator answers the provider's
real API paths from in-memory state that is separate per provider and business. It never holds
or accepts a real credential: requests must carry a `sim_` credential that `credential()` issued,
and every receipt it produces carries the `simulator` environment label. Identifiers are
sequential within a business, so the same calls always produce the same results.

The state lives in this process. Tests reset it with `reset()`. A deployment that runs simulator
connections across several processes would see separate state per process, which is one reason
simulator results are labelled evidence class `simulator` and never count as provider proof.
"""
from __future__ import annotations

import base64
import copy
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from gluons.core import new_secret_token

SIM_PREFIX = "sim_"


class Simulator(Protocol):
    provider: str

    def handle(self, request: httpx.Request, state: SimState) -> httpx.Response: ...


@dataclass
class Fault:
    """One failure to play. `name` is one of FAILURES, or an HTTP status that is answered without acting."""

    name: str
    method: str
    path: str
    times: int
    status: int = 0
    # For `stale_reads`: what the provider held before the write, once the write has happened.
    before: dict[str, dict[str, Any]] | None = None


# The ways a provider lets a caller down, named by what the caller can and cannot know.
FAILURES = {
    "rate_limited": "Answers 429 and does nothing.",
    "unavailable": "Answers 503 and does nothing.",
    "lost_request": "Never answers, and never saw the request.",
    "lost_response": "Does the work, then never answers.",
    "failed_after_acting": "Does the work, then answers 500.",
    "unreadable_reply": "Does the work, then answers with a page instead of data.",
    "access_removed": "Does the work and answers, then refuses every later request.",
    "stale_reads": "Does the work, but reads keep showing the old state for a while.",
}


@dataclass
class SimState:
    """Mutable state of one provider for one business."""

    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    requests: list[tuple[str, str]] = field(default_factory=list)
    # Requests the simulator accepted (2xx), so a test can count what really happened there.
    applied: list[tuple[str, str]] = field(default_factory=list)
    # Injected failures, consumed in order.
    faults: list[Fault] = field(default_factory=list)
    key_revoked: bool = False

    def next_id(self, prefix: str) -> str:
        self.counters[prefix] = self.counters.get(prefix, 0) + 1
        return f"{prefix}_sim{self.counters[prefix]:06d}"


SIMULATORS: dict[str, Callable[[], Simulator]] = {}
_STATE: dict[tuple[str, str], SimState] = {}
_LOCK = threading.RLock()


def register(provider_id: str, factory: Callable[[], Simulator]) -> None:
    SIMULATORS[provider_id] = factory


def supports(provider_id: str) -> bool:
    from gluons.connectors import load_all

    load_all()
    return provider_id in SIMULATORS


def credential(provider_id: str) -> dict[str, Any]:
    """The only credential a simulator accepts. It is useless against a real provider."""
    return {"api_key": f"{SIM_PREFIX}{provider_id}_{new_secret_token(nbytes=12)}", "simulator": True}


def state(provider_id: str, tenant_id: str) -> SimState:
    with _LOCK:
        return _STATE.setdefault((provider_id, tenant_id), SimState())


def reset() -> None:
    with _LOCK:
        _STATE.clear()


def inject_failure(provider_id: str, tenant_id: str, name: str, method: str, path_pattern: str, *, times: int = 1) -> None:
    """Make the next matching request(s) fail in one named way. For `stale_reads`, `times` counts the reads
    that still show the old state after the matching write."""
    if name not in FAILURES:
        raise ValueError(f"unknown failure {name}")
    status = {"rate_limited": 429, "unavailable": 503}.get(name, 0)
    state(provider_id, tenant_id).faults.append(Fault(name, method.upper(), path_pattern, times, status))


def inject_fault(provider_id: str, tenant_id: str, method: str, path_pattern: str, status: int, *, times: int = 1) -> None:
    """Make the next matching request(s) fail with `status`. Status 0 simulates a lost response
    after the simulator applied the request, which is how tests exercise ambiguous writes."""
    name = "lost_response" if status == 0 else str(status)
    state(provider_id, tenant_id).faults.append(Fault(name, method.upper(), path_pattern, times, status))


def revoke_key(provider_id: str, tenant_id: str, revoked: bool = True) -> None:
    """The owner removed Gluons' access at the provider. Every request is refused until it is restored."""
    state(provider_id, tenant_id).key_revoked = revoked


def authorized(request: httpx.Request) -> bool:
    for name in ("authorization", "x-api-key", "x-authorization", "cj-access-token", "shippo-auth-token", "apikey",
                 "x-tts-access-token", "x-shopify-access-token"):
        value = request.headers.get(name, "")
        if value.lower().startswith("basic "):
            try:
                value = base64.b64decode(value[6:]).decode()
            except ValueError:
                continue
        elif value.lower().startswith("ghost "):
            # Ghost sends a signed JWT; the simulator credential is its key id. The simulator
            # itself checks the signature.
            value = _jwt_key_id(value[6:])
        if SIM_PREFIX in value:
            return True
    return False


def _jwt_key_id(token: str) -> str:
    try:
        segment = token.split(".")[0]
        header = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (ValueError, IndexError):
        return ""
    kid = header.get("kid") if isinstance(header, dict) else None
    return kid if isinstance(kid, str) else ""


def transport(provider_id: str, tenant_id: str) -> httpx.MockTransport:
    from gluons.actions import ProviderError
    from gluons.connectors import load_all

    load_all()
    factory = SIMULATORS.get(provider_id)
    if factory is None:
        raise ProviderError("permanent", f"No offline simulator is available for {provider_id}.")
    simulator = factory()

    def handle(request: httpx.Request) -> httpx.Response:
        with _LOCK:
            current = state(provider_id, tenant_id)
            if current.key_revoked or not authorized(request):
                return json_response(401, {"error": {"code": "simulator_credential_required"}})
            method, path = _route(simulator, request)
            current.requests.append((method, path))
            fault = _take_fault(current, method, path)
            if fault is None:
                return _answer(simulator, request, current)
            if fault.status:
                return json_response(fault.status, {"error": {"code": "simulated_failure"}})
            if fault.name == "lost_request":
                raise httpx.ReadTimeout("simulated lost request", request=request)
            if fault.name == "stale_read":
                old = SimState(objects=copy.deepcopy(fault.before or {}), counters=dict(current.counters))
                return simulator.handle(request, old)
            before = copy.deepcopy(current.objects)
            response = _answer(simulator, request, current)
            if fault.name == "stale_reads":
                current.faults.append(Fault("stale_read", "GET", ".*", fault.times, before=before))
                return response
            if fault.name == "access_removed":
                current.key_revoked = True
                return response
            if response.status_code >= 400:
                return response  # It refused the request, so there is nothing to lose.
            if fault.name == "failed_after_acting":
                return json_response(500, {"error": {"code": "simulated_failure"}})
            if fault.name == "unreadable_reply":
                return httpx.Response(200, content=b"<html>Service page</html>", headers={"content-type": "text/html"})
            raise httpx.ReadTimeout("simulated lost response", request=request)

    return httpx.MockTransport(handle)


def _answer(simulator: Simulator, request: httpx.Request, current: SimState) -> httpx.Response:
    response = simulator.handle(request, current)
    if response.status_code < 300:
        current.applied.append(_route(simulator, request))
    return response


def _route(simulator: Simulator, request: httpx.Request) -> tuple[str, str]:
    """What the request does. A provider with one address for everything, such as GraphQL, names its own."""
    named = getattr(simulator, "route", None)
    return named(request) if named else (request.method, request.url.path)


def _take_fault(current: SimState, method: str, path: str) -> Fault | None:
    for fault in current.faults:
        if fault.method == method and re.fullmatch(fault.path, path):
            if fault.name != "stale_reads":
                fault.times -= 1
            if fault.times <= 0 or fault.name == "stale_reads":
                current.faults.remove(fault)
            return fault
    return None


def json_response(status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(body).encode(), headers={"content-type": "application/json"})


def body(request: httpx.Request) -> dict[str, Any]:
    if not request.content:
        return {}
    if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        from urllib.parse import parse_qsl

        return dict(parse_qsl(request.content.decode()))
    parsed = json.loads(request.content)
    return parsed if isinstance(parsed, dict) else {"items": parsed}
