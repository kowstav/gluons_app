"""The public demo's one address, over real sockets: what it opens, what it keeps closed and whom its limits count."""
from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from gluons import demo_gateway
from gluons.config import Settings, validate_for_environment

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/public_demo.py"
spec = importlib.util.spec_from_file_location("public_demo", SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


@contextmanager
def serving(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", proxy_headers=False))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    for _ in range(200):
        if running.started:
            break
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        running.should_exit = True
        thread.join(timeout=10)


def echo(name):
    async def answer(request: Request) -> Response:
        body = await request.body()
        said = {"service": name, "method": request.method, "path": request.url.path, "query": request.url.query, "size": len(body),
                "headers": [[k.decode("latin-1"), v.decode("latin-1")] for k, v in request.headers.raw]}
        response = Response(json.dumps(said), media_type="application/json", status_code=201)
        response.raw_headers += [(b"set-cookie", b"session=one; Path=/"), (b"set-cookie", b"csrf=two; Path=/")]
        return response
    return Starlette(routes=[Route("/{path:path}", answer, methods=demo_gateway.METHODS)])


@pytest.fixture(scope="module")
def gateway():
    with serving(echo("api")) as api, serving(echo("web")) as web, serving(demo_gateway.create(api, web)) as address:
        yield address


@pytest.mark.parametrize(("path", "service", "arrives"), [
    ("/mcp", "api", "/mcp"), ("/oauth/token", "api", "/oauth/token"), ("/oauth/register", "api", "/oauth/register"),
    ("/.well-known/oauth-protected-resource/mcp", "api", "/.well-known/oauth-protected-resource/mcp"),
    ("/api/v1/session", "api", "/v1/session"), ("/", "web", "/"), ("/try", "web", "/try"), ("/assistant-consent", "web", "/assistant-consent"),
    ("/.well-known/apple-app-site-association", "web", "/.well-known/apple-app-site-association"),
    # These exist on the API, and the website answers for them instead, so they are not public.
    ("/docs", "web", "/docs"), ("/openapi.json", "web", "/openapi.json"), ("/ready", "web", "/ready"), ("/v1/session", "web", "/v1/session"),
    ("/webhooks/gmail", "web", "/webhooks/gmail"), ("/mcp/", "web", "/mcp/"), ("/oauth/gmail/callback", "web", "/oauth/gmail/callback"),
])
def test_each_path_reaches_one_service(gateway, path, service, arrives):
    answer = httpx.post(f"{gateway}{path}?a=1%202", content=b"x" * 70_000)
    said = answer.json()
    assert (answer.status_code, said["service"], said["path"], said["query"], said["size"]) == (201, service, arrives, "a=1%202", 70_000)


@pytest.mark.parametrize("path", ["/api/", "/api/health", "/api/v2/x"])
def test_other_api_paths_are_closed(gateway, path):
    assert httpx.get(gateway + path).status_code == 404


def test_waiting_for_news_is_declined_and_asking_where_to_sign_in_is_not(gateway):
    signed_in = {"Authorization": "Bearer t", "Accept": "text/event-stream"}
    refused = httpx.get(gateway + "/mcp", headers=signed_in)
    assert (refused.status_code, refused.headers["allow"]) == (405, "POST")
    for answer in (httpx.get(gateway + "/mcp", headers={"Accept": "text/event-stream"}), httpx.post(gateway + "/mcp", headers=signed_in, content=b"{}"),
                   httpx.get(gateway + "/login", headers=signed_in)):
        assert answer.status_code == 201, "these still reach the service"


def test_the_host_is_kept_and_a_visitor_cannot_choose_the_address_they_are_counted_by(gateway):
    said = httpx.post(gateway + "/mcp", headers={"Host": "demo.example", "X-Forwarded-For": "9.9.9.9", "Forwarded": "for=9.9.9.9",
                                                 "X-Real-IP": "9.9.9.9", "Authorization": "Bearer t"}).json()
    headers = {}
    for name, value in said["headers"]:
        headers.setdefault(name, []).append(value)
    assert headers["host"] == ["demo.example"] and headers["authorization"] == ["Bearer t"]
    assert headers["x-forwarded-for"] == ["127.0.0.1"] and headers["x-forwarded-proto"] == ["https"]
    assert "forwarded" not in headers and "x-real-ip" not in headers
    behind = httpx.get(gateway + "/mcp", headers={"CF-Connecting-IP": "203.0.113.7"}).json()
    assert ["x-forwarded-for", "203.0.113.7"] in behind["headers"]


def test_one_visitors_sign_in_never_reaches_another(gateway):
    assert "session=one" in httpx.post(gateway + "/api/v1/demo/sign-in").headers["set-cookie"]
    for path in ("/api/v1/session", "/try", "/mcp"):
        assert not [value for name, value in httpx.get(gateway + path).json()["headers"] if name == "cookie"], path
    assert ["cookie", "session=mine"] in httpx.get(gateway + "/api/v1/session", headers={"Cookie": "session=mine"}).json()["headers"]


def test_nothing_is_added_that_the_visitor_did_not_ask_for(gateway):
    with socket.create_connection(("127.0.0.1", int(gateway.rsplit(":", 1)[1]))) as plain:
        plain.sendall(b"GET /try HTTP/1.1\r\nHost: demo.example\r\nX-Note: caf\xe9\r\nConnection: close\r\n\r\n")
        answer = b""
        while chunk := plain.recv(65536):
            answer += chunk
    said = json.loads(answer[answer.index(b"{"):answer.rindex(b"}") + 1])
    assert sorted(said["headers"]) == [["host", "demo.example"], ["x-forwarded-for", "127.0.0.1"], ["x-forwarded-proto", "https"], ["x-note", "caf\xe9"]]


def test_both_sign_in_cookies_and_an_empty_answer_come_back_whole(gateway):
    assert httpx.get(gateway + "/api/v1/demo/sign-in").headers.get_list("set-cookie") == ["session=one; Path=/", "csrf=two; Path=/"]
    head = httpx.head(gateway + "/try")
    assert head.status_code == 201 and head.content == b""


def test_a_stopped_service_is_said_plainly():
    with serving(demo_gateway.create("http://127.0.0.1:9", "http://127.0.0.1:9")) as address:
        answer = httpx.get(address + "/try")
    assert answer.status_code == 502 and "Try again" in answer.text


@pytest.mark.parametrize("url", ["http://demo.example", "https://", "https://demo.example/mcp", "https://me@demo.example", "https://demo.example?x=1", "demo.example"])
def test_only_a_plain_https_address_is_accepted(url):
    with pytest.raises(SystemExit):
        launcher.public_origin(url)


def test_the_demo_starts_with_new_keys_and_nothing_from_the_owners_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("GLUONS_DATABASE_URL", "postgresql://real")
    monkeypatch.setenv("GLUONS_STRIPE_CLIENT_SECRET", "real")
    monkeypatch.setenv("OPENAI_API_KEY", "real")
    one, two = (launcher.demo_environment("https://demo.example", tmp_path) for _ in range(2))
    assert not {"GLUONS_DATABASE_URL", "GLUONS_STRIPE_CLIENT_SECRET", "OPENAI_API_KEY"} & set(one)
    assert one["GLUONS_SIGNING_KEY_B64"] != two["GLUONS_SIGNING_KEY_B64"] and one["GLUONS_VAULT_KEK_B64"] != two["GLUONS_VAULT_KEK_B64"]
    assert one["GLUONS_DEMO_BIND"] == "127.0.0.1", "only the gateway is reachable, and only through the tunnel"
    monkeypatch.undo()
    names = {name.removeprefix("GLUONS_").lower(): value for name, value in one.items() if name.startswith("GLUONS_")}
    validate_for_environment(Settings(_env_file=None, **{k: v for k, v in names.items() if k in Settings.model_fields}))


def test_the_tunnel_address_is_read_from_its_log(tmp_path):
    log = tmp_path / "tunnel.log"
    log.write_text("INF Requesting new quick Tunnel on trycloudflare.com...\nINF |  https://calm-blue-tree-1.trycloudflare.com  |\n")
    assert launcher.tunnel_address(log, launcher.Services(tmp_path)) == "https://calm-blue-tree-1.trycloudflare.com"


def address_book(*replies):
    """Stands in for Cloudflare's lookup service: one reply each time it is asked, then the last one again."""
    waiting = list(replies)

    async def answer(request: Request) -> Response:
        return Response(waiting.pop(0) if len(waiting) > 1 else waiting[0], media_type="application/dns-json")
    return Starlette(routes=[Route("/dns", answer)])


@pytest.mark.parametrize(("reply", "expected"), [
    (b'{"Status":0,"Answer":[{"type":1,"data":"104.16.230.132"}]}', True), (b'{"Status":3,"Authority":[{"type":6}]}', False),
    (b'{"Status":0}', False), (b"<html>sign in to this wifi</html>", False)])
def test_a_name_counts_only_once_it_has_an_address(reply, expected):
    with serving(address_book(reply)) as book:
        assert launcher.listed("calm-blue-tree-1.trycloudflare.com", f"{book}/dns?name=") is expected


def test_a_lookup_that_cannot_be_reached_is_not_an_answer():
    assert launcher.listed("calm-blue-tree-1.trycloudflare.com", "http://127.0.0.1:9/dns?name=") is False


def test_nobody_here_asks_for_the_address_before_it_exists(tmp_path, monkeypatch):
    steps, listings, openings = [], iter([False, False, True]), iter([False, True])
    monkeypatch.setattr(launcher, "listed", lambda host: steps.append(f"listed {host}") or next(listings))
    monkeypatch.setattr(launcher, "answers", lambda url: steps.append(f"open {url}") or next(openings))
    assert launcher.wait_until_open("https://calm.example", launcher.Services(tmp_path), pause=0) is True
    assert steps == ["listed calm.example"] * 3 + ["open https://calm.example/health"] * 2


def test_waiting_for_the_address_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "listed", lambda host: False)
    monkeypatch.setattr(launcher, "answers", lambda url: pytest.fail("asked too early"))
    assert launcher.wait_until_open("https://calm.example", launcher.Services(tmp_path), tries=3, pause=0) is False
