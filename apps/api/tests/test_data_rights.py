"""Every business record is either offered for export or named as excluded, and is erased or kept for a stated reason.
Closing an account does the same for the person. Real PostgreSQL, restricted role."""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from gluons import account, data_export, deletion, identity, mail
from gluons.api.app import create_app
from gluons.core import GluonsError, new_id, sha256_hex, utcnow
from gluons.db.models import (
    AgentBinding,
    AuditEvent,
    Base,
    ExternalIdentityLink,
    IdentitySession,
    Invitation,
    Membership,
    OAuthToken,
    Organization,
    OwnerPasskey,
    ShopifyInstall,
    User,
    UserToken,
)
from gluons.db.session import public_tx, system_tx, tenant_tx, user_tx
from helpers import PASSWORD, World, add_member, make_user
from test_assistant_oauth import issue

# Tables without a business id. Each needs a reason here, so a new one is noticed.
NOT_ABOUT_ONE_BUSINESS = {
    "users", "user_tokens", "identity_sessions", "owner_passkeys", "external_identity_links", "app_devices",  # covered by account export and closing
    "passkey_challenges", "passkey_sign_in_challenges", "email_sign_in_challenges", "external_identity_intents",  # expire within minutes
    "rate_limits", "oauth_clients", "model_descriptors", "model_eval_results", "skill_evidence", "skill_versions",  # not about a person
}


def business_tables() -> set[str]:
    return {name for name, table in Base.metadata.tables.items()
            if name == "organizations" or {"tenant_id", "claimed_tenant_id"} & set(table.c.keys())}


def test_every_table_is_either_about_a_business_or_listed_as_not():
    assert set(Base.metadata.tables) - business_tables() == NOT_ABOUT_ONE_BUSINESS


def test_every_business_table_is_exported_or_excluded_with_a_reason():
    exported = {model.__tablename__ for model, _, _ in data_export.DATASETS.values()}
    assert exported.isdisjoint(data_export.EXCLUDED)
    assert exported | set(data_export.EXCLUDED) == business_tables()
    assert all(len(reason) > 10 for reason in data_export.EXCLUDED.values())


def test_every_business_table_is_erased_cleared_or_kept_with_a_reason():
    purged, system_purged = set(deletion.PURGED), set(deletion.SYSTEM_PURGED)
    # A kept row may still have its content cleared, so these two may name the same table.
    kept = set(deletion.SCRUBBED) | set(deletion.RETAINED_TABLES)
    assert purged | system_purged | kept == business_tables()
    assert not purged & system_purged and not (purged | system_purged) & kept, "a table is erased or kept, never both"


def test_the_database_has_no_business_table_the_models_forgot():
    with system_tx() as session:
        # The catalog, because information_schema hides tables this role has no grant on.
        found = set(session.execute(text("select c.relname from pg_attribute a join pg_class c on c.oid = a.attrelid "
                                         "where c.relkind in ('r', 'p') and c.relnamespace = 'public'::regnamespace "
                                         "and a.attname in ('tenant_id', 'claimed_tenant_id')")).scalars())
    assert found | {"organizations"} == business_tables()


def closed_business(world) -> None:
    deletion.request_deletion(world.owner, confirm_name="Acme Foods", export_acknowledged=True)
    with tenant_tx(world.tenant_id) as session:
        session.get(Organization, world.tenant_id).deleted_at = utcnow() - timedelta(days=31)


def test_purge_removes_store_installation_state(world):
    install_id = new_id("shi")
    with system_tx() as session:
        session.add(ShopifyInstall(id=install_id, shop="acme.myshopify.com", state_hash=sha256_hex(install_id), scopes=["read_products"],
                                   credential_sealed="sealed", claimed_tenant_id=world.tenant_id, status="claimed",
                                   expires_at=utcnow() + timedelta(minutes=30)))
    closed_business(world)
    deletion.purge(world.tenant_id)
    with system_tx() as session:
        assert session.get(ShopifyInstall, install_id) is None


def test_a_purge_interrupted_between_roles_is_finished_later(world, monkeypatch):
    from gluons.db import session as database

    closed_business(world)
    working = database.system_tx
    monkeypatch.setattr(database, "system_tx", lambda: (_ for _ in ()).throw(RuntimeError("worker lost")))
    with pytest.raises(RuntimeError):
        deletion.purge(world.tenant_id)
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Organization, world.tenant_id).purged_at is None
    monkeypatch.setattr(database, "system_tx", working)
    assert deletion.purge_due() >= 1
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Organization, world.tenant_id).purged_at is not None


