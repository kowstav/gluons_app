"""Regression tests for PR #14 security/ops hardenings forward-ported to main."""
from __future__ import annotations

import base64
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Route

from gluons import ratelimit, vault
from gluons.api.app import MAX_REQUEST_BYTES, BodyLimit, create_app
from gluons.config import get_settings
from gluons.core import GluonsError, utcnow


def test_api_security_headers_body_limit_and_unexpected_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    prior_rate_limits = get_settings().rate_limits_enabled
    app = create_app()

    def _boom(_request) -> dict:
        raise RuntimeError("boom")

    app.router.routes.insert(0, Route("/_test/boom", _boom))

    with TestClient(app, raise_server_exceptions=False) as client:
        health = client.get("/health", headers={"Origin": "http://localhost:3000"})
        assert health.status_code == 200
        assert health.headers["Cache-Control"] == "no-store"
        assert health.headers["X-Frame-Options"] == "DENY"
        assert health.headers["Cross-Origin-Resource-Policy"] == "same-site"
        assert health.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"

        boom = client.get("/_test/boom", headers={"Origin": "http://localhost:3000"})
        assert boom.status_code == 500
        assert boom.json()["error"]["code"] == "INTERNAL_ERROR"
        assert boom.headers.get("access-control-allow-origin") == "http://localhost:3000"

        oversized = b"x" * (MAX_REQUEST_BYTES + 1)
        rejected = client.post("/v1/auth/login", content=oversized, headers={"Content-Type": "application/json"})
        assert rejected.status_code == 413
        assert rejected.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

        # Chunked upload without Content-Length is still rejected at the limit.
        def _chunks():
            chunk = b"y" * 512 * 1024
            for _ in range(5):
                yield chunk

        chunked_rejected = client.post(
            "/v1/auth/login",
            content=_chunks(),
            headers={"Content-Type": "application/json"},
        )
        assert chunked_rejected.status_code == 413
        assert BodyLimit is not None

    monkeypatch.setenv("GLUONS_ENV", "staging")
    monkeypatch.setenv("GLUONS_MAIL_TRANSPORT", "smtp")
    monkeypatch.setenv("GLUONS_PUBLIC_API_URL", "https://api.example.com")
    monkeypatch.setenv("GLUONS_PUBLIC_WEB_URL", "https://web.example.com")
    monkeypatch.setenv("GLUONS_ALLOWED_WEB_ORIGINS", "https://web.example.com")
    monkeypatch.setenv("GLUONS_VAULT_KEK_B64", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("GLUONS_SIGNING_KEY_B64", base64.b64encode(os.urandom(32)).decode())
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as hosted_client:
            hsts = hosted_client.get("/health")
            assert hsts.headers["Strict-Transport-Security"] == "max-age=63072000; includeSubDomains"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        get_settings().rate_limits_enabled = prior_rate_limits


def test_vault_reuses_key_provider_for_same_key_and_rejects_bad_kek(monkeypatch: pytest.MonkeyPatch) -> None:
    vault._provider_for.cache_clear()
    settings = get_settings()
    p1 = vault.key_provider(settings)
    p2 = vault.key_provider(settings)
    assert p1 is p2

    class _DummyKmsProvider:
        def __init__(self, key_name: str) -> None:
            self.ref = key_name

    monkeypatch.setattr(vault, "GcpKmsKeyProvider", _DummyKmsProvider)
    monkeypatch.setattr(settings, "kms_key_name", "projects/p/locations/l/keyRings/r/cryptoKeys/k")
    monkeypatch.setattr(settings, "vault_kek_b64", "")
    k1 = vault.key_provider(settings)
    k2 = vault.key_provider(settings)
    assert k1 is k2
    assert k1.ref == "projects/p/locations/l/keyRings/r/cryptoKeys/k"

    monkeypatch.setattr(settings, "kms_key_name", None)
    monkeypatch.setattr(settings, "vault_kek_b64", "not-base64!")
    with pytest.raises(ValueError):
        vault.key_provider(settings)
    vault._provider_for.cache_clear()


def test_rate_limits_stay_off_after_reload_in_test_and_enforced_in_hosted(monkeypatch: pytest.MonkeyPatch) -> None:
    prior_rate_limits = get_settings().rate_limits_enabled
    within_window = utcnow().replace(second=30, microsecond=0)
    monkeypatch.setattr(ratelimit, "utcnow", lambda: within_window)
    monkeypatch.setenv("GLUONS_ENV", "test")
    monkeypatch.setenv("GLUONS_RATE_LIMITS_ENABLED", "false")
    get_settings.cache_clear()
    try:
        assert get_settings().rate_limits_enabled is False
        test_key = f"test-{uuid4()}"
        for _ in range(6):
            ratelimit.hit_key("email_code_destination", test_key)

        monkeypatch.setenv("GLUONS_ENV", "staging")
        monkeypatch.setenv("GLUONS_MAIL_TRANSPORT", "smtp")
        monkeypatch.setenv("GLUONS_RATE_LIMITS_ENABLED", "false")
        monkeypatch.setenv("GLUONS_PUBLIC_API_URL", "https://api.example.com")
        monkeypatch.setenv("GLUONS_PUBLIC_WEB_URL", "https://web.example.com")
        monkeypatch.setenv("GLUONS_ALLOWED_WEB_ORIGINS", "https://web.example.com")
        monkeypatch.setenv("GLUONS_VAULT_KEK_B64", base64.b64encode(os.urandom(32)).decode())
        monkeypatch.setenv("GLUONS_SIGNING_KEY_B64", base64.b64encode(os.urandom(32)).decode())
        get_settings.cache_clear()
        hosted_key = f"hosted-{uuid4()}"
        for _ in range(4):
            ratelimit.hit_key("email_code_destination", hosted_key)
        with pytest.raises(GluonsError) as exc:
            ratelimit.hit_key("email_code_destination", hosted_key)
        assert exc.value.code == "RATE_LIMITED"
        assert exc.value.status == 429
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        get_settings().rate_limits_enabled = prior_rate_limits
