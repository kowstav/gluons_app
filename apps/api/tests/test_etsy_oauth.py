"""Etsy shop connections through the owner's own Etsy app, checked against an Etsy provider double.

The double (`httpx.MockTransport`) answers Etsy's documented token endpoint, `GET /users/me` and
`GET /users/{user_id}/shops`, and asserts the form fields, PKCE verifier and `x-api-key` Gluons sends.
These tests prove Gluons' OAuth handling: browser and provider binding of the state, PKCE, scope and
identity checks, vault storage, token refresh and the Cloud Run return. They do not prove that Etsy
accepted a real app or seller.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from gluons import vault
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.connections import etsy_oauth, google_return, health, service
from gluons.core import GluonsError, utcnow
from gluons.db.models import Connection, ConnectionSession
from gluons.db.session import tenant_tx
from test_api_foundation import signed_in_org

API = "https://api.gluons.test"
APP = {"keystring": "abcdefghijklmnop12345678", "shared_secret": "s3cr3tvalue"}
USER = 12345678
SHOP = 55501


class EtsyDouble:
    """Etsy's token, user and shop endpoints. Records each token request's grant type."""

    def __init__(self, *, scope: str = "listings_r listings_w shops_r", me_user: int = USER, shop: dict | None = None) -> None:
        self.scope, self.me_user = scope, me_user
        self.shop = shop if shop is not None else {"shop_id": SHOP, "user_id": USER, "shop_name": "Acme Prints", "is_vacation": False}
        self.grants: list[str] = []
        self.verifier: str | None = None
        self.refuse_refresh = False
        self.tokens = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.etsy.com"
        assert request.headers["x-api-key"] == f"{APP['keystring']}:{APP['shared_secret']}"
        if request.url.path == "/v3/public/oauth/token":
            form = parse_qs(request.content.decode())
            grant = form["grant_type"][0]
            self.grants.append(grant)
            assert form["client_id"] == [APP["keystring"]]
            if grant == "authorization_code":
                assert form["redirect_uri"] == [etsy_oauth.callback_url()] and form["code"] == ["etsy-code"]
                self.verifier = form["code_verifier"][0]
            else:
                assert grant == "refresh_token" and form["refresh_token"][0].startswith("refresh-")
                if self.refuse_refresh:
                    return httpx.Response(400, json={"error": "invalid_grant"})
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"{USER}.token{self.tokens}abcdefgh", "token_type": "Bearer",
                                             "expires_in": 3600, "refresh_token": f"refresh-{self.tokens}", "scope": self.scope})
        assert request.headers["Authorization"].startswith(f"Bearer {USER}.token")
        if request.url.path == "/v3/application/users/me":
            return httpx.Response(200, json={"user_id": self.me_user, "shop_id": SHOP})
        if request.url.path == f"/v3/application/users/{USER}/shops":
            return httpx.Response(200, json=self.shop) if self.shop else httpx.Response(404, json={"error": "Not found"})
        raise AssertionError(f"unexpected Etsy request {request.method} {request.url}")


@pytest.fixture
def etsy(monkeypatch):
    monkeypatch.setenv("GLUONS_KEYED_PROVIDERS", "etsy")
    monkeypatch.setenv("GLUONS_PUBLIC_API_URL", API)
    get_settings.cache_clear()
    double = EtsyDouble()
    transport = httpx.MockTransport(double)
    # Every Etsy request goes to the double, never to the network.
    for name in ("exchange", "refresh", "identify"):
        original = getattr(etsy_oauth, name)
        monkeypatch.setattr(etsy_oauth, name, lambda *args, _f=original, transport=None, **kwargs: _f(*args, transport=transport_double, **kwargs))
    transport_double = transport
    yield double
    get_settings.cache_clear()


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _start(owner) -> tuple[str, dict[str, list[str]]]:
    begun = service.begin_session(owner, "etsy", capabilities=[])
    assert begun["status"] == "requires_external_authorization" and begun["setup_url"].endswith(f"/connect/etsy/{begun['session_id']}")
    status = service.session_status(owner, begun["session_id"])
    assert status["oauth"] is True and status["redirect_uri"] == f"{API}/v1/oauth/etsy/callback"
    started = service.authorize_keyed(owner, begun["session_id"], dict(APP))
    url = urlsplit(started["authorization_url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://www.etsy.com/oauth/connect"
    assert "scope=listings_r%20listings_w%20shops_r" in url.query
    assert started["status"] == "pending" and APP["shared_secret"] not in str(started)
    return begun["session_id"], parse_qs(url.query)


def test_an_owner_app_connects_the_shop_after_consent(etsy, owner, world):
    session_id, query = _start(owner)
    assert query["client_id"] == [APP["keystring"]] and query["redirect_uri"] == [f"{API}/v1/oauth/etsy/callback"]
    assert query["response_type"] == ["code"] and query["code_challenge_method"] == ["S256"]
    result = service.oauth_callback(owner, "etsy", state=query["state"][0], code="etsy-code")
    expected = base64.urlsafe_b64encode(hashlib.sha256(etsy.verifier.encode()).digest()).decode().rstrip("=")
    assert query["code_challenge"] == [expected]
    assert result["status"] == "authorized" and result["account"]["display"] == "Acme Prints"
    with tenant_tx(world.tenant_id) as db:
        row = db.get(Connection, result["connection_id"])
        credential = vault.read(db, world.tenant_id, row.credential_ref)
        assert db.get(ConnectionSession, session_id).pkce_verifier_ref is None
    assert row.external_account_id == str(SHOP) and row.environment == "production"
    assert row.granted_scopes == ["listings_r", "listings_w", "shops_r"] and row.metadata_json["user_id"] == USER
    assert set(credential) == {"keystring", "shared_secret", "access_token", "refresh_token", "scope"}
    assert timedelta(minutes=55) < row.token_expires_at - utcnow() <= timedelta(hours=1)
    assert service.confirm_account(owner, row.id)["account_confirmed"] is True
    with pytest.raises(GluonsError) as replay:
        service.oauth_callback(owner, "etsy", state=query["state"][0], code="etsy-code")
    assert replay.value.code == "OAUTH_STATE_INVALID"


def test_the_state_is_bound_to_the_owner_browser_and_to_etsy(etsy, owner):
    _, query = _start(owner)
    for principal, provider in ((replace(owner, session_id="another-browser"), "etsy"), (owner, "gmail")):
        with pytest.raises(GluonsError) as refused:
            if provider == "gmail":
                service.callback(principal, state=query["state"][0], code="etsy-code")
            else:
                service.oauth_callback(principal, provider, state=query["state"][0], code="etsy-code")
        assert refused.value.code == "OAUTH_STATE_INVALID"
    assert etsy.grants == []
    assert service.oauth_callback(owner, "etsy", state=query["state"][0], code="etsy-code")["status"] == "authorized"


@pytest.mark.parametrize(("change", "code"), [
    ({"error": "access_denied"}, "OAUTH_DECLINED"),
    ({"scope": "listings_r shops_r"}, "SCOPE_INSUFFICIENT"),
    ({"me_user": 999}, "PROVIDER_IDENTITY_UNVERIFIED"),
    ({"shop": {}}, "PROVIDER_IDENTITY_UNVERIFIED"),
    ({"shop": {"shop_id": SHOP, "user_id": 999, "shop_name": "Not theirs"}}, "PROVIDER_IDENTITY_UNVERIFIED"),
])
def test_a_failed_consent_stores_nothing_and_ends_the_session(etsy, owner, world, change, code):
    for name in ("scope", "me_user", "shop"):
        if name in change:
            setattr(etsy, name, change[name])
    session_id, query = _start(owner)
    with pytest.raises(GluonsError) as failed:
        service.oauth_callback(owner, "etsy", state=query["state"][0], code=None if "error" in change else "etsy-code",
                               error=change.get("error"))
    assert failed.value.code == code and failed.value.details["session_id"] == session_id
    status = service.session_status(owner, session_id)
    assert status["status"] == "failed" and status["next_step"]
    with tenant_tx(world.tenant_id) as db:
        assert db.query(Connection).filter(Connection.provider == "etsy").count() == 0
        assert db.get(ConnectionSession, session_id).pkce_verifier_ref is None


def test_the_access_token_is_refreshed_before_use_and_a_refused_refresh_asks_to_reconnect(etsy, owner, world):
    _, query = _start(owner)
    connection_id = service.oauth_callback(owner, "etsy", state=query["state"][0], code="etsy-code")["connection_id"]
    with tenant_tx(world.tenant_id) as db:
        row = db.get(Connection, connection_id)
        row.token_expires_at = utcnow() + timedelta(seconds=30)
        fresh = service.get_credential(db, world.tenant_id, row)
        assert fresh["access_token"] == f"{USER}.token2abcdefgh" and fresh["refresh_token"] == "refresh-2"
        assert vault.read(db, world.tenant_id, row.credential_ref)["access_token"] == fresh["access_token"]
        assert row.token_expires_at - utcnow() > timedelta(minutes=55)
    assert etsy.grants == ["authorization_code", "refresh_token"]

    etsy.refuse_refresh = True
    with tenant_tx(world.tenant_id) as db:
        db.get(Connection, connection_id).token_expires_at = utcnow() - timedelta(seconds=1)
    assert health.check(world.tenant_id, connection_id, "etsy") == "needs_reauth"
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Connection, connection_id).status == "needs_reauth"


def test_health_rereads_the_shop_and_flags_a_different_one(etsy, owner, world):
    _, query = _start(owner)
    connection_id = service.oauth_callback(owner, "etsy", state=query["state"][0], code="etsy-code")["connection_id"]
    assert health.check(world.tenant_id, connection_id, "etsy") == "healthy"
    etsy.shop = {"shop_id": SHOP + 1, "user_id": USER, "shop_name": "Another shop"}
    etsy.me_user = USER
    with pytest.raises(GluonsError):
        service.verify_connection(owner, connection_id)
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Connection, connection_id).status == "needs_reauth"


def test_the_etsy_return_crosses_cloud_run_hosts_with_a_sealed_ticket(etsy, world, monkeypatch):
    web, api = "https://owner.gluons-demo.run.app", "https://api.gluons-demo.run.app"
    monkeypatch.setattr(get_settings(), "public_web_url", web)
    monkeypatch.setattr(get_settings(), "public_api_url", api)
    app = create_app()
    client = TestClient(app, base_url=web)
    headers = signed_in_org(client, world)
    created = client.post("/v1/connections/sessions", headers=headers, json={"provider": "etsy", "capabilities": []})
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]
    started = client.post(f"/v1/connections/sessions/{session_id}/credentials", headers=headers, json={"fields": APP})
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    etsy_return = f"{api}/v1/oauth/etsy/callback"
    back = TestClient(app, base_url=api).get(etsy_return, params={"state": state, "code": "etsy-code"}, follow_redirects=False)
    location = back.headers["location"]
    assert back.status_code == 303 and location.startswith(f"{web}/api/v1/oauth/etsy/browser-return?ticket=")
    assert "etsy-code" not in location and state not in location and etsy.grants == []
    # A Gmail ticket key cannot open an Etsy ticket.
    ticket = parse_qs(urlsplit(location).query)["ticket"][0]
    with pytest.raises(GluonsError):
        google_return.unseal(ticket)
    browser_return = location.replace("/api/v1/", "/v1/", 1)
    wrong_browser = TestClient(app, base_url=web)
    signed_in_org(wrong_browser, world)
    refused = wrong_browser.get(browser_return, follow_redirects=False)
    assert refused.headers["location"] == f"{web}/providers/etsy?connection_error=OAUTH_STATE_INVALID"
    completed = client.get(browser_return, follow_redirects=False)
    assert completed.status_code == 303 and completed.headers["location"] == f"{web}/connect/etsy/{session_id}"
    assert client.get(f"/v1/connections/sessions/{session_id}", headers=headers).json()["status"] == "authorized"
    assert etsy.grants == ["authorization_code"]


def test_etsy_is_offered_only_when_switched_on(owner, monkeypatch):
    monkeypatch.setenv("GLUONS_KEYED_PROVIDERS", "")
    get_settings.cache_clear()
    try:
        begun = service.begin_session(owner, "etsy", capabilities=[])
        assert begun["status"] == "needs_configuration"
        with pytest.raises(GluonsError) as refused:
            service.authorize_keyed(owner, begun["session_id"], dict(APP))
        assert refused.value.code == "CONNECTION_SESSION_INVALID"
    finally:
        get_settings.cache_clear()


def test_starting_again_forgets_an_abandoned_consent(etsy, owner, world):
    abandoned, _ = _start(owner)
    with tenant_tx(world.tenant_id) as db:
        row = db.get(ConnectionSession, abandoned)
        ref, row.expires_at = row.pkce_verifier_ref, utcnow() - timedelta(seconds=1)
    _start(owner)
    with tenant_tx(world.tenant_id) as db:
        row = db.get(ConnectionSession, abandoned)
        assert row.pkce_verifier_ref is None and row.status == "expired"
        with pytest.raises(GluonsError):
            vault.read(db, world.tenant_id, ref)
