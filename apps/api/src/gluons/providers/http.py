"""One way for every provider connector to reach its API.

A connection's environment decides the transport. `simulator` connections always use the offline
simulator, whatever a caller passes, so a simulator credential can never reach a real provider.
`sandbox` and `production` use the network (or a test's labelled provider double) through
`GuardedClient`, which allowlists the provider's own host and refuses writes without a gateway
permit. On top of that this adapter:

- only accepts HTTPS base URLs and relative API paths, so no input can point it elsewhere;
- treats any redirect as a failure instead of following it;
- caps response bodies while they stream, and asks for uncompressed responses;
- does not retry. It classifies the failure (with any `Retry-After`) and the gateway and job
  queue decide whether and when to retry, since only they know whether a write may have landed;
- reports provider errors by status and a short provider error code only, so customer data in a
  provider's error body never reaches receipts, logs or an assistant.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from gluons.actions import ConnectorContext, ProviderError, classify_http
from gluons.net import SAFE_METHODS, GuardedClient, ResponseTooLarge

HeaderBuilder = Callable[[dict[str, Any]], dict[str, str]]

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_PATH = re.compile(r"^/[A-Za-z0-9._~\-/%:@+,;=]*$")
_ERROR_CODE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def bearer(key: str = "api_key") -> HeaderBuilder:
    def build(credentials: dict[str, Any]) -> dict[str, str]:
        token = credentials.get("access_token") or credentials.get(key)
        if not isinstance(token, str) or not token:
            raise ProviderError("auth", "The stored credential is incomplete. Reconnect this account.")
        return {"Authorization": f"Bearer {token}"}

    return build


def retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return max(0.0, min(float(value), 3600.0)) if value else None
    except ValueError:
        return None


class _BoundedStream(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, limit: int) -> None:
        self._stream = stream
        self._limit = limit

    def __iter__(self) -> Iterator[bytes]:
        total = 0
        for chunk in self._stream:
            total += len(chunk)
            if total > self._limit:
                raise ResponseTooLarge("Provider response exceeds the permitted size.")
            yield chunk

    def close(self) -> None:
        self._stream.close()


class BoundedTransport(httpx.BaseTransport):
    """Wraps any transport so a response body larger than `limit` bytes fails while streaming."""

    def __init__(self, inner: httpx.BaseTransport, limit: int = MAX_RESPONSE_BYTES) -> None:
        self._inner = inner
        self._limit = limit

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._inner.handle_request(request)
        stream = response.stream
        assert isinstance(stream, httpx.SyncByteStream)
        return httpx.Response(status_code=response.status_code, headers=response.headers,
                              stream=_BoundedStream(stream, self._limit), extensions=response.extensions, request=request)

    def close(self) -> None:
        self._inner.close()


def check_path(path: str) -> str:
    if not _PATH.fullmatch(path) or "//" in path or any(part in (".", "..") for part in path.split("/")):
        raise ProviderError("permanent", "The provider path is not allowed.")
    return path


@dataclass(frozen=True)
class ProviderAPI:
    provider: str
    production: str
    sandbox: str | None = None
    headers: HeaderBuilder = field(default_factory=bearer)
    static_headers: tuple[tuple[str, str], ...] = ()
    # Providers with server-side idempotency (Stripe) take the gateway key in this header.
    idempotency_header: str | None = None
    timeout: float = 20.0
    max_response_bytes: int = MAX_RESPONSE_BYTES

    def __post_init__(self) -> None:
        for base in (self.production, self.sandbox):
            if base is None:
                continue
            parts = urlsplit(base)
            if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment or base.endswith("/"):
                raise ValueError(f"{self.provider} base URL must be an https origin with an optional path prefix")

    def base_url(self, environment: str) -> str:
        if environment == "sandbox":
            if self.sandbox is None:
                raise ProviderError("permanent", f"{self.provider} has no separate sandbox host; its test mode uses the same API.")
            return self.sandbox
        return self.production

    def client(self, ctx: ConnectorContext) -> GuardedClient:
        base = self.base_url(ctx.environment)
        host = urlsplit(base).hostname or ""
        inner: httpx.BaseTransport = ctx.transport or httpx.HTTPTransport(verify=True, retries=0)
        if ctx.environment == "simulator":
            from gluons.providers import simulator

            inner = simulator.transport(self.provider, ctx.tenant_id)
        return GuardedClient((host,), transport=BoundedTransport(inner, self.max_response_bytes), timeout=self.timeout)

    def call(
        self,
        ctx: ConnectorContext,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        content: bytes | None = None,
        idempotency_key: str | None = None,
        headers: dict[str, str] | None = None,
        read_only: bool = False,
        allow_404: bool = False,
    ) -> Any:
        """Returns parsed JSON (or None for 204 and allowed 404s). Raises a classified ProviderError.

        `content` sends exact bytes, for providers that sign the body (TikTok Shop); the caller sets its
        content type and must not also pass `json` or `data`.
        """
        if content is not None and (json is not None or data is not None):
            raise ValueError("content cannot be combined with json or data")
        method = method.upper()
        url = self.base_url(ctx.environment) + check_path(path)
        request_headers = {"Accept-Encoding": "identity", **dict(self.static_headers), **self.headers(ctx.credentials()),
                           **(headers or {})}
        if idempotency_key and self.idempotency_header:
            request_headers[self.idempotency_header] = idempotency_key
        writes = method not in SAFE_METHODS and not read_only
        client = self.client(ctx)
        try:
            response = client.request(method, url, json=json, params=params, data=data, content=content,
                                      headers=request_headers, read_only=read_only)
        except httpx.ConnectError as exc:
            raise ProviderError("retryable", f"{self.provider} could not be reached.") from exc
        except httpx.TimeoutException as exc:
            # A write may have landed before the timeout. Never reissue it blindly.
            raise ProviderError("ambiguous" if writes else "retryable", f"{self.provider} did not answer in time.") from exc
        except ResponseTooLarge as exc:
            raise ProviderError("ambiguous" if writes else "permanent", f"{self.provider} sent a response larger than allowed.") from exc
        except httpx.TransportError as exc:
            raise ProviderError("ambiguous" if writes else "retryable", f"{self.provider} connection failed mid-request.") from exc
        finally:
            client.close()
        status = response.status_code
        if 300 <= status < 400:
            # Redirects are never followed. For a write it is unknown whether anything happened.
            raise ProviderError("ambiguous" if writes else "permanent", f"{self.provider} answered with an unexpected redirect ({status}).",
                                status=status)
        if status == 404 and allow_404:
            return None
        if status >= 400:
            error = classify_http(status, error_code(response))
            error.retry_after = retry_after(response)
            if error.kind == "ambiguous" and not writes:
                error.kind = "retryable"
            raise error
        if status == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError("ambiguous" if writes else "retryable", f"{self.provider} returned an unreadable response.") from exc


def error_code(response: httpx.Response) -> str:
    """A short provider error code such as `card_declined`, never the provider's message text."""
    try:
        body = response.json()
    except ValueError:
        return ""
    candidates: list[Any] = []
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            candidates += [error.get("code"), error.get("type")]
        elif isinstance(error, str):
            candidates.append(error)
        candidates += [body.get("code"), body.get("type")]
        errors = body.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            candidates += [errors[0].get("code")]
    for candidate in candidates:
        if isinstance(candidate, str | int) and _ERROR_CODE.fullmatch(str(candidate)):
            return str(candidate)
    return ""
