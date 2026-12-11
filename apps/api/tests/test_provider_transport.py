"""The shared provider HTTP adapter and the raw-body webhook signature schemes.

The adapter tests use labelled provider doubles (`httpx.MockTransport`) and a test-only offline
simulator. They prove adapter behaviour, not that any real provider accepted a request. Signature
tests compute every expected value independently from the provider's documented formula instead
of reusing the module's own signer.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

from gluons.actions import ConnectorContext, ProviderError
from gluons.net import SideEffectBlocked, write_permit
from gluons.providers import simulator, webhooks
from gluons.providers.http import ProviderAPI

SECRET_KEY = "sk_test_DO_NOT_LEAK_51Hxyz"
API = ProviderAPI("acme", "https://api.acme.test/v2", idempotency_header="Idempotency-Key")


def ctx(transport=None, *, environment="production", key=SECRET_KEY, tenant="org_transport_test") -> ConnectorContext:
    return ConnectorContext(tenant_id=tenant, connection_id="con_1", provider="acme", environment=environment,
                            external_account_id="acct_1", metadata={}, credentials=lambda: {"api_key": key}, transport=transport)


def double(handler):
    """A labelled provider double. Records every request it sees."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.MockTransport(handle), seen


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": "thing_1"})


# --- Host, path and TLS -----------------------------------------------------------------------

def test_reads_reach_only_the_provider_host_with_the_credential_in_a_header():
    transport, seen = double(ok)
    assert API.call(ctx(transport), "GET", "/things/thing_1", params={"expand": "x"}) == {"id": "thing_1"}
    request = seen[0]
    assert request.url.host == "api.acme.test" and request.url.path == "/v2/things/thing_1"
    assert request.headers["authorization"] == f"Bearer {SECRET_KEY}"
    assert SECRET_KEY not in str(request.url)
    assert request.headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("path", ["//evil.test/x", "/things/../admin", "https://evil.test/", "things", "/a?b=1", "/a#b", "/a/./b"])
def test_paths_cannot_leave_the_provider_api(path):
    transport, seen = double(ok)
    with pytest.raises(ProviderError) as caught:
        API.call(ctx(transport), "GET", path)
    assert caught.value.kind == "permanent" and not seen


@pytest.mark.parametrize("base", ["http://api.acme.test", "https://api.acme.test/", "https://api.acme.test?x=1", "ftp://x"])
def test_base_urls_must_be_https_origins(base):
    with pytest.raises(ValueError):
        ProviderAPI("acme", base)


# --- Writes, permits and idempotency ---------------------------------------------------------

def test_writes_need_a_gateway_permit_and_carry_the_idempotency_key():
    transport, seen = double(ok)
    with pytest.raises(SideEffectBlocked):
        API.call(ctx(transport), "POST", "/things", json={"name": "a"}, idempotency_key="gk_1")
    assert not seen
    with write_permit("test"):
        API.call(ctx(transport), "POST", "/things", json={"name": "a"}, idempotency_key="gk_1")
    assert seen[0].headers["idempotency-key"] == "gk_1"


# --- Failure classification ------------------------------------------------------------------

@pytest.mark.parametrize(("status", "method", "kind"), [
    (401, "GET", "auth"), (403, "POST", "auth"), (429, "GET", "retryable"), (503, "POST", "retryable"),
    (500, "POST", "ambiguous"), (500, "GET", "retryable"), (504, "POST", "ambiguous"), (400, "POST", "permanent"),
    (404, "GET", "permanent"),
])
def test_http_failures_are_classified(status, method, kind):
    transport, _ = double(lambda request: httpx.Response(status, json={"error": {"code": "x"}}))
    with write_permit("test"), pytest.raises(ProviderError) as caught:
        API.call(ctx(transport), method, "/things")
    assert caught.value.kind == kind and caught.value.status == status


def test_rate_limits_carry_retry_after_and_404_can_mean_absent():
    transport, _ = double(lambda request: httpx.Response(429, headers={"Retry-After": "7"}))
    with pytest.raises(ProviderError) as caught:
        API.call(ctx(transport), "GET", "/things")
    assert (caught.value.kind, caught.value.retry_after) == ("retryable", 7.0)
    transport, _ = double(lambda request: httpx.Response(404))
    assert API.call(ctx(transport), "GET", "/things/missing", allow_404=True) is None


