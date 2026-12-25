"""The second-assistant check itself, run over real sockets with the official client. No assistant app is involved."""
from __future__ import annotations

import importlib.util
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn

from gluons import discovery_sessions
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.oauth import service as oauth
from test_assistant_oauth import issue

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/second_assistant.py"
spec = importlib.util.spec_from_file_location("second_assistant", SCRIPT)
second = importlib.util.module_from_spec(spec)
spec.loader.exec_module(second)


@pytest.fixture
def server(database, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(get_settings(), "public_api_url", f"http://127.0.0.1:{port}")
    running = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    for _ in range(200):
        if running.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    running.should_exit = True
    thread.join(timeout=10)


def owner_says(world, approve):
    """Stands in for the owner's browser: opens the page, decides, and follows the way back."""
    def open_page(address):
        page = httpx.get(address, follow_redirects=False)
        request = parse_qs(urlsplit(page.headers["location"]).query)["request_id"][0]
        decided = oauth.consent(world.owner, request, approve=approve)
        threading.Thread(target=lambda: httpx.get(decided["redirect_url"]), daemon=True).start()
    return open_page


def test_a_second_client_signs_in_sees_the_open_plan_and_is_removed_alone(world, server):
    _, _, first = issue(world)
    discovery_sessions.start(replace(world.owner, session_id="browser"))
    token = second.sign_in(server, owner_says(world, True))
    result = second.check(server, token)
    assert result["tools"] > 70 and result["every_tool_says_what_it_reaches"] and result["business_named"]
    assert result["saved_work_found"] == 1 and result["saved_work_opened"] == {"business_plan": True}
    assert result["write_refused_without_permission"] and result["owner_page_offered"]
    assert "Acme" not in str(result) and token not in str(result), "the result can be shared"
    binding = oauth.resolve_access_token(token).binding_id
    oauth.revoke_binding(world.owner, binding)
    assert not second.still_connected(server, token) and second.still_connected(server, first["access_token"])


def test_a_refusal_ends_the_check(world, server):
    with pytest.raises(second.CheckFailed, match="didn't approve"):
        second.sign_in(server, owner_says(world, False))


@pytest.mark.parametrize("address", ["http://api.example.com/mcp", "https://api.example.com/", "https://api.example.com/mcp?token=x", "https://me@api.example.com/mcp"])
def test_an_unsafe_address_is_refused_before_anything_is_sent(address):
    with pytest.raises(second.CheckFailed):
        second.sign_in(address, lambda page: pytest.fail("opened a page"))