def test_an_invited_address_never_enters_the_permanent_record(world):
    identity.invite_member(world.owner, "someone-invited@example.com", "viewer")
    with tenant_tx(world.tenant_id) as session:
        assert "someone-invited" not in json.dumps([row.data for row in session.scalars(select(AuditEvent))])


# --- the person's own account ----------------------------------------------------------------------

def signed_in(email: str) -> identity.SessionView:
    return identity.resolve_session(identity.login(email, PASSWORD, ip="203.0.113.9", user_agent="Test browser").token)


@pytest.fixture
def partner(world):
    """A second owner with a passkey, a linked Google account, an assistant and an invitation they sent."""
    user_id, email = make_user()
    member = add_member(world.tenant_id, user_id, "owner")
    with user_tx(user_id) as session:
        session.add(OwnerPasskey(user_id=user_id, credential_id=new_id("cred").encode(), public_key=b"key", sign_count=0))
        session.add(ExternalIdentityLink(id=new_id("eil"), user_id=user_id, issuer="https://accounts.google.com", subject=f"google-{user_id}"))
    issue(SimpleNamespace(owner=member, user_id=user_id, tenant_id=world.tenant_id))
    identity.invite_member(member, "invited-by-partner@example.com", "viewer")
    return user_id, email


def test_the_account_copy_holds_the_person_and_no_way_to_sign_in_as_them(world, partner):
    user_id, email = partner
    view = signed_in(email)
    copy = account.export(view)
    assert copy["profile"]["email"] == email and copy["profile"]["id"] == user_id
    assert copy["sign_in_methods"]["password"] is True and copy["sign_in_methods"]["passkey"]["added_at"]
    assert copy["sign_in_methods"]["linked_accounts"][0]["account_id"] == f"google-{user_id}"
    assert copy["sessions"][0]["network_address"] == "203.0.113.9"
    assert [(b["name"], b["role"], [a["status"] for a in b["assistants"]]) for b in copy["businesses"]] == [("Acme Foods", "owner", ["active"])]
    with user_tx(user_id) as session:
        user = session.get(User, user_id)
        secrets = [user.password_hash, *session.scalars(select(IdentitySession.token_hash).where(IdentitySession.user_id == user_id)),
                   *session.scalars(select(UserToken.token_hash).where(UserToken.user_id == user_id))]
    written = json.dumps(copy)
    assert all(secret not in written for secret in secrets)


def test_closing_ends_every_way_in_and_erases_the_person(world, partner, monkeypatch):
    user_id, email = partner
    letters = []
    monkeypatch.setattr(mail, "send", lambda to, subject, body: letters.append((to, subject)))
    view = signed_in(email)
    assert account.close(view, confirm_email=email.upper()) == {"status": "closed", "businesses_left": 1}
    assert letters == [(email, "Your Gluons account is closed")]

    with pytest.raises(GluonsError):
        identity.login(email, PASSWORD)
    with user_tx(user_id) as session:
        user = session.get(User, user_id)
        assert user.disabled_at and user.email == f"closed-{user_id}@account.invalid" and user.display_name == "Closed account"
        assert not any((user.password_hash, user.mfa_secret_ref, user.mfa_recovery_hashes, user.email_verified_at))
        assert session.get(OwnerPasskey, user_id) is None
        link = session.scalar(select(ExternalIdentityLink).where(ExternalIdentityLink.user_id == user_id))
        assert link.subject.startswith("erased:") and link.revoked_at
        rows = session.scalars(select(IdentitySession).where(IdentitySession.user_id == user_id)).all()
        assert rows and all(row.revoked_at and row.ip is None and row.user_agent is None for row in rows)
    with tenant_tx(world.tenant_id) as session:
        assert session.scalar(select(Membership).where(Membership.user_id == user_id)).removed_at
        assert session.scalar(select(AgentBinding).where(AgentBinding.user_id == user_id)).status == "revoked"
        assert all(row.revoked_at for row in session.scalars(select(OAuthToken)))
        assert session.scalar(select(Invitation).where(Invitation.invited_by == user_id)).revoked_at
        left = session.scalar(select(AuditEvent).where(AuditEvent.event_type == "member.left"))
        assert left.actor_id == user_id and email not in json.dumps(left.data)
        # The remaining owner is untouched.
        assert identity.active_owners(session, world.tenant_id) == 1


