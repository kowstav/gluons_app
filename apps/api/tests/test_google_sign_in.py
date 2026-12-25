"""The Google sign-in routes end to end. A local key and an HTTP double stand in for Google, so this
is not evidence that Google accepts the configuration."""
from __future__ import annotations

from datetime import timedelta
from functools import partial
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from gluons import external_identity_links, google_identity, identity
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.core import new_id, utcnow
from gluons.db.models import IdentitySession, User
from gluons.db.session import public_tx
from gluons.net import GuardedClient
from helpers import PASSWORD, World
from test_core_identity import last_mail
from test_google_identity_protocol import CLIENT, claims, signed, transport_for

ROOT = "/v1/auth/google"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def google(monkeypatch):
    """Switches the feature on and answers as Google would for whoever `person` is."""
    class Google:
        person = {"sub": "subject", "email": "owner@example.com"}
        codes: list[str] = []
        nonce = ""

    fake = Google()
    fake.person = {"sub": new_id("subject"), "email": "owner@example.com"}
    fake.codes = []
    keys = transport_for(KEY)

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url) == google_identity.JWKS_URL:
            return keys.handle_request(request)
        form = parse_qs(request.content.decode())
        fake.codes.append(form["code"][0])
        assert form["client_secret"] == ["synthetic-secret"]
        return httpx.Response(200, json={"id_token": signed(KEY, claims(fake.nonce) | fake.person)})

    monkeypatch.setattr(google_identity, "GuardedClient",
                        lambda hosts, transport=None, timeout=10: GuardedClient(hosts, transport=httpx.MockTransport(answer), timeout=timeout))
    settings = google_identity.GoogleSignInSettings(google_sign_in_enabled=True, google_sign_in_client_id=CLIENT,
                                                    google_sign_in_client_secret="synthetic-secret")  # noqa: S106
    monkeypatch.setattr(google_identity, "sign_in_settings", lambda: settings)
    return fake


def browser(email: str | None = None) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    if email:
        issued = identity.login(email, PASSWORD)
        client.cookies.set(get_settings().session_cookie_name, issued.token)
        client.headers["X-CSRF-Token"] = issued.csrf_token
    return client


def go_to_google(client: TestClient, google, path: str = "/start") -> str:
    started = client.post(f"{ROOT}{path}")
    assert started.status_code == 200, started.text
    query = parse_qs(urlsplit(started.json()["authorization_url"]).query)
    assert query["scope"] == ["openid email profile"] and query["client_id"] == [CLIENT]
    google.nonce = query["nonce"][0]
    return query["state"][0]


def come_back(client: TestClient, state: str, **query) -> str:
    response = client.get(f"{ROOT}/callback", params={"state": state, **(query or {"code": "synthetic-code"})})
    assert response.status_code == 303 and response.headers["cache-control"] == "no-store"
    location = response.headers["location"]
    assert location.startswith(get_settings().public_web_url)
    return location.removeprefix(get_settings().public_web_url)


def test_everything_is_closed_until_it_is_switched_on(world):
    client = browser(world.email)
    assert client.get(ROOT).json() == {"available": False}
    assert client.post(f"{ROOT}/start").status_code == 404
    assert client.post(f"{ROOT}/link").status_code == 404
    assert client.get(f"{ROOT}/callback", params={"state": "s" * 43, "code": "c"}).headers["location"].endswith("google_error=NOT_FOUND")


def test_the_gmail_client_alone_does_not_switch_it_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "google_client_id", "gmail-client")
    monkeypatch.setattr(get_settings(), "google_client_secret", "gmail-secret")
    for partly in ({"google_sign_in_enabled": True}, {"google_sign_in_client_id": "x", "google_sign_in_client_secret": "y"}):
        settings = google_identity.GoogleSignInSettings(**partly)
        monkeypatch.setattr(google_identity, "sign_in_settings", partial(lambda value: value, settings))
        assert google_identity.sign_in_client() is None


def test_an_owner_links_google_then_signs_in_with_it(world, google):
    client = browser(world.email)
    assert come_back(client, go_to_google(client, google, "/link")) == "/security?google=linked"
    assert "can now sign in" in last_mail(world.email)["body"]
    assert client.get(f"{ROOT}/link").json()["link"]["last_used_at"] is None
    fresh = browser()
    assert come_back(fresh, go_to_google(fresh, google)) == "/?google=signed_in"
    session = fresh.get("/v1/auth/session").json()
    assert session["user"]["id"] == world.user_id and session["second_factor"] is False
    with public_tx() as db:
        assert db.scalar(select(IdentitySession.authentication_method).where(
            IdentitySession.user_id == world.user_id).order_by(IdentitySession.created_at.desc()).limit(1)) == "google"