def test_errors_report_a_provider_code_but_never_the_message_or_secret():
    leaky = {"error": {"code": "card_declined", "message": f"Card of jane@example.com declined for {SECRET_KEY}"}}
    transport, _ = double(lambda request: httpx.Response(402, json=leaky))
    with write_permit("test"), pytest.raises(ProviderError) as caught:
        API.call(ctx(transport), "POST", "/charges")
    assert "card_declined" in str(caught.value)
    assert "jane@example.com" not in str(caught.value) and SECRET_KEY not in str(caught.value)


@pytest.mark.parametrize(("method", "kind"), [("GET", "permanent"), ("POST", "ambiguous")])
def test_redirects_are_not_followed(method, kind):
    transport, seen = double(lambda request: httpx.Response(302, headers={"Location": "https://evil.test/steal"}))
    with write_permit("test"), pytest.raises(ProviderError) as caught:
        API.call(ctx(transport), method, "/things")
    assert caught.value.kind == kind and len(seen) == 1


@pytest.mark.parametrize(("error", "method", "kind"), [
    (httpx.ConnectError, "POST", "retryable"), (httpx.ReadTimeout, "POST", "ambiguous"), (httpx.ReadTimeout, "GET", "retryable"),
])
def test_transport_failures_are_classified(error, method, kind):
    def fail(request):
        raise error("boom", request=request)

    with write_permit("test"), pytest.raises(ProviderError) as caught:
        API.call(ctx(httpx.MockTransport(fail)), method, "/things")
    assert caught.value.kind == kind


def test_oversized_responses_are_refused_while_streaming():
    small = ProviderAPI("acme", "https://api.acme.test/v2", max_response_bytes=1024)
    transport, _ = double(lambda request: httpx.Response(200, content=b"x" * 4096))
    with pytest.raises(ProviderError) as caught:
        small.call(ctx(transport), "GET", "/things")
    assert caught.value.kind == "permanent"
    with write_permit("test"), pytest.raises(ProviderError) as caught:
        small.call(ctx(transport), "POST", "/things")
    assert caught.value.kind == "ambiguous"


# --- Simulator environment -------------------------------------------------------------------

class _ThingSimulator:
    provider = "acme"

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v2/things":
            thing = {"id": state.next_id("thing"), **simulator.body(request)}
            state.objects[thing["id"]] = thing
            return simulator.json_response(201, thing)
        thing = state.objects.get(request.url.path.rsplit("/", 1)[-1])
        return simulator.json_response(200, thing) if thing else simulator.json_response(404, {"error": {"code": "not_found"}})


@pytest.fixture
def acme_simulator(monkeypatch):
    monkeypatch.setitem(simulator.SIMULATORS, "acme", _ThingSimulator)
    simulator.reset()
    yield
    simulator.reset()


def test_simulator_connections_never_use_the_network_or_a_real_credential(acme_simulator):
    def network(request):
        raise AssertionError("a simulator connection reached a non-simulator transport")

    sim_key = simulator.credential("acme")["api_key"]
    with write_permit("test"):
        created = API.call(ctx(httpx.MockTransport(network), environment="simulator", key=sim_key), "POST", "/things", json={"n": 1})
    assert created["id"] == "thing_sim000001"
    assert API.call(ctx(environment="simulator", key=sim_key), "GET", f"/things/{created['id']}") == created
    # A real-looking key is refused by the simulator.
    with pytest.raises(ProviderError) as caught:
        API.call(ctx(environment="simulator"), "GET", "/things/thing_sim000001")
    assert caught.value.kind == "auth"


def test_simulator_state_is_separate_per_business(acme_simulator):
    sim_key = simulator.credential("acme")["api_key"]
    with write_permit("test"):
        thing = API.call(ctx(environment="simulator", key=sim_key, tenant="org_a"), "POST", "/things", json={})
    assert API.call(ctx(environment="simulator", key=sim_key, tenant="org_b"), "GET", f"/things/{thing['id']}", allow_404=True) is None


def test_simulated_lost_response_is_ambiguous_but_the_write_landed(acme_simulator):
    sim_key = simulator.credential("acme")["api_key"]
    simulator.inject_fault("acme", "org_transport_test", "POST", r"/v2/things", 0)
    with write_permit("test"), pytest.raises(ProviderError) as caught:
        API.call(ctx(environment="simulator", key=sim_key), "POST", "/things", json={})
    assert caught.value.kind == "ambiguous"
    assert API.call(ctx(environment="simulator", key=sim_key), "GET", "/things/thing_sim000001")["id"] == "thing_sim000001"