def test_the_same_address_and_google_account_can_start_again(world, partner):
    user_id, email = partner
    account.close(signed_in(email), confirm_email=email)
    again, _ = make_user(email)
    assert again != user_id
    with user_tx(again) as session:
        session.add(ExternalIdentityLink(id=new_id("eil"), user_id=again, issuer="https://accounts.google.com", subject=f"google-{user_id}"))
    assert identity.list_organizations(again) == []


def test_the_only_owner_is_told_which_business_needs_them(world):
    with public_tx() as session:
        email = session.get(User, world.user_id).email
    other = identity.create_organization(world.user_id, "Second Shop")
    # A business that is already closing does not hold the person back.
    closing = identity.create_organization(world.user_id, "Closing Shop")
    deletion.request_deletion(identity.principal_for_user(world.user_id, closing), confirm_name="Closing Shop", export_acknowledged=True)
    view = signed_in(email)
    assert {row["name"] for row in account.status(view)["only_owner_of"]} == {"Acme Foods", "Second Shop"}
    with pytest.raises(GluonsError) as error:
        account.close(view, confirm_email=email)
    assert error.value.code == "ONLY_OWNER" and "Second Shop" in error.value.message
    assert identity.principal_for_user(world.user_id, other).role.value == "owner"
    assert identity.resolve_session(identity.login(email, PASSWORD).token).email == email


def test_an_old_session_or_a_wrong_address_closes_nothing(partner):
    user_id, email = partner
    view = signed_in(email)
    with pytest.raises(GluonsError) as error:
        account.close(view, confirm_email="someone@example.com")
    assert error.value.code == "VALIDATION_FAILED"
    with user_tx(user_id) as session:
        session.get(IdentitySession, view.session_id).created_at = utcnow() - timedelta(minutes=11)
    with pytest.raises(GluonsError) as error:
        account.close(view, confirm_email=email)
    assert error.value.code == "SIGN_IN_AGAIN" and "close your account" in error.value.message
    assert signed_in(email).email == email


def test_a_password_alone_is_not_enough_when_an_authenticator_is_on(partner):
    import pyotp

    user_id, email = partner
    secret = identity.begin_mfa_enrollment(user_id)["secret"]
    identity.confirm_mfa_enrollment(user_id, pyotp.TOTP(secret).now())
    view = signed_in(email)
    for attempt in (lambda: account.export(view), lambda: account.status(view), lambda: account.close(view, confirm_email=email)):
        with pytest.raises(GluonsError) as error:
            attempt()
        assert error.value.code == "AUTH_REQUIRED"


def test_closing_leaves_other_businesses_and_people_alone(world, partner):
    other = World.create("Other Business")
    account.close(signed_in(partner[1]), confirm_email=partner[1])
    assert identity.principal_for_user(other.user_id, other.tenant_id).role.value == "owner"
    assert identity.principal_for_user(world.user_id, world.tenant_id).role.value == "owner"


def test_the_routes_need_a_csrf_token_and_clear_the_browser(partner):
    client = TestClient(create_app())
    signed = client.post("/v1/auth/login", json={"email": partner[1], "password": PASSWORD}).json()
    body = {"confirm_email": partner[1]}
    assert client.post("/v1/auth/account/export").status_code == 403
    assert client.post("/v1/auth/account/close", json=body).status_code == 403
    headers = {"X-CSRF-Token": signed["csrf_token"]}
    copy = client.post("/v1/auth/account/export", headers=headers)
    assert copy.headers["cache-control"] == "no-store" and "gluons-account.json" in copy.headers["content-disposition"]
    assert client.get("/v1/auth/account").json() == {"businesses": 1, "only_owner_of": []}
    assert client.post("/v1/auth/account/close", json=body, headers=headers).status_code == 200
    assert client.get("/v1/auth/session").status_code == 401


def test_an_assistant_that_was_connected_stops_with_the_account(world):
    from gluons.oauth import service as oauth

    _, _, pair = issue(world)
    with public_tx() as session:
        email = session.get(User, world.user_id).email
    other, _ = make_user()
    add_member(world.tenant_id, other, "owner")
    account.close(signed_in(email), confirm_email=email)
    with pytest.raises(GluonsError) as error:
        oauth.resolve_access_token(pair["access_token"])
    assert error.value.code == "AUTH_REQUIRED"
