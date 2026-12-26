"""Rotating the encryption key moves every stored credential, loses none, and says when the old key can go."""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
from datetime import timedelta
from types import SimpleNamespace

import pyotp
import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select

from gluons import cli, identity, vault, vault_rotation
from gluons.config import get_settings
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import ShopifyInstall, User, VaultSecret
from gluons.db.session import public_tx, system_tx, tenant_tx
from helpers import World


def forget_unreadable():
    """Other tests forge rows that no key opens. They would be counted here, so they go first."""
    with system_tx() as session:
        for row in session.scalars(select(VaultSecret).where(VaultSecret.destroyed_at.is_(None))):
            try:
                vault.rewrap(vault.key_provider(), row.wrapped_dek, vault.secret_aad(row.tenant_id, row.id))
            except InvalidTag:
                session.delete(row)


@pytest.fixture
def new_key(monkeypatch):
    """Switch to a new local key. The old one still opens old secrets unless it is forgotten."""
    settings = get_settings()
    seen = [settings.vault_kek_b64]
    forget_unreadable()
    under_way = vault_rotation._short_lived
    monkeypatch.setattr(vault_rotation, "_short_lived", lambda session: 0)  # Other tests leave sign-ins open.

    def switch(*, forget: bool = False) -> None:
        monkeypatch.setattr(settings, "vault_previous_keks_b64", "" if forget else ",".join(seen))
        seen.append(base64.b64encode(os.urandom(32)).decode())
        monkeypatch.setattr(settings, "vault_kek_b64", seen[-1])

    switch.under_way = under_way
    yield switch
    # The database is shared, so everything goes back to the key the other tests use.
    monkeypatch.setattr(settings, "vault_previous_keks_b64", ",".join(seen))
    monkeypatch.setattr(settings, "vault_kek_b64", seen[0])
    vault_rotation.rotate()
    forget_unreadable()


def put(world, value="abc"):
    with tenant_tx(world.tenant_id) as session:
        return vault.store(session, world.tenant_id, "t", {"access_token": value})


def get(world, secret_id):
    with tenant_tx(world.tenant_id) as session:
        return vault.read(session, world.tenant_id, secret_id)["access_token"]


def row(world, secret_id):
    with tenant_tx(world.tenant_id) as session:
        return session.get(VaultSecret, secret_id)


def test_rotation_moves_every_business_and_the_old_key_can_then_be_forgotten(world, new_key, monkeypatch):
    other = World.create("Harbor Prints")
    mine, theirs, gone = put(world), put(other, "xyz"), put(world)
    with tenant_tx(world.tenant_id) as session:
        vault.destroy(session, world.tenant_id, gone)
    before = row(world, mine)
    new_key()
    assert get(world, mine) == "abc", "old secrets open before the rotation"
    waiting = vault_rotation.status()
    assert waiting["credentials_on_an_older_key"] >= 2 and waiting["older_keys_can_be_retired"] is False
    report = vault_rotation.rotate()
    assert report["credentials_on_an_older_key"] == 0 == report["unreadable"] and report["older_keys_can_be_retired"] is True
    after = row(world, mine)
    assert after.ciphertext == before.ciphertext, "the credential itself was never opened"
    assert after.wrapped_dek != before.wrapped_dek and after.kek_ref == vault_rotation.current_ref() != before.kek_ref
    assert after.rotated_at is None, "a new key is not a new credential"
    monkeypatch.setattr(get_settings(), "vault_previous_keks_b64", "")
    assert (get(world, mine), get(other, theirs)) == ("abc", "xyz")
    assert row(world, gone).wrapped_dek == ""
    assert vault_rotation.rotate()["moved"] == 0


def test_an_authenticator_still_works_after_the_key_changes(world, new_key, monkeypatch):
    enrolled = identity.begin_mfa_enrollment(world.user_id)
    secret = pyotp.parse_uri(enrolled["otpauth_uri"]).secret
    with public_tx() as session:
        user = session.get(User, world.user_id)
        # Sealed before keys were recorded, as every authenticator on staging is.
        old = json.loads(user.mfa_secret_ref)
        old.pop("k")
        user.mfa_secret_ref = json.dumps(old)
    new_key()
    assert vault_rotation.status()["authenticators_on_an_older_key"] >= 1
    assert vault_rotation.rotate()["authenticators_on_an_older_key"] == 0
    monkeypatch.setattr(get_settings(), "vault_previous_keks_b64", "")
    with public_tx() as session:
        assert vault.open_global(f"mfa:{world.user_id}", session.scalar(select(User.mfa_secret_ref).where(User.id == world.user_id))) == secret


