"""Check that a second assistant can connect to the same business, see the same work and be removed by itself.

It signs in the way ChatGPT or Claude does: discovery, registration, PKCE and the owner's own consent page. It asks for
read access only, changes nothing, and prints a result without tokens, names or the content of any plan.

    python scripts/second_assistant.py https://<api-host>/mcp --label "staging, second client"

This is a real client of the protocol. It says nothing about how a particular assistant app behaves.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import sys
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import anyio
import httpx
import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

NAME = "Second assistant check"
WAIT_SECONDS = 300


class CheckFailed(RuntimeError):
    pass


def _origin(url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost")
    if parts.path != "/mcp" or parts.query or parts.username or (parts.scheme != "https" and not local):
        raise CheckFailed("Give the assistant address: https://<api-host>/mcp")
    return f"{parts.scheme}://{parts.netloc}"


class _Return(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        query = {key: values[0] for key, values in parse_qs(urlsplit(self.path).query).items()}
        if "state" in query:
            self.server.answer = query  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"You can close this page and go back to the terminal.")

    def log_message(self, *args: Any) -> None:
        """The request line holds a sign-in code, so it is never logged."""


def sign_in(url: str, open_page: Callable[[str], Any] = webbrowser.open) -> str:
    """Returns a read-only access token after the owner says yes in Gluons Web."""
    origin = _origin(url)
    with httpx.Client(timeout=20) as http, HTTPServer(("127.0.0.1", 0), _Return) as server:
        meta = http.get(f"{origin}/.well-known/oauth-authorization-server").raise_for_status().json()
        if any(urlsplit(meta[key]).netloc != urlsplit(origin).netloc for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint")):
            raise CheckFailed("The sign-in addresses belong to another site.")
        redirect = f"http://127.0.0.1:{server.server_port}/done"
        client = http.post(meta["registration_endpoint"], json={"client_name": NAME, "redirect_uris": [redirect]}).raise_for_status().json()["client_id"]
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        open_page(meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": client, "redirect_uri": redirect, "scope": "gluons.read", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": url}))
        server.timeout, server.answer = WAIT_SECONDS, None  # type: ignore[attr-defined]
        server.handle_request()
        answer = server.answer  # type: ignore[attr-defined]
        if not answer or not secrets.compare_digest(answer["state"], state) or "code" not in answer:
            raise CheckFailed("The owner didn't approve, or the answer didn't belong to this check.")
        return http.post(meta["token_endpoint"], data={"grant_type": "authorization_code", "code": answer["code"], "redirect_uri": redirect,
                                                       "client_id": client, "code_verifier": verifier, "resource": url}).raise_for_status().json()["access_token"]


def _content(result: Any) -> dict[str, Any]:
    text = result.content[0].text if result.content else "{}"
    return result.structured_content or json.loads(text[text.index("{"):])


async def _look(url: str, token: str) -> dict[str, Any]:
    async with (httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http,
                Client(streamable_http_client(url, http_client=http)) as client):
        tools = (await client.list_tools()).tools
        entry = _content(await client.call_tool("start_here", {"request": "continue"}))
        reads = {}
        for item in entry["saved"][:3]:
            answer = await client.call_tool(item["tool"], item["arguments"])
            reads[item["kind"]] = not answer.is_error
        refused = await client.call_tool("start_workflow_setup", {"intent": "delegate_workflow", "idempotency_key": f"check-{secrets.token_hex(8)}"})
        denial = _content(refused) if refused.is_error else {}
        return {
            "tools": len(tools),
            "every_tool_says_what_it_reaches": all(tool.annotations and tool.annotations.open_world_hint is not None for tool in tools),
            "business_named": bool(entry["business"]["name"]),
            "saved_work_found": len(entry["saved"]), "saved_work_opened": reads,
            "write_refused_without_permission": denial.get("code") == "FORBIDDEN",
            "owner_page_offered": str((denial.get("details") or {}).get("owner_url", "")).startswith("http"),
        }


def check(url: str, token: str) -> dict[str, Any]:
    _origin(url)
    return anyio.run(_look, url, token)


def still_connected(url: str, token: str) -> bool:
    status = httpx.post(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, timeout=20).status_code
    return status != 401


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="https://<api-host>/mcp")
    parser.add_argument("--label", required=True, help="where this ran, such as 'staging, second client'")
    args = parser.parse_args(argv)
    try:
        token = sign_in(args.url)
        result = check(args.url, token)
        input(f"Now remove '{NAME}' in Gluons, under Team & security. Then press Enter. ")
        result["removed_at_once"] = not still_connected(args.url, token)
    except (CheckFailed, httpx.HTTPError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    passed = all(value for key, value in result.items() if key not in ("saved_work_found", "saved_work_opened")) and all(result["saved_work_opened"].values())
    print(json.dumps({"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "label": args.label, "client": "official MCP SDK", "passed": passed, **result}, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