def test_unknown_simulators_fail_closed():
    with pytest.raises(ProviderError, match="No offline simulator"):
        API.call(ctx(environment="simulator", key="sim_x"), "GET", "/things")


# --- Webhook signatures ----------------------------------------------------------------------

RAW = b'{"id":"evt_1","type":"thing.updated","data":{"amount":1200}}'
NOW = 1_765_400_000.0
WHSEC = "whsec_" + base64.b64encode(b"0123456789abcdef0123").decode()


def _hex(secret: str | bytes, message: bytes) -> str:
    key = secret.encode() if isinstance(secret, str) else secret
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def documented(scheme: str, secret: str, now: float = NOW, raw: bytes = RAW) -> dict[str, str]:
    """Headers built from each provider's published formula, independent of the module."""
    t = str(int(now))
    if scheme == "stripe":
        return {"Stripe-Signature": f"t={t},v1={_hex(secret, f'{t}.'.encode() + raw)}"}
    if scheme == "paddle":
        return {"Paddle-Signature": f"ts={t};h1={_hex(secret, f'{t}:'.encode() + raw)}"}
    if scheme == "shippo":
        return {"Shippo-Auth-Signature": f"t={t},v1={_hex(secret, f'{t}.'.encode() + raw)}"}
    if scheme == "lemon_squeezy":
        return {"X-Signature": _hex(secret, raw)}
    if scheme == "razorpay":
        return {"X-Razorpay-Signature": _hex(secret, raw)}
    if scheme == "calcom":
        return {"X-Cal-Signature-256": _hex(secret, raw)}
    if scheme == "printify":
        return {"X-Pfy-Signature": "sha256=" + _hex(secret, raw)}
    if scheme == "loop_returns":
        return {"X-Loop-Signature": base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()}
    if scheme == "cjdropshipping":
        # Base64(HmacSHA256(openId, raw body)), per CJ's webhook guide.
        return {"sign": base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()}
    if scheme == "klaviyo":
        return {"Klaviyo-Timestamp": t, "Klaviyo-Signature": _hex(secret, raw + t.encode())}
    if scheme in ("svix", "standard_webhooks"):
        prefix = "svix" if scheme == "svix" else "webhook"
        key = base64.b64decode(secret.removeprefix("whsec_"))
        sig = base64.b64encode(hmac.new(key, f"msg_1.{t}.".encode() + raw, hashlib.sha256).digest()).decode()
        return {f"{prefix}-id": "msg_1", f"{prefix}-timestamp": t, f"{prefix}-signature": f"v1,{sig}"}
    if scheme == "ghost":
        ms = str(int(now * 1000))
        return {"X-Ghost-Signature": f"sha256={_hex(secret, raw + ms.encode())}, t={ms}"}
    if scheme == "tiktok_shop":
        app_key, app_secret = secret.split(":")
        return {"Authorization": _hex(app_secret, app_key.encode() + raw)}
    if scheme == "shared_token":
        return {"X-Gluons-Webhook-Token": secret}
    if scheme == "shiprocket_token":
        return {"x-api-key": secret}
    raise AssertionError(scheme)


def secret_for(scheme: str) -> str:
    if scheme in ("svix", "standard_webhooks"):
        return WHSEC
    if scheme == "tiktok_shop":
        return "app_key_123:app_secret_456"
    return "provider-signing-secret-0123456789"


HMAC_SCHEMES = [name for name in webhooks.SCHEMES if name not in ("shared_token", "shiprocket_token")]
TIMESTAMPED = ["stripe", "paddle", "shippo", "svix", "standard_webhooks", "ghost"]


@pytest.mark.parametrize("scheme", sorted(webhooks.SCHEMES))
def test_documented_signatures_verify_and_match_the_simulator_signer(scheme):
    secret = secret_for(scheme)
    webhooks.verify(scheme, RAW, documented(scheme, secret), secret, NOW)
    webhooks.verify(scheme, RAW, webhooks.sign(scheme, RAW, secret, NOW), secret, NOW)