def test_an_old_key_stays_while_a_store_install_still_needs_it(world, new_key, monkeypatch):
    new_key()
    vault_rotation.rotate()
    monkeypatch.setattr(vault_rotation, "_short_lived", new_key.under_way)
    with public_tx() as session:
        before = new_key.under_way(session)
        session.add_all([ShopifyInstall(id=new_id("ins"), shop="double.myshopify.com", state_hash=new_id("h"), scopes=[], credential_sealed="sealed",
                                        expires_at=utcnow() + timedelta(minutes=minutes)) for minutes in (10, -10)])
    status = vault_rotation.status()
    assert status["sign_ins_under_way"] == before + 1 and status["older_keys_can_be_retired"] is False


def test_a_secret_that_cannot_be_opened_is_left_alone_and_reported(world, new_key):
    lost = put(world, "lost")
    before = row(world, lost)
    new_key(forget=True)
    good = put(world, "good")
    report = vault_rotation.rotate()
    assert report["unreadable"] >= 1 and report["older_keys_can_be_retired"] is False
    after = row(world, lost)
    assert (after.wrapped_dek, after.ciphertext, after.kek_ref) == (before.wrapped_dek, before.ciphertext, before.kek_ref)
    assert get(world, good) == "good"


def test_a_stopped_rotation_carries_on(world, new_key):
    kept = [put(world, str(number)) for number in range(5)]
    new_key()
    assert vault_rotation.rotate(limit=2)["moved"] == 2
    assert vault_rotation.status()["credentials_on_an_older_key"] >= 3
    assert vault_rotation.rotate()["credentials_on_an_older_key"] == 0
    assert [get(world, item) for item in kept] == ["0", "1", "2", "3", "4"]


def test_a_credential_refreshed_during_the_rotation_keeps_its_new_value(world, new_key):
    ids = [put(world, "old") for _ in range(8)]
    new_key()
    failures = []

    def refresh():
        try:
            for item in ids:
                with tenant_tx(world.tenant_id) as session:
                    vault.replace(session, world.tenant_id, item, {"access_token": "new"})
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=refresh), threading.Thread(target=vault_rotation.rotate)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    vault_rotation.rotate()
    assert failures == [] and [get(world, item) for item in ids] == ["new"] * 8
    assert {row(world, item).kek_ref for item in ids} == {vault_rotation.current_ref()}


def test_rotation_cannot_move_a_secret_into_another_business(world, new_key):
    other = World.create("Other")
    mine = row(world, put(world))
    with tenant_tx(other.tenant_id) as session:
        session.add(VaultSecret(id=mine.id + "x", tenant_id=other.tenant_id, purpose="t", ciphertext=mine.ciphertext,
                                wrapped_dek=mine.wrapped_dek, kek_ref=mine.kek_ref))
    new_key()
    assert vault_rotation.rotate()["unreadable"] >= 1
    with pytest.raises(Exception):  # noqa: B017 - authenticated decryption must still fail
        get(other, mine.id + "x")


def test_cloud_kms_records_the_version_that_wrapped_each_secret(monkeypatch):
    """The Cloud KMS client is replaced here. A drill against real Cloud KMS on staging is still to do."""
    class Kms:
        primary = 1

        def encrypt(self, request):
            body = json.dumps({"v": self.primary, "p": request["plaintext"].hex(), "a": request["additional_authenticated_data"].hex()}).encode()
            return SimpleNamespace(ciphertext=body, name=f"{request['name']}/cryptoKeyVersions/{self.primary}")

        def decrypt(self, request):
            body = json.loads(request["ciphertext"])
            if body["a"] != request["additional_authenticated_data"].hex():
                raise ValueError("wrong associated data")
            return SimpleNamespace(plaintext=bytes.fromhex(body["p"]))

    provider = object.__new__(vault.GcpKmsKeyProvider)
    provider._client, provider._name = Kms(), "projects/p/locations/l/keyRings/r/cryptoKeys/provider-credentials"
    wrapped, first = provider.wrap(b"k" * 32, b"aad")
    provider._client.primary = 2
    moved, second = vault.rewrap(provider, base64.b64encode(wrapped).decode(), b"aad")
    assert (first[-1], second[-1]) == ("1", "2") and provider.unwrap(base64.b64decode(moved), b"aad") == b"k" * 32


def test_the_command_reports_counts_and_no_secret(world, new_key, monkeypatch, capsys):
    put(world, "do-not-print")
    new_key()
    for arguments in (["--check"], []):
        monkeypatch.setattr(sys, "argv", ["gluons", "rotate-keys", *arguments])
        assert cli.main() == 0
    checked, rotated = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert checked["older_keys_can_be_retired"] is False and rotated["older_keys_can_be_retired"] is True
    assert "do-not-print" not in str([checked, rotated])


def test_reading_with_the_wrong_key_never_says_the_secret(world, new_key):
    secret = put(world, "abc")
    new_key(forget=True)
    with pytest.raises(Exception) as error:  # noqa: PT011
        get(world, secret)
    assert not isinstance(error.value, GluonsError) and "abc" not in str(error.value)
