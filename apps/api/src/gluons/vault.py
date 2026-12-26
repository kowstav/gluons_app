"""Envelope encryption for provider credentials.

Each secret has its own data key. The data key is wrapped by a key-encryption key held
in Cloud KMS (hosted) or the environment (local). Ciphertext is bound to its tenant and
secret id through AES-GCM associated data, so a row copied into another tenant cannot be
decrypted. Plaintext leaves this module only for connector code, never for a model,
tool result or log.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from functools import lru_cache
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.orm import Session

from gluons.config import Settings, get_settings
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import VaultSecret


class KeyProvider(Protocol):
    def wrap(self, dek: bytes, aad: bytes) -> tuple[bytes, str]:
        """The wrapped key, and the exact key version that wrapped it."""
        ...

    def unwrap(self, wrapped: bytes, aad: bytes) -> bytes: ...


class LocalKeyProvider:
    def __init__(self, kek: bytes, previous: tuple[bytes, ...] = ()) -> None:
        self._aead = AESGCM(kek)
        self._previous = [AESGCM(key) for key in previous]
        self._ref = f"local-kek-{hashlib.sha256(kek).hexdigest()[:12]}"

    def wrap(self, dek: bytes, aad: bytes) -> tuple[bytes, str]:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, dek, aad), self._ref

    def unwrap(self, wrapped: bytes, aad: bytes) -> bytes:
        for aead in self._previous:
            try:
                return aead.decrypt(wrapped[:12], wrapped[12:], aad)
            except InvalidTag:
                continue
        return self._aead.decrypt(wrapped[:12], wrapped[12:], aad)


class GcpKmsKeyProvider:
    def __init__(self, key_name: str) -> None:
        from google.cloud import kms  # imported lazily: optional 'gcp' extra

        self._client = kms.KeyManagementServiceClient()
        self._name = key_name

    def wrap(self, dek: bytes, aad: bytes) -> tuple[bytes, str]:
        response = self._client.encrypt(
            request={"name": self._name, "plaintext": dek, "additional_authenticated_data": aad}
        )
        # Cloud KMS names the key version it used. Knowing it is what makes an old version safe to retire.
        return response.ciphertext, response.name or self._name

    def unwrap(self, wrapped: bytes, aad: bytes) -> bytes:
        response = self._client.decrypt(
            request={"name": self._name, "ciphertext": wrapped, "additional_authenticated_data": aad}
        )
        return response.plaintext


@lru_cache(maxsize=4)
def _provider_for(kms_key_name: str | None, kek_bytes: bytes | None, previous: tuple[bytes, ...] = ()) -> KeyProvider:
    if kms_key_name:
        return GcpKmsKeyProvider(kms_key_name)
    assert kek_bytes is not None
    return LocalKeyProvider(kek_bytes, previous)


def key_provider(settings: Settings | None = None) -> KeyProvider:
    """Reused across calls so Cloud KMS channels are not rebuilt on every credential read."""
    settings = settings or get_settings()
    if settings.kms_key_name:
        return _provider_for(settings.kms_key_name, None)
    previous = tuple(settings.key_bytes(value.strip()) for value in settings.vault_previous_keks_b64.split(",") if value.strip())
    return _provider_for(None, settings.key_bytes(settings.vault_kek_b64), previous)


def secret_aad(scope: str, secret_id: str) -> bytes:
    return f"{scope}|{secret_id}".encode()


def _seal(provider: KeyProvider, plaintext: bytes, aad: bytes) -> tuple[str, str, str]:
    dek = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(12)
    ciphertext = nonce + AESGCM(dek).encrypt(nonce, plaintext, aad)
    wrapped, ref = provider.wrap(dek, aad)
    return base64.b64encode(ciphertext).decode(), base64.b64encode(wrapped).decode(), ref


def rewrap(provider: KeyProvider, wrapped_b64: str, aad: bytes) -> tuple[str, str]:
    """Move one data key to the current key version. The secret itself is never decrypted."""
    wrapped, ref = provider.wrap(provider.unwrap(base64.b64decode(wrapped_b64), aad), aad)
    return base64.b64encode(wrapped).decode(), ref


def _open(provider: KeyProvider, ciphertext_b64: str, wrapped_b64: str, aad: bytes) -> bytes:
    raw = base64.b64decode(ciphertext_b64)
    dek = provider.unwrap(base64.b64decode(wrapped_b64), aad)
    return AESGCM(dek).decrypt(raw[:12], raw[12:], aad)


def store(session: Session, tenant_id: str, purpose: str, secret: dict[str, Any]) -> str:
    secret_id = new_id("sec")
    ciphertext, wrapped, ref = _seal(key_provider(), json.dumps(secret).encode(), secret_aad(tenant_id, secret_id))
    session.add(
        VaultSecret(
            id=secret_id,
            tenant_id=tenant_id,
            purpose=purpose,
            ciphertext=ciphertext,
            wrapped_dek=wrapped,
            kek_ref=ref,
        )
    )
    session.flush()
    return secret_id


def read(session: Session, tenant_id: str, secret_id: str) -> dict[str, Any]:
    row = session.get(VaultSecret, secret_id)
    if row is None or row.tenant_id != tenant_id or row.destroyed_at is not None:
        raise GluonsError("CONNECTION_REQUIRED", "Stored credential is unavailable.", status=409)
    plaintext = _open(key_provider(), row.ciphertext, row.wrapped_dek, secret_aad(tenant_id, secret_id))
    return json.loads(plaintext)


def replace(session: Session, tenant_id: str, secret_id: str, secret: dict[str, Any]) -> None:
    # Locked, so a key rotation running now can't leave the new secret marked with another key version.
    row = session.get(VaultSecret, secret_id, with_for_update=True, populate_existing=True)
    if row is None or row.tenant_id != tenant_id:
        raise GluonsError("CONNECTION_REQUIRED", "Stored credential is unavailable.", status=409)
    row.ciphertext, row.wrapped_dek, row.kek_ref = _seal(key_provider(), json.dumps(secret).encode(), secret_aad(tenant_id, secret_id))
    row.rotated_at = utcnow()


def destroy(session: Session, tenant_id: str, secret_id: str) -> None:
    """Keeps the row for audit and removes the key material, so nothing can be decrypted."""
    row = session.get(VaultSecret, secret_id)
    if row is None or row.tenant_id != tenant_id or row.destroyed_at is not None:
        return
    row.ciphertext = ""
    row.wrapped_dek = ""
    row.destroyed_at = utcnow()


def seal_global(scope: str, secret: str) -> str:
    """For user-level secrets (TOTP seed), which belong to no tenant."""
    record_id = new_id("usr")
    ciphertext, wrapped, ref = _seal(key_provider(), secret.encode(), secret_aad(scope, record_id))
    return json.dumps({"id": record_id, "c": ciphertext, "w": wrapped, "k": ref})


def global_ref(sealed: str) -> str | None:
    return json.loads(sealed).get("k")


def rewrap_global(provider: KeyProvider, scope: str, sealed: str) -> str:
    data = json.loads(sealed)
    data["w"], data["k"] = rewrap(provider, data["w"], secret_aad(scope, data["id"]))
    return json.dumps(data)


def open_global(scope: str, sealed: str) -> str:
    data = json.loads(sealed)
    return _open(key_provider(), data["c"], data["w"], secret_aad(scope, data["id"])).decode()