def test_a_matching_email_never_links_or_creates_an_account(world, google):
    google.person["email"] = world.email
    with public_tx() as session:
        before = session.scalar(select(func.count()).select_from(User))
    client = browser()
    assert come_back(client, go_to_google(client, google)) == "/login?google_error=GOOGLE_NOT_LINKED"
    assert client.get("/v1/auth/session").status_code == 401
    with public_tx() as session:
        assert session.scalar(select(func.count()).select_from(User)) == before


def test_one_google_account_cannot_be_claimed_by_a_second_owner(world, google):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    other = World.create("Second Claim")
    rival = browser(other.email)
    assert come_back(rival, go_to_google(rival, google, "/link")) == "/security?google_error=IDENTITY_LINK_INVALID"
    assert rival.get(f"{ROOT}/link").json()["link"] is None


def test_google_does_not_skip_the_authenticator(world, google):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    with public_tx() as session:
        session.get(User, world.user_id).mfa_enabled_at = utcnow()
    fresh = browser()
    come_back(fresh, go_to_google(fresh, google))
    assert fresh.get("/v1/auth/session").json()["mfa_pending"] is True


def test_the_answer_works_once_and_only_in_the_browser_that_asked(world, google):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    asked, elsewhere = browser(), browser()
    state = go_to_google(asked, google)
    assert come_back(elsewhere, state) == "/login?google_error=IDENTITY_INTENT_INVALID"
    assert come_back(asked, state) == "/?google=signed_in"
    asked.cookies.delete(get_settings().session_cookie_name)
    assert come_back(asked, state) == "/login?google_error=IDENTITY_INTENT_INVALID"
    assert google.codes == ["synthetic-code"] * 2


def test_stopping_at_google_changes_nothing_and_never_calls_it(world, google):
    client = browser(world.email)
    assert come_back(client, go_to_google(client, google, "/link"), error="access_denied") == "/security?google_error=GOOGLE_DECLINED"
    assert google.codes == [] and client.get(f"{ROOT}/link").json()["link"] is None


def test_a_signed_out_cookie_does_not_block_signing_in(world, google):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    stale = browser(world.email)
    identity.logout(stale.cookies[get_settings().session_cookie_name])
    assert come_back(stale, go_to_google(stale, google)) == "/?google=signed_in"


def test_linking_needs_a_recent_sign_in_and_unlinking_ends_access(world, google):
    old = browser(world.email)
    with public_tx() as session:
        session.scalar(select(IdentitySession).where(IdentitySession.user_id == world.user_id)).created_at = utcnow() - timedelta(minutes=30)
    assert old.post(f"{ROOT}/link").json()["error"]["code"] == "SIGN_IN_AGAIN"
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    assert client.request("DELETE", f"{ROOT}/link").json() == {"link": None}
    assert "removed" in last_mail(world.email)["subject"]
    fresh = browser()
    assert come_back(fresh, go_to_google(fresh, google)) == "/login?google_error=GOOGLE_NOT_LINKED"


def test_separate_web_and_api_hosts_carry_the_answer_to_the_web_address_first(world, google, monkeypatch):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    monkeypatch.setattr(get_settings(), "public_web_url", "https://gluons-web.example.run.app")
    fresh = browser()
    state = go_to_google(fresh, google)
    # The provider returns to the API host, where this browser holds no cookies.
    ticket = come_back(browser(), state)
    assert ticket.startswith("/api/v1/auth/google/browser-return?ticket=") and state not in ticket
    finished = fresh.get(ticket.removeprefix("/api"))
    assert finished.headers["location"] == "https://gluons-web.example.run.app/?google=signed_in"
    tampered = fresh.get(f"{ROOT}/browser-return", params={"ticket": "x" * 80})
    assert tampered.headers["location"].endswith("/login?google_error=OAUTH_STATE_INVALID")


def test_a_link_can_be_removed_after_the_feature_is_switched_off(world, google, monkeypatch):
    client = browser(world.email)
    come_back(client, go_to_google(client, google, "/link"))
    monkeypatch.setattr(google_identity, "sign_in_client", lambda: None)
    assert client.get(f"{ROOT}/link").json()["link"] is not None
    assert client.request("DELETE", f"{ROOT}/link").status_code == 200
    assert external_identity_links.linked(world.user_id) is None
