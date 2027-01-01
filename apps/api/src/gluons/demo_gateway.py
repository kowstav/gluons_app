"""One public address for the demo: the website, its API, the plugin and the plugin's sign-in.

An assistant needs a single HTTPS address, and a tunnel gives only one. This passes each request to the
local website or the local API and changes nothing else. It keeps the Host header, because the plugin server
refuses requests that name any other host. Demo only: scripts/public_demo.py is the one caller.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Mapping

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

# Only what a visitor or an assistant needs. API docs, readiness and webhooks stay on this computer.
PLUGIN_PATHS = ("/mcp", "/health", "/oauth/register", "/oauth/authorize", "/oauth/token", "/oauth/revoke",
                "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource",
                "/.well-known/oauth-protected-resource/mcp")
# Headers that belong to one connection, not to the message (RFC 9110, section 7.6.1).
PER_CONNECTION = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
                            "te", "trailer", "transfer-encoding", "upgrade"})
# What a visitor claims about their own address is never passed on.
REWRITTEN = PER_CONNECTION | {"x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip"}
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def destination(path: str) -> tuple[str, str] | None:
    """Which local service answers a path, and under which path. None means nothing public lives there."""
    if path in PLUGIN_PATHS:
        return "api", path
    if path.startswith("/api/v1/"):
        return "api", path.removeprefix("/api")
    # Neither service may be reached by a path that is spelled to look like something else.
    if path.startswith("/api/") or ".." in path.split("/"):
        return None
    return "web", path


def caller(headers: Mapping[str, str], peer: str) -> str:
    """The visitor's own address, which the demo's limits count by. Cloudflare writes it in a header of its own
    and replaces whatever a visitor sent there. Without the tunnel it is the connection itself."""
    return headers.get("cf-connecting-ip", "").strip()[:64] or peer


def create(api: str, web: str, *, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    # The bare transport, not an httpx client: a client keeps cookies, which would sign one visitor in as another, and
    # adds headers of its own.
    transport = transport or httpx.AsyncHTTPTransport(limits=httpx.Limits(max_connections=200))
    timeout = httpx.Timeout(90, connect=5).as_dict()
    origins = {"api": api.rstrip("/"), "web": web.rstrip("/")}

    async def forward(request: Request) -> Response:
        target = destination(request.url.path)
        if target is None:
            return PlainTextResponse("Not found", status_code=404)
        service, path = target
        # An assistant may ask to wait here for news, and Gluons never sends any. Cloudflare's temporary addresses hold such an
        # answer back, so the assistant would wait for nothing. The protocol lets a server say no. Without a sign-in the
        # plugin answers itself, because that is how an assistant finds out where to sign in.
        if path == "/mcp" and request.method == "GET" and "authorization" in request.headers:
            return PlainTextResponse("Gluons sends no events. Use POST.", status_code=405, headers={"Allow": "POST"})
        headers = [(k, v) for k, v in request.headers.raw if k.decode("latin-1") not in REWRITTEN]
        headers += [(b"x-forwarded-for", caller(request.headers, request.client.host if request.client else "unknown").encode("latin-1")),
                    (b"x-forwarded-proto", b"https")]
        query = f"?{request.url.query}" if request.url.query else ""
        has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
        outgoing = httpx.Request(request.method, f"{origins[service]}{path}{query}", headers=headers,
                                 content=request.stream() if has_body else None, extensions={"timeout": timeout})
        try:
            answer = await transport.handle_async_request(outgoing)
        except httpx.HTTPError:
            return PlainTextResponse("The demo is starting or has stopped. Try again in a moment.", status_code=502)

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in answer.aiter_raw():
                    yield chunk
            finally:
                await answer.aclose()

        response = StreamingResponse(body(), status_code=answer.status_code)
        # Repeated headers matter: sign-in sets two cookies.
        response.raw_headers = [(k.lower(), v) for k, v in answer.headers.raw if k.lower().decode() not in PER_CONNECTION]
        return response

    return Starlette(routes=[Route("/{path:path}", forward, methods=METHODS)])
