"""Owner key connections, checked against provider doubles.

Every provider here is answered by a labelled provider double (`httpx.MockTransport`) that mimics the
documented identity request and response, and asserts the method, host, path and auth header Gluons
sends. These tests prove Gluons' flow: owner-only entry in the browser, field checks, vault storage,
account confirmation, honest environments, duplicate refusal, health re-checks and disconnection. They
do not prove that any provider accepted a real key.
"""
from __future__ import annotations

import base64
import json
from dataclasses import replace
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from gluons import provider_webhooks, vault
from gluons.authz import Role
from gluons.config import get_settings
from gluons.connections import health, keyed, service
from gluons.core import GluonsError
from gluons.db.models import AuditEvent, Connection
from gluons.db.session import tenant_tx
from gluons.providers import catalog, webhooks

PADDLE_LIVE = "pdl_live_apikey_" + "a1" * 13 + "_" + "B" * 22 + "_" + "c1D"
PADDLE_SANDBOX = PADDLE_LIVE.replace("pdl_live_", "pdl_sdbx_")
SELLER = "slr_" + "0123456789abcdefghijklmnop"
CJ_KEY = "CJ0000001@api@" + "0" * 32
GHOST_KEY = "6512f0c3a1b2c3d4e5f60718:" + "ab" * 32


