"""Raw-body webhook signature schemes and the per-provider webhook contract.

Every check runs on the exact bytes received, before any JSON parsing, because re-serialised JSON
can differ by a byte and a parser must never see an unauthenticated body. Each scheme also has a
signer. The signers exist for the offline simulators and tests, which must produce deliveries that
pass the same verifier production uses; nothing else calls them.

Sources for each scheme are recorded in docs/research/provider_connectors_current.md.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

# Accept deliveries signed up to five minutes ago (or ahead, for clock skew). Older ones are
# replays; duplicates inside the window are caught by the event-id unique key.
TOLERANCE_SECONDS = 300

SecretSource = Literal["provider", "gluons", "platform", "connection"]


class SignatureInvalid(Exception):
    """The delivery is not provably from the provider. The message never echoes the secret."""


def _hex(secret: bytes, message: bytes) -> str:
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _b64(secret: bytes, message: bytes) -> str:
    return base64.b64encode(hmac.new(secret, message, hashlib.sha256).digest()).decode()


def _equal(expected: str, candidates: list[str]) -> bool:
    # Compare against every candidate so rotation (several signatures) works, in constant time each.
    matched = False
    for candidate in candidates:
        matched |= hmac.compare_digest(expected.encode(), candidate.strip().encode())
    return matched


def _header(headers: Mapping[str, str], name: str) -> str:
    value = headers.get(name) or headers.get(name.lower()) or ""
    if not value or len(value) > 4096:
        raise SignatureInvalid(f"The {name} header is missing.")
    return value


def _fresh(timestamp: str, now: float, *, milliseconds: bool = False) -> int:
    try:
        value = int(timestamp)
    except ValueError as exc:
        raise SignatureInvalid("The signature timestamp is invalid.") from exc
    seconds = value / 1000 if milliseconds else value
    if abs(now - seconds) > TOLERANCE_SECONDS:
        raise SignatureInvalid("The signature timestamp is outside the accepted window.")
    return value


def _pairs(header: str, separator: str) -> list[tuple[str, str]]:
    pairs = []
    for part in header.split(separator):
        key, _, value = part.strip().partition("=")
        if key and value:
            pairs.append((key, value))
    return pairs


@dataclass(frozen=True)
class Scheme:
    verify: Callable[[bytes, Mapping[str, str], str, float], None]
    sign: Callable[[bytes, str, float], dict[str, str]]


def _timestamped(header: str, *, separator: str, ts_key: str, sig_key: str, joiner: bytes) -> Scheme:
    """Stripe (`t=..,v1=..`, `t.body`), Paddle (`ts=..;h1=..`, `ts:body`) and Shippo (`t=..,v1=..`)."""

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        pairs = _pairs(_header(headers, header), separator)
        stamps = [value for key, value in pairs if key == ts_key]
        signatures = [value for key, value in pairs if key == sig_key]
        if len(stamps) != 1 or not signatures:
            raise SignatureInvalid(f"The {header} header is malformed.")
        _fresh(stamps[0], now)
        if not _equal(_hex(secret.encode(), stamps[0].encode() + joiner + raw), signatures):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        stamp = str(int(now))
        sep = "," if separator == "," else ";"
        return {header: f"{ts_key}={stamp}{sep}{sig_key}={_hex(secret.encode(), stamp.encode() + joiner + raw)}"}

    return Scheme(verify, sign)


def _body_hmac(header: str, *, encoding: Literal["hex", "base64"] = "hex", prefix: str = "") -> Scheme:
    """Lemon Squeezy, Razorpay, Cal.com (hex body), Loop Returns and CJdropshipping (base64 body)."""
    digest = _hex if encoding == "hex" else _b64

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        value = _header(headers, header)
        if value == "no-secret-provided":
            raise SignatureInvalid("The provider sent no signature. Set a signing secret on its webhook.")
        if prefix and not value.startswith(prefix):
            raise SignatureInvalid(f"The {header} header is malformed.")
        if not _equal(digest(secret.encode(), raw), [value.removeprefix(prefix)]):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        return {header: prefix + digest(secret.encode(), raw)}

    return Scheme(verify, sign)


def _klaviyo() -> Scheme:
    """HMAC-SHA256 over the raw body followed by the Klaviyo-Timestamp value, hex encoded."""

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        stamp = _header(headers, "Klaviyo-Timestamp")
        signature = _header(headers, "Klaviyo-Signature")
        if not _equal(_hex(secret.encode(), raw + stamp.encode()), [signature]):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        stamp = str(int(now))
        return {"Klaviyo-Timestamp": stamp, "Klaviyo-Signature": _hex(secret.encode(), raw + stamp.encode())}

    return Scheme(verify, sign)


def _standard(prefix: str) -> Scheme:
    """Standard Webhooks / Svix: base64 HMAC of `id.timestamp.body` keyed by the decoded `whsec_` secret."""
    id_header, ts_header, sig_header = f"{prefix}-id", f"{prefix}-timestamp", f"{prefix}-signature"

    def key(secret: str) -> bytes:
        try:
            return base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        except ValueError as exc:
            raise SignatureInvalid("The stored signing secret is not a valid whsec_ secret.") from exc

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        message_id = _header(headers, id_header)
        stamp = _header(headers, ts_header)
        _fresh(stamp, now)
        expected = _b64(key(secret), f"{message_id}.{stamp}.".encode() + raw)
        candidates = [entry.partition(",")[2] for entry in _header(headers, sig_header).split() if entry.startswith("v1,")]
        if not candidates or not _equal(expected, candidates):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        message_id = "msg_" + hashlib.sha256(raw).hexdigest()[:24]
        stamp = str(int(now))
        return {id_header: message_id, ts_header: stamp, sig_header: "v1," + _b64(key(secret), f"{message_id}.{stamp}.".encode() + raw)}

    return Scheme(verify, sign)


def _ghost() -> Scheme:
    """`X-Ghost-Signature: sha256=<hex>, t=<ms>`, signing the raw body followed by the timestamp."""

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        pairs = dict(_pairs(_header(headers, "X-Ghost-Signature"), ","))
        if "sha256" not in pairs or "t" not in pairs:
            raise SignatureInvalid("The X-Ghost-Signature header is malformed.")
        _fresh(pairs["t"], now, milliseconds=True)
        if not _equal(_hex(secret.encode(), raw + pairs["t"].encode()), [pairs["sha256"]]):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        stamp = str(int(now * 1000))
        return {"X-Ghost-Signature": f"sha256={_hex(secret.encode(), raw + stamp.encode())}, t={stamp}"}

    return Scheme(verify, sign)


def _tiktok_shop() -> Scheme:
    """`Authorization` carries hex HMAC(app_secret, app_key + body). The stored secret is `app_key:app_secret`."""

    def split(secret: str) -> tuple[str, str]:
        app_key, sep, app_secret = secret.partition(":")
        if not sep or not app_key or not app_secret:
            raise SignatureInvalid("The TikTok Shop app credentials are not configured.")
        return app_key, app_secret

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        app_key, app_secret = split(secret)
        if not _equal(_hex(app_secret.encode(), app_key.encode() + raw), [_header(headers, "Authorization")]):
            raise SignatureInvalid("The webhook signature does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        app_key, app_secret = split(secret)
        return {"Authorization": _hex(app_secret.encode(), app_key.encode() + raw)}

    return Scheme(verify, sign)


def _shared_token(header: str) -> Scheme:
    """For senders that cannot sign: a long random token the owner places in a custom header.

    Weaker than an HMAC (it does not bind the body), so every event from these providers is
    re-read from the provider, or treated as an unverified bridge record, before anything acts on it.
    """

    def verify(raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
        if not _equal(secret, [_header(headers, header)]):
            raise SignatureInvalid("The webhook token does not match.")

    def sign(raw: bytes, secret: str, now: float) -> dict[str, str]:
        return {header: secret}

    return Scheme(verify, sign)


SCHEMES: dict[str, Scheme] = {
    "stripe": _timestamped("Stripe-Signature", separator=",", ts_key="t", sig_key="v1", joiner=b"."),
    "paddle": _timestamped("Paddle-Signature", separator=";", ts_key="ts", sig_key="h1", joiner=b":"),
    "shippo": _timestamped("Shippo-Auth-Signature", separator=",", ts_key="t", sig_key="v1", joiner=b"."),
    "lemon_squeezy": _body_hmac("X-Signature"),
    "razorpay": _body_hmac("X-Razorpay-Signature"),
    "calcom": _body_hmac("X-Cal-Signature-256"),
    "printify": _body_hmac("X-Pfy-Signature", prefix="sha256="),
    "loop_returns": _body_hmac("X-Loop-Signature", encoding="base64"),
    # CJ signs with the account's openId, never its API key.
    "cjdropshipping": _body_hmac("sign", encoding="base64"),
    "klaviyo": _klaviyo(),
    "svix": _standard("svix"),
    "standard_webhooks": _standard("webhook"),
    "ghost": _ghost(),
    "tiktok_shop": _tiktok_shop(),
    "shared_token": _shared_token("X-Gluons-Webhook-Token"),
    "shiprocket_token": _shared_token("x-api-key"),
}


def verify(scheme: str, raw: bytes, headers: Mapping[str, str], secret: str, now: float) -> None:
    SCHEMES[scheme].verify(raw, headers, secret, now)


def sign(scheme: str, raw: bytes, secret: str, now: float) -> dict[str, str]:
    """Simulator and test use only."""
    return SCHEMES[scheme].sign(raw, secret, now)


def issue_secret(scheme: str) -> str:
    """A Gluons-issued signing secret in the shape the scheme's verifier expects."""
    token = secrets.token_bytes(32)
    if scheme in ("svix", "standard_webhooks"):
        return "whsec_" + base64.b64encode(token).decode()
    if scheme == "tiktok_shop":
        return f"gwsapp_{token[:6].hex()}:gws_{base64.urlsafe_b64encode(token).decode().rstrip('=')}"
    return "gws_" + base64.urlsafe_b64encode(token).decode().rstrip("=")