@pytest.mark.parametrize("scheme", HMAC_SCHEMES)
def test_a_changed_body_or_wrong_secret_is_rejected(scheme):
    secret = secret_for(scheme)
    headers = documented(scheme, secret)
    with pytest.raises(webhooks.SignatureInvalid):
        webhooks.verify(scheme, RAW.replace(b"1200", b"9999"), headers, secret, NOW)
    other = "whsec_" + base64.b64encode(b"a-different-signing-key").decode() if scheme in ("svix", "standard_webhooks") else (
        "app_key_123:other" if scheme == "tiktok_shop" else secret + "x")
    with pytest.raises(webhooks.SignatureInvalid) as caught:
        webhooks.verify(scheme, RAW, headers, other, NOW)
    assert secret not in str(caught.value) and other not in str(caught.value)


@pytest.mark.parametrize("scheme", TIMESTAMPED)
@pytest.mark.parametrize("skew", [-webhooks.TOLERANCE_SECONDS - 5, webhooks.TOLERANCE_SECONDS + 5])
def test_replays_outside_the_window_are_rejected(scheme, skew):
    secret = secret_for(scheme)
    headers = documented(scheme, secret, now=NOW + skew)
    with pytest.raises(webhooks.SignatureInvalid, match="window"):
        webhooks.verify(scheme, RAW, headers, secret, NOW)


def test_rotated_secrets_accept_any_listed_signature():
    old, new = "old-secret-0123456789", "new-secret-0123456789"
    t = str(int(NOW))
    stripe = {"Stripe-Signature": f"t={t},v1={_hex(old, f'{t}.'.encode() + RAW)},v1={_hex(new, f'{t}.'.encode() + RAW)}"}
    webhooks.verify("stripe", RAW, stripe, new, NOW)
    paddle = {"Paddle-Signature": f"ts={t};h1={_hex(old, f'{t}:'.encode() + RAW)};h1={_hex(new, f'{t}:'.encode() + RAW)}"}
    webhooks.verify("paddle", RAW, paddle, new, NOW)
    svix = documented("svix", WHSEC)
    svix["svix-signature"] = "v1,AAAA " + svix["svix-signature"]
    webhooks.verify("svix", RAW, svix, WHSEC, NOW)


@pytest.mark.parametrize(("scheme", "headers"), [
    ("stripe", {}), ("stripe", {"Stripe-Signature": "v1=abc"}), ("stripe", {"Stripe-Signature": "t=1,t=2,v1=abc"}),
    ("stripe", {"Stripe-Signature": "t=notanumber,v1=abc"}), ("paddle", {"Paddle-Signature": "ts=1"}),
    ("svix", {"svix-id": "m", "svix-timestamp": str(int(NOW)), "svix-signature": "v2,abc"}),
    ("ghost", {"X-Ghost-Signature": "sha256=abc"}), ("klaviyo", {"Klaviyo-Signature": "abc"}),
    ("calcom", {"X-Cal-Signature-256": "no-secret-provided"}), ("printify", {"X-Pfy-Signature": "abc"}),
    ("stripe", {"Stripe-Signature": "t=1," + "v1=a" * 2000}),
])
def test_malformed_or_missing_signatures_are_rejected(scheme, headers):
    with pytest.raises(webhooks.SignatureInvalid):
        webhooks.verify(scheme, RAW, headers, "secret-0123456789", NOW)


def test_shared_tokens_must_match_exactly():
    webhooks.verify("shared_token", RAW, {"X-Gluons-Webhook-Token": "t" * 40}, "t" * 40, NOW)
    with pytest.raises(webhooks.SignatureInvalid):
        webhooks.verify("shared_token", RAW, {"X-Gluons-Webhook-Token": "t" * 39}, "t" * 40, NOW)


def test_verification_happens_before_any_parsing():
    """A body that is not even JSON still gets a signature verdict, never a parse error."""
    raw = b"\xff\xfenot json"
    secret = "provider-signing-secret-0123456789"
    webhooks.verify("razorpay", raw, {"X-Razorpay-Signature": _hex(secret, raw)}, secret, time.time())
    with pytest.raises(webhooks.SignatureInvalid):
        webhooks.verify("razorpay", raw, {"X-Razorpay-Signature": "0" * 64}, secret, time.time())
    assert json.loads(RAW)["id"] == "evt_1"