def _json(body: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def _paddle(request: httpx.Request) -> httpx.Response:
    key = request.headers["Authorization"].removeprefix("Bearer ")
    assert request.url.path == "/" and request.headers["Paddle-Version"] == "1"
    environment = "production" if key.startswith("pdl_live_") else "sandbox"
    assert request.url.host == ("api.paddle.com" if environment == "production" else "sandbox-api.paddle.com")
    return _json({"data": {"api": {"name": "Paddle API", "environment": environment},
                           "caller": {"auth_type": "api_key", "account": {"id": SELLER, "name": "Acme Digital"},
                                      "permissions": ["transaction.write", "subscription.read", "subscription.write"]}}})


def _razorpay(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path, request.url.params["count"]) == ("api.razorpay.com", "/v1/payments", "1")
    expected = base64.b64encode(b"rzp_live_A1b2C3d4E5f6G7:" + b"s" * 24).decode()
    assert request.headers["Authorization"] == f"Basic {expected}"
    return _json({"entity": "collection", "count": 0, "items": []})


def _calcom(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.cal.com", "/v2/me")
    assert request.headers["Authorization"] == "Bearer cal_live_" + "a" * 32
    return _json({"status": "success", "data": {"id": 4242, "username": "acme", "name": "Acme Studio",
                                                "email": "owner@example.test", "timeZone": "Asia/Kolkata"}})


def _klaviyo(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("a.klaviyo.com", "/api/accounts")
    assert request.headers["Authorization"] == "Klaviyo-API-Key pk_" + "a" * 34 and request.headers["revision"]
    return _json({"data": [{"type": "account", "id": "AbC123",
                            "attributes": {"contact_information": {"organization_name": "Acme Foods"}, "test_account": False}}]})


def _ghost(request: httpx.Request) -> httpx.Response:
    assert request.url.host == "blog.acme.example" and request.headers["Authorization"].startswith("Ghost ")
    if request.url.path == "/ghost/api/admin/site/":
        return _json({"site": {"title": "Acme Journal", "url": "https://blog.acme.example/", "version": "5.0"}})
    assert request.url.path == "/ghost/api/admin/posts/" and request.url.params["limit"] == "1"
    return _json({"posts": [{"id": "6512f0c3a1b2c3d4e5f60799"}], "meta": {}})


def _cj(request: httpx.Request, *, sandbox: bool = False) -> httpx.Response:
    assert request.url.host == "developers.cjdropshipping.com"
    if request.url.path.endswith("/authentication/getAccessToken"):
        assert json.loads(request.content) == {"apiKey": CJ_KEY} and "CJ-Access-Token" not in request.headers
        return _json({"code": 200, "result": True, "message": "Success",
                      "data": {"openId": 1234567890123, "accessToken": "cj-token", "refreshToken": "cj-refresh"}})
    assert request.url.path.endswith("/setting/get") and request.headers["CJ-Access-Token"] == "cj-token"
    return _json({"code": 200, "result": True, "data": {"openId": 1234567890123, "openName": "Acme Sourcing",
                                                         "openEmail": "owner@example.test", "isSandbox": sandbox}})


def _printify(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.printify.com", "/v1/shops.json") and request.headers["User-Agent"]
    return _json([{"id": 5432, "title": "Acme Prints", "sales_channel": "shopify"}])


def _printful(request: httpx.Request, *, stores: int = 1) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.printful.com", "/stores") and "X-PF-Store-Id" not in request.headers
    return _json({"code": 200, "result": [{"id": 10 + n, "name": f"Acme Store {n}", "type": "native"} for n in range(stores)]})


def _shippo(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.goshippo.com", "/carrier_accounts")
    assert request.headers["Authorization"] == "ShippoToken shippo_test_" + "a" * 40
    return _json({"results": [{"object_id": "ca1", "carrier": "usps", "test": True}], "next": None})


def _shiprocket(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("apiv2.shiprocket.in", "/v1/external/auth/login")
    assert json.loads(request.content) == {"email": "api-user@acme.example", "password": "Secret#123"}
    return _json({"token": "shiprocket-jwt"})


def _teachable(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("developers.teachable.com", "/v1/courses")
    assert request.headers["apiKey"] == "t" * 32
    return _json({"courses": [{"id": 1, "name": "Starter"}], "meta": {"total": 1}})


def _circle(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("app.circle.so", "/api/admin/v2/community")
    return _json({"id": 77, "name": "Acme Circle", "slug": "acme"})


def _loop(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.loopreturns.com", "/api/2026-10/warehouse/return/list")
    assert request.headers["X-Authorization"] == "l" * 40 and request.url.params["paginate"] == "true"
    return _json({"returns": [], "nextPageUrl": None, "previousPageUrl": None})


def _beehiiv(request: httpx.Request) -> httpx.Response:
    assert (request.url.host, request.url.path) == ("api.beehiiv.com", "/v2/publications")
    assert request.headers["Authorization"] == "Bearer " + "b" * 64
    return _json({"data": [{"id": "pub_00000000-0000-0000-0000-000000000001", "name": "Acme Weekly", "organization_name": "Acme"}],
                  "limit": 100, "page": 1, "total_results": 1, "total_pages": 1})


# provider, fields, double, expected account id, display, environment, stored credential names
CASES: list[tuple[str, dict[str, str], Any, str, str, str, set[str]]] = [
    ("paddle", {"api_key": PADDLE_LIVE}, _paddle, SELLER, "Acme Digital", "production", {"api_key"}),
    ("razorpay", {"key_id": "rzp_live_A1b2C3d4E5f6G7", "key_secret": "s" * 24}, _razorpay, "rzp_live_A1b2C3d4E5f6G7",
     "Razorpay live key ending f6G7", "production", {"key_id", "key_secret"}),
    ("calcom", {"api_key": "cal_live_" + "a" * 32}, _calcom, "4242", "Acme Studio", "production", {"api_key"}),
    ("klaviyo", {"api_key": "pk_" + "a" * 34}, _klaviyo, "AbC123", "Acme Foods", "production", {"api_key"}),
    ("ghost", {"admin_url": "https://blog.acme.example", "admin_api_key": GHOST_KEY}, _ghost, "https://blog.acme.example",
     "Acme Journal", "production", {"admin_api_key"}),
    ("cjdropshipping", {"api_key": CJ_KEY}, _cj, "1234567890123", "Acme Sourcing", "production", {"api_key", "open_id"}),
    ("printify", {"api_key": "eyJ0eXAiOiJKV1Qi." + "p" * 40}, _printify, "key:", "Printify account with 1 shop(s): Acme Prints",
     "production", {"api_key"}),
    ("printful", {"api_key": "pf" + "f" * 40}, _printful, "10", "Acme Store 0", "production", {"api_key", "store_id"}),
    ("shippo", {"api_key": "shippo_test_" + "a" * 40}, _shippo, "key:", "Shippo test account", "sandbox", {"api_key"}),
    ("shiprocket", {"email": "api-user@acme.example", "password": "Secret#123"}, _shiprocket, "user:",
     "Shiprocket API user api-user@acme.example", "production", {"email", "password"}),
    ("teachable", {"api_key": "t" * 32}, _teachable, "key:", "Teachable school with 1+ course(s)", "production", {"api_key"}),
    ("circle", {"api_key": "c" * 40}, _circle, "77", "Acme Circle", "production", {"api_key"}),
    ("loop_returns", {"api_key": "l" * 40}, _loop, "key:", "Loop Returns shop", "production", {"api_key"}),
    ("beehiiv", {"api_key": "b" * 64}, _beehiiv, "pub_00000000-0000-0000-0000-000000000001", "Acme", "production", {"api_key"}),
]


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("GLUONS_KEYED_PROVIDERS", ",".join(keyed.KEYED))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def _begin(owner, provider: str) -> str:
    begun = service.begin_session(owner, provider, capabilities=[])
    assert begun["status"] == "requires_external_authorization"
    assert begun["setup_url"].endswith(f"/connect/{provider}/{begun['session_id']}")
    return begun["session_id"]


def _connection(world, connection_id: str) -> tuple[Connection, dict]:
    with tenant_tx(world.tenant_id) as db:
        row = db.get(Connection, connection_id)
        return row, vault.read(db, world.tenant_id, row.credential_ref)


@pytest.mark.parametrize(("provider", "fields", "double", "account", "display", "environment", "stored"), CASES,
                         ids=[case[0] for case in CASES])
def test_an_owner_key_is_checked_stored_in_the_vault_and_confirmed(enabled, owner, world, provider, fields, double, account,
                                                                    display, environment, stored):
    calls: list[str] = []
    transport = httpx.MockTransport(lambda request: calls.append(request.url.path) or double(request))
    session_id = _begin(owner, provider)
    status = service.session_status(owner, session_id)
    assert [f["name"] for f in status["fields"]] == [f.name for f in keyed.KEYED[provider].fields]
    result = service.authorize_keyed(owner, session_id, fields, transport=transport)
    assert calls and result["status"] == "authorized"
    assert result["account"] == {**result["account"], "status": "connected", "confirmed": False, "environment": environment,
                                 "display": display}
    row, credential = _connection(world, result["connection_id"])
    assert row.external_account_id.startswith(account) and row.environment == environment
    assert set(credential) == stored and row.metadata_json["connected_with"] == "owner_key"
    secrets = [fields[f.name] for f in keyed.KEYED[provider].fields if f.secret and f.name in fields]
    assert secrets and not any(value in json.dumps(result) for value in secrets)
    with tenant_tx(world.tenant_id) as db:
        audit = json.dumps([e.data for e in db.scalars(select(AuditEvent).where(AuditEvent.resource_id == row.id))])
    assert not any(value in audit for value in secrets)
    assert service.confirm_account(owner, row.id)["account_confirmed"] is True
    assert catalog.live_connection(provider) is True


def test_paddle_scopes_come_from_the_key_and_sandbox_keys_use_the_sandbox_host(enabled, owner, world):
    result = service.authorize_keyed(owner, _begin(owner, "paddle"), {"api_key": PADDLE_SANDBOX},
                                     transport=httpx.MockTransport(_paddle))
    row, _ = _connection(world, result["connection_id"])
    assert row.environment == "sandbox" and row.granted_scopes == ["subscription.read", "subscription.write", "transaction.write"]
    assert row.metadata_json["scopes_source"] == "provider"

    def lying(request: httpx.Request) -> httpx.Response:
        body = json.loads(_paddle(request).content)
        body["data"]["api"]["environment"] = "production"
        return _json(body)

    with pytest.raises(GluonsError) as mismatch:
        service.authorize_keyed(owner, _begin(owner, "paddle"), {"api_key": PADDLE_SANDBOX}, transport=httpx.MockTransport(lying))
    assert mismatch.value.code == "PROVIDER_IDENTITY_UNVERIFIED"


def test_a_refused_key_stores_nothing_and_the_owner_can_retry(enabled, owner, world):
    session_id = _begin(owner, "calcom")
    with pytest.raises(GluonsError) as refused:
        service.authorize_keyed(owner, session_id, {"api_key": "cal_live_" + "a" * 32},
                                transport=httpx.MockTransport(lambda r: _json({"status": "error"}, 401)))
    assert refused.value.code == "PROVIDER_CREDENTIALS_INVALID"
    with tenant_tx(world.tenant_id) as db:
        assert db.scalars(select(Connection).where(Connection.provider == "calcom")).all() == []
    retried = service.authorize_keyed(owner, session_id, {"api_key": "cal_live_" + "a" * 32}, transport=httpx.MockTransport(_calcom))
    assert retried["account"]["status"] == "connected"


@pytest.mark.parametrize(("fields", "field"), [
    ({"api_key": "not-a-paddle-key"}, "api_key"),
    ({"api_key": PADDLE_LIVE, "extra": "x"}, "extra"),
    ({}, "api_key"),
])
def test_malformed_or_unexpected_fields_are_refused_before_any_request(enabled, owner, fields, field):
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent")

    with pytest.raises(GluonsError) as refused:
        service.authorize_keyed(owner, _begin(owner, "paddle"), fields, transport=httpx.MockTransport(never))
    assert refused.value.code == "VALIDATION_FAILED"


def test_simulator_credentials_are_refused_here(enabled, owner):
    with pytest.raises(GluonsError) as refused:
        service.authorize_keyed(owner, _begin(owner, "circle"), {"api_key": "sim_circle_" + "x" * 30},
                                transport=httpx.MockTransport(_circle))
    assert refused.value.code == "VALIDATION_FAILED"


def test_only_the_owner_in_gluons_web_can_enter_a_key(enabled, owner, world):
    session_id = _begin(owner, "circle")
    for principal in (world.owner, replace(owner, role=Role.ADMIN)):
        with pytest.raises(GluonsError) as refused:
            service.authorize_keyed(principal, session_id, {"api_key": "c" * 40}, transport=httpx.MockTransport(_circle))
        assert refused.value.code in ("OWNER_WEB_REQUIRED", "FORBIDDEN")


def test_a_provider_that_is_not_switched_on_offers_only_its_simulator(owner, monkeypatch):
    monkeypatch.setenv("GLUONS_KEYED_PROVIDERS", "paddle")
    get_settings.cache_clear()
    try:
        begun = service.begin_session(owner, "klaviyo", capabilities=[])
        assert begun["status"] == "needs_configuration" and "not switched on" in begun["next_step"]
        with pytest.raises(GluonsError) as refused:
            service.authorize_keyed(owner, begun["session_id"], {"api_key": "pk_" + "a" * 34},
                                    transport=httpx.MockTransport(_klaviyo))
        assert refused.value.code == "CONNECTION_SESSION_INVALID"
        assert catalog.live_connection("klaviyo") is False and catalog.live_connection("paddle") is True
    finally:
        get_settings.cache_clear()


def test_the_same_account_is_never_connected_twice_and_takes_a_new_key_in_place(enabled, owner, world):
    first = service.authorize_keyed(owner, _begin(owner, "circle"), {"api_key": "c" * 40}, transport=httpx.MockTransport(_circle))
    service.confirm_account(owner, first["connection_id"])
    with pytest.raises(GluonsError) as duplicate:
        service.authorize_keyed(owner, _begin(owner, "circle"), {"api_key": "c" * 40}, transport=httpx.MockTransport(_circle))
    assert duplicate.value.code == "CONNECTION_ALREADY_EXISTS"
    rotated = service.authorize_keyed(owner, _begin(owner, "circle"), {"api_key": "d" * 40}, transport=httpx.MockTransport(_circle))
    row, credential = _connection(world, rotated["connection_id"])
    assert rotated["connection_id"] == first["connection_id"] and credential["api_key"] == "d" * 40
    assert row.status == "connected" and row.account_confirmed_at is None, "a new key is confirmed again before it is used"


def test_printful_needs_a_store_id_when_the_token_reaches_several_stores(enabled, owner, world):
    several = httpx.MockTransport(lambda request: _printful(request, stores=3))
    with pytest.raises(GluonsError) as refused:
        service.authorize_keyed(owner, _begin(owner, "printful"), {"api_key": "pf" + "f" * 40}, transport=several)
    assert refused.value.code == "VALIDATION_FAILED"
    chosen = service.authorize_keyed(owner, _begin(owner, "printful"), {"api_key": "pf" + "f" * 40, "store_id": "12"},
                                     transport=several)
    row, credential = _connection(world, chosen["connection_id"])
    assert row.external_account_id == "12" and credential["store_id"] == "12"


def test_a_cj_sandbox_account_is_refused_and_a_live_one_can_verify_webhooks(enabled, owner, world):
    with pytest.raises(GluonsError) as sandbox:
        service.authorize_keyed(owner, _begin(owner, "cjdropshipping"), {"api_key": CJ_KEY},
                                transport=httpx.MockTransport(lambda request: _cj(request, sandbox=True)))
    assert sandbox.value.code == "PROVIDER_IDENTITY_UNVERIFIED"
    connected = service.authorize_keyed(owner, _begin(owner, "cjdropshipping"), {"api_key": CJ_KEY},
                                        transport=httpx.MockTransport(_cj))
    endpoint = provider_webhooks.create_endpoint(owner, "cjdropshipping", connection_id=connected["connection_id"])
    assert endpoint["secret_source"] == "connection"
    raw = json.dumps({"messageId": "m1", "type": "ORDER", "messageType": "UPDATE", "params": {"cjOrderId": "C1"}}).encode()
    signed = webhooks.sign("cjdropshipping", raw, "1234567890123", 0)
    assert provider_webhooks.receive("cjdropshipping", endpoint["id"], raw, signed)["status"] == "accepted"


def test_razorpay_webhooks_rely_on_the_secret_when_the_key_cannot_name_the_account(enabled, owner):
    connected = service.authorize_keyed(owner, _begin(owner, "razorpay"), {"key_id": "rzp_live_A1b2C3d4E5f6G7", "key_secret": "s" * 24},
                                        transport=httpx.MockTransport(_razorpay))
    endpoint = provider_webhooks.create_endpoint(owner, "razorpay", connection_id=connected["connection_id"])
    secret = endpoint["signing_secret"]
    raw = json.dumps({"entity": "event", "account_id": "acc_BFQ7uQEaa7j2z7", "event": "payment.captured",
                      "payload": {"payment": {"entity": {"id": "pay_1", "amount": 100, "currency": "INR"}}}}).encode()
    signed = webhooks.sign("razorpay", raw, secret, 0)
    assert provider_webhooks.receive("razorpay", endpoint["id"], raw, {**signed, "x-razorpay-event-id": "evt_1"})["status"] == "accepted"


def test_health_checks_re_read_the_identity_and_ask_for_a_new_key_when_it_changes(enabled, owner, world, monkeypatch):
    connected = service.authorize_keyed(owner, _begin(owner, "circle"), {"api_key": "c" * 40}, transport=httpx.MockTransport(_circle))
    original = keyed.identify
    answers = iter([_circle, lambda request: _json({"id": 78, "name": "Another community"})])

    def through_double(provider, values, *, tenant_id, transport=None):
        return original(provider, values, tenant_id=tenant_id, transport=httpx.MockTransport(next(answers)))

    monkeypatch.setattr(keyed, "identify", through_double)
    assert health.check(world.tenant_id, connected["connection_id"], "circle") == "healthy"
    assert health.check(world.tenant_id, connected["connection_id"], "circle") == "needs_reauth"
    row, _ = _connection(world, connected["connection_id"])
    assert row.status == "needs_reauth" and "changed" in row.status_detail


def test_disconnecting_forgets_the_key_and_says_where_to_revoke_it(enabled, owner, world):
    connected = service.authorize_keyed(owner, _begin(owner, "klaviyo"), {"api_key": "pk_" + "a" * 34},
                                        transport=httpx.MockTransport(_klaviyo))
    result = service.disconnect(owner, connected["connection_id"])
    assert result["provider_revocation"] == "revoke_the_key_in: Klaviyo > Settings > API keys"
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Connection, connected["connection_id"]).credential_ref is None