def _none(payload: dict[str, Any], headers: Mapping[str, str]) -> str | None:
    return None


@dataclass(frozen=True)
class WebhookSpec:
    """How Gluons authenticates, identifies and summarises one provider's deliveries."""

    provider: str
    scheme: str
    # provider: the provider issues the secret and the owner pastes it; gluons: Gluons issues it for
    # the owner to paste into the provider; platform: a Gluons-wide app secret from settings;
    # connection: derived from the connected account's own vault credentials (`connection_secret`).
    secret_source: SecretSource
    event_type: Callable[[dict[str, Any], Mapping[str, str]], str]
    # None means the provider sends no stable id; the body hash is used instead.
    event_id: Callable[[dict[str, Any], Mapping[str, str]], str | None] = _none
    account_id: Callable[[dict[str, Any], Mapping[str, str]], str | None] = _none
    # The minimum the run needs: object type, id, status, amount. Never names, emails or addresses.
    summarize: Callable[[str, dict[str, Any]], dict[str, Any]] = lambda event_type, payload: {}
    secret_pattern: str | None = None
    recommended_events: tuple[str, ...] = ()
    instructions: str = ""
    platform_secret_setting: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)
    # Builds a provider-shaped delivery (payload, extra headers) for the offline simulator.
    sample: Callable[[str, dict[str, Any]], tuple[dict[str, Any], dict[str, str]]] | None = None
    # For `connection` secrets: reads the signing key from the account's vault credentials, or None.
    connection_secret: Callable[[dict[str, Any]], str | None] | None = None


WEBHOOK_SPECS: dict[str, WebhookSpec] = {}


def register(spec: WebhookSpec) -> WebhookSpec:
    if spec.scheme not in SCHEMES:
        raise ValueError(f"unknown webhook scheme {spec.scheme}")
    WEBHOOK_SPECS[spec.provider] = spec
    return spec


def get(provider: str) -> WebhookSpec | None:
    from gluons.connectors import load_all
    from gluons.providers import (  # noqa: F401  (register the built-in specs)
        webhook_specs,
        webhook_specs_tier2,
        webhook_specs_tier3,
    )

    load_all()
    return WEBHOOK_SPECS.get(provider)
