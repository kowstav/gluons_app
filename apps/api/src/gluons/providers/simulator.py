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
class SimState:
    """Mutable state of one provider for one business."""

    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    requests: list[tuple[str, str]] = field(default_factory=list)
    # Injected failures, consumed in order: (method, path regex, status, times).
    faults: list[list[Any]] = field(default_factory=list)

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


def inject_fault(provider_id: str, tenant_id: str, method: str, path_pattern: str, status: int, *, times: int = 1) -> None:
    """Make the next matching request(s) fail with `status`. Status 0 simulates a lost response
    after the simulator applied the request, which is how tests exercise ambiguous writes."""
    state(provider_id, tenant_id).faults.append([method.upper(), path_pattern, status, times])


def authorized(request: httpx.Request) -> bool:
    for name in ("authorization", "x-api-key", "x-authorization", "cj-access-token", "shippo-auth-token", "apikey",
                 "x-tts-access-token"):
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
            if not authorized(request):
                return json_response(401, {"error": {"code": "simulator_credential_required"}})
            path = request.url.path
            current.requests.append((request.method, path))
            fault = _take_fault(current, request.method, path)
            if fault is not None and fault != 0:
                return json_response(fault, {"error": {"code": "simulated_failure"}})
            response = simulator.handle(request, current)
            if fault == 0:
                raise httpx.ReadTimeout("simulated lost response", request=request)
            return response

    return httpx.MockTransport(handle)


def _take_fault(current: SimState, method: str, path: str) -> int | None:
    for fault in current.faults:
        if fault[0] == method and re.fullmatch(fault[1], path):
            fault[3] -= 1
            if fault[3] <= 0:
                current.faults.remove(fault)
            return int(fault[2])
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
