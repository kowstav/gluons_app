"""Resumable setup stays tenant-scoped and never grants provider authority."""
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gluons import data_export, deletion, identity, launch, setup_sessions, vault
from gluons.api.app import create_app
from gluons.connections import service
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Connection, ConnectionSession, Organization
from gluons.db.session import tenant_tx
from helpers import PASSWORD


@pytest.fixture
def owner(world):
    return replace(world.owner, session_id="owner-browser")


def create(owner, key="setup-key-123"):
    return setup_sessions.start(owner, intent="business_launch", launch_plan_id=None, idempotency_key=key)


def test_setup_view_matches_published_contract_example(owner):
    path = Path(__file__).resolve().parents[3] / "docs/execution/contracts/setup-view.example.json"
    example = json.loads(path.read_text(encoding="utf-8-sig"))
    actual = create(owner)
    assert set(actual) == set(example)
    assert set(actual["next_actions"][0]) == set(example["next_actions"][0])
    assert actual["notice"] == example["notice"]


def test_idempotent_create_and_versioned_existing_connection(owner):
    initial = create(owner)
    assert create(owner) == initial
    assert setup_sessions.list_sessions(replace(owner, session_id="after-sign-in"))[0]["id"] == initial["id"]
    with pytest.raises(GluonsError):
        setup_sessions.start(owner, intent="business_launch", launch_plan_id="different", idempotency_key="setup-key-123")
    connection = service.begin_session(owner, "gmail", capabilities=["read_order_messages"])
    attached = setup_sessions.attach_connection(owner, initial["id"], connection["session_id"], 1)
    assert attached["connection"]["status"] in {"needs_configuration", "requires_external_authorization"}
    assert attached["version"] == 2
    with pytest.raises(GluonsError) as exc:
        setup_sessions.attach_connection(owner, initial["id"], connection["session_id"], 1)
    assert exc.value.status == 409
    assert setup_sessions.get(replace(owner, session_id="new-login"), initial["id"])["connection"] == attached["connection"]


def test_connection_request_is_atomic_and_idempotent(world, owner, monkeypatch):
    setup = create(owner)
    original = service.begin_session_in_transaction

    def fail_after_create(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic interruption")

    monkeypatch.setattr(service, "begin_session_in_transaction", fail_after_create)
    args = {"provider": "gmail", "capabilities": ["read_messages"], "expected_version": 1, "idempotency_key": "connection-key-123"}
    with pytest.raises(RuntimeError):
        setup_sessions.request_connection(owner, setup["id"], **args)
    with tenant_tx(world.tenant_id) as session:
        assert session.scalars(select(ConnectionSession)).all() == []
    monkeypatch.setattr(service, "begin_session_in_transaction", original)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: setup_sessions.request_connection(owner, setup["id"], **args), range(2)))
    assert responses[0] == responses[1] and responses[0]["version"] == 2
    with tenant_tx(world.tenant_id) as session:
        assert len(session.scalars(select(ConnectionSession)).all()) == 1


def test_next_action_follows_account_confirmation_and_health(world, owner):
    setup = create(owner)
    requested = setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["read_messages"],
                                                   expected_version=1, idempotency_key="connection-health-key")
    session_id = requested["connection"]["id"]
    with tenant_tx(world.tenant_id, world.user_id) as session:
        handoff = session.get(ConnectionSession, session_id)
        ref = vault.store(session, world.tenant_id, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
                             external_account_id="synthetic-account", account_display="test@example.com", created_by=world.user_id,
                             credential_ref=ref, status="connected", granted_scopes=handoff.requested_scopes, last_checked_at=utcnow(),
                             metadata_json={"account_email": "test@example.com"})
        session.add(account)
        session.flush()
        handoff.connection_id, handoff.status = account.id, "authorized"
        account_id = account.id
    assert setup_sessions.get(owner, setup["id"])["next_actions"][0]["code"] == "confirm_account"
    with tenant_tx(world.tenant_id) as session:
        account = session.get(Connection, account_id)
        account.account_confirmed_at = utcnow()
        # Match the existing callback's operational Gmail scope requirement.
        account.granted_scopes = [scope for scope in account.granted_scopes if "/auth/gmail." in scope]
    assert setup_sessions.get(owner, setup["id"])["next_actions"] == []
    with tenant_tx(world.tenant_id) as session:
        account = session.get(Connection, account_id)
        required = list(account.granted_scopes)
        account.granted_scopes = []
    assert setup_sessions.get(owner, setup["id"])["next_actions"][0]["code"] == "verify_account"
    with tenant_tx(world.tenant_id) as session:
        session.get(Connection, account_id).granted_scopes = required
    with tenant_tx(world.tenant_id) as session:
        session.get(Connection, account_id).metadata_json = {"account_email": "different@example.com"}
    assert setup_sessions.get(owner, setup["id"])["next_actions"][0]["code"] == "reconnect_account"
    with tenant_tx(world.tenant_id) as session:
        session.get(Connection, account_id).status = "disconnected"
    assert setup_sessions.get(owner, setup["id"])["next_actions"][0]["code"] == "reconnect_account"
    restarted = setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["read_messages"],
                                                   expected_version=2, idempotency_key="connection-restart-key")
    assert restarted["connection"]["id"] != session_id and restarted["version"] == 3


def test_reuse_requires_confirmed_fresh_matching_account_and_degrades_on_revocation(world, owner):
    setup = create(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        secret = vault.store(session, world.tenant_id, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
                             external_account_id="synthetic-subject", account_display="owner@example.com", created_by=world.user_id,
                             credential_ref=secret, status="connected", granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                             last_checked_at=utcnow(), metadata_json={"account_email": "owner@example.com"})
        session.add(account)
        account_id = account.id
    args = {"connection_id": account_id, "capabilities": ["read_messages"], "expected_version": 1}
    with pytest.raises(GluonsError):
        setup_sessions.reuse_connection(owner, setup["id"], **args)
    with tenant_tx(world.tenant_id) as session:
        session.get(Connection, account_id).account_confirmed_at = utcnow()
    ready = setup_sessions.reuse_connection(owner, setup["id"], **args)
    assert ready["connection"]["kind"] == "existing_connection" and ready["next_actions"] == []
    assert setup_sessions.reuse_connection(owner, setup["id"], **args) == ready
    with tenant_tx(world.tenant_id) as session:
        assert session.scalars(select(ConnectionSession)).all() == []
    with pytest.raises(GluonsError):
        setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["read_messages"],
                                          expected_version=2, idempotency_key="avoid-duplicate-setup")
    with tenant_tx(world.tenant_id) as session:
        session.get(Connection, account_id).status = "disconnected"
    assert setup_sessions.get(owner, setup["id"])["next_actions"][0]["code"] == "reconnect_account"
    restarted = setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["read_messages"],
                                                   expected_version=2, idempotency_key="reconnect-selected-account")
    assert restarted["connection"]["id"] != account_id


@pytest.mark.parametrize("change", ["stale", "scope", "identity", "expired"])
def test_reuse_rejects_unhealthy_or_insufficient_gmail(world, owner, change):
    setup = create(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        secret = vault.store(session, world.tenant_id, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
                             external_account_id="synthetic-subject", account_display="owner@example.com", created_by=world.user_id,
                             credential_ref=secret, status="connected", granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                             account_confirmed_at=utcnow(), last_checked_at=utcnow(), metadata_json={"account_email": "owner@example.com"})
        if change == "stale":
            account.last_checked_at = utcnow() - timedelta(days=2)
        elif change == "scope":
            account.granted_scopes = []
        elif change == "identity":
            account.metadata_json = {"account_email": "different@example.com"}
        else:
            account.token_expires_at = utcnow() - timedelta(seconds=1)
        session.add(account)
        account_id = account.id
    with pytest.raises(GluonsError):
        setup_sessions.reuse_connection(owner, setup["id"], connection_id=account_id,
                                        capabilities=["read_messages"], expected_version=1)


def test_reuse_cannot_bind_another_business_account(world, owner):
    setup = create(owner)
    other_org = identity.create_organization(world.user_id, "Other business")
    with tenant_tx(other_org, world.user_id) as session:
        secret = vault.store(session, other_org, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=other_org, provider="gmail", environment="production",
                             external_account_id="other-subject", account_display="other@example.com", created_by=world.user_id,
                             credential_ref=secret, status="connected", granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                             account_confirmed_at=utcnow(), last_checked_at=utcnow(), metadata_json={"account_email": "other@example.com"})
        session.add(account)
        account_id = account.id
    with pytest.raises(GluonsError):
        setup_sessions.reuse_connection(owner, setup["id"], connection_id=account_id,
                                        capabilities=["read_messages"], expected_version=1)
    assert setup_sessions.get(owner, setup["id"])["connection"] is None


def test_reuse_can_request_new_handoff_when_more_scope_is_needed(world, owner):
    setup = create(owner)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        secret = vault.store(session, world.tenant_id, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
                             external_account_id="synthetic-subject", account_display="owner@example.com", created_by=world.user_id,
                             credential_ref=secret, status="connected", granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                             account_confirmed_at=utcnow(), last_checked_at=utcnow(), metadata_json={"account_email": "owner@example.com"})
        session.add(account)
        account_id = account.id
    setup_sessions.reuse_connection(owner, setup["id"], connection_id=account_id,
                                    capabilities=["read_messages"], expected_version=1)
    handoff = setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["send_messages"],
                                                 expected_version=2, idempotency_key="upgrade-gmail-scopes")
    assert "https://www.googleapis.com/auth/gmail.send" in handoff["connection"]["requested_scopes"]


def test_resume_link_is_owner_authenticated_one_use_and_not_exported(world, owner):
    setup = create(owner)
    issued = setup_sessions.issue_resume_token(owner, setup["id"], 1)
    token = issued["resume_token"]
    other_org = identity.create_organization(world.user_id, "Other business")
    other = replace(identity.principal_for_user(world.user_id, other_org), session_id="different-web")
    with pytest.raises(GluonsError):
        setup_sessions.redeem(other, setup["id"], token)
    exported = data_export.export_page(owner, "setup_sessions")
    assert token not in str(exported) and "link_hash" not in str(exported) and "idempotency_hash" not in str(exported)
    resumed = setup_sessions.redeem(replace(owner, session_id="new-login"), setup["id"], token)
    assert resumed["id"] == setup["id"] and resumed["version"] == 3
    with pytest.raises(GluonsError):
        setup_sessions.redeem(owner, setup["id"], token)


def test_concurrent_redeem_allows_only_one(owner):
    setup = create(owner)
    token = setup_sessions.issue_resume_token(owner, setup["id"], 1)["resume_token"]
    def redeem(_):
        try:
            return setup_sessions.redeem(owner, setup["id"], token)["version"]
        except GluonsError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(redeem, range(2)))
    assert sorted(results) == [3, 409]


def test_setup_http_requires_auth_csrf_and_hides_resume_secret(world):
    with TestClient(create_app()) as client:
        assert client.post("/v1/setup-sessions", json={"intent": "business_launch"},
                           headers={"Idempotency-Key": "test-setup-key"}).status_code == 401
        login = client.post("/v1/auth/login", json={"email": world.email, "password": PASSWORD})
        headers = {"X-CSRF-Token": login.json()["csrf_token"], "Idempotency-Key": "test-setup-key"}
        assert client.post(f"/v1/organizations/{world.tenant_id}/select", headers=headers).status_code == 200
        setup = client.post("/v1/setup-sessions", json={"intent": "business_launch"}, headers=headers).json()
        assert client.post(f"/v1/setup-sessions/{setup['id']}/resume-token", json={"expected_version": 1}).status_code == 403
        issue = client.post(f"/v1/setup-sessions/{setup['id']}/resume-token", json={"expected_version": 1}, headers=headers)
        assert issue.status_code == 200 and issue.headers["cache-control"] == "no-store"
        token = issue.json()["resume_token"]
        assert token not in client.get(f"/v1/setup-sessions/{setup['id']}").text
        redeem = client.post(f"/v1/setup-sessions/{setup['id']}/redeem", json={"resume_token": token}, headers=headers)
        assert redeem.status_code == 200 and redeem.headers["cache-control"] == "no-store"
        assert client.post(f"/v1/setup-sessions/{setup['id']}/redeem", json={"resume_token": token}, headers=headers).status_code == 409


def test_setup_http_reuses_the_selected_confirmed_account(world):
    with tenant_tx(world.tenant_id, world.user_id) as session:
        secret = vault.store(session, world.tenant_id, "gmail", {"access_token": "synthetic"})
        account = Connection(id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
                             external_account_id="synthetic-subject", account_display="owner@example.com", created_by=world.user_id,
                             credential_ref=secret, status="connected", granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                             account_confirmed_at=utcnow(), last_checked_at=utcnow(), metadata_json={"account_email": "owner@example.com"})
        session.add(account)
        account_id = account.id
    with TestClient(create_app()) as client:
        login = client.post("/v1/auth/login", json={"email": world.email, "password": PASSWORD})
        headers = {"X-CSRF-Token": login.json()["csrf_token"], "Idempotency-Key": "reuse-http-key"}
        assert client.post(f"/v1/organizations/{world.tenant_id}/select", headers=headers).status_code == 200
        setup = client.post("/v1/setup-sessions", json={"intent": "business_launch"}, headers=headers).json()
        response = client.post(f"/v1/setup-sessions/{setup['id']}/connection/reuse", headers=headers,
                               json={"connection_id": account_id, "capabilities": ["read_messages"], "expected_version": 1})
        assert response.status_code == 200 and response.json()["connection"]["account_display"] == "owner@example.com"
        assert response.json()["next_actions"] == []


def test_expired_link_can_be_replaced_and_purge_erases_setup(world, owner):
    setup = create(owner)
    token = setup_sessions.issue_resume_token(owner, setup["id"], 1)["resume_token"]
    with tenant_tx(world.tenant_id) as session:
        org = session.get(Organization, world.tenant_id)
        records = deepcopy(org.setup_sessions)
        records[setup["id"]]["link_expires_at"] = (utcnow() - timedelta(seconds=1)).isoformat()
        org.setup_sessions = records
    with pytest.raises(GluonsError):
        setup_sessions.redeem(owner, setup["id"], token)
    replacement = setup_sessions.issue_resume_token(owner, setup["id"], 2)
    assert setup_sessions.redeem(owner, setup["id"], replacement["resume_token"])["version"] == 4
    with tenant_tx(world.tenant_id) as session:
        session.get(Organization, world.tenant_id).deleted_at = utcnow()
    deletion.purge(world.tenant_id)
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Organization, world.tenant_id).setup_sessions == {}


def test_expired_setup_preserves_record_but_cannot_mint_authority(world, owner):
    setup = create(owner)
    with tenant_tx(world.tenant_id) as session:
        org = session.get(Organization, world.tenant_id)
        records = deepcopy(org.setup_sessions)
        records[setup["id"]]["expires_at"] = (utcnow() - timedelta(seconds=1)).isoformat()
        org.setup_sessions = records
    expired = setup_sessions.get(owner, setup["id"])
    assert expired["status"] == "expired" and expired["next_actions"][0]["code"] == "restart_setup"
    with pytest.raises(GluonsError):
        setup_sessions.issue_resume_token(owner, setup["id"], 1)
    replacement = create(owner, "new-setup-key-123")
    assert replacement["id"] != setup["id"]
    assert setup_sessions.remove_expired(owner, setup["id"], 1)["removed"] is True
    with pytest.raises(GluonsError):
        setup_sessions.get(owner, setup["id"])


def test_expired_setup_with_active_handoff_cannot_be_removed(world, owner):
    setup = create(owner)
    requested = setup_sessions.request_connection(owner, setup["id"], provider="gmail", capabilities=["read_messages"],
                                                   expected_version=1, idempotency_key="active-handoff-key")
    with tenant_tx(world.tenant_id) as session:
        org = session.get(Organization, world.tenant_id)
        records = deepcopy(org.setup_sessions)
        records[setup["id"]]["expires_at"] = (utcnow() - timedelta(seconds=1)).isoformat()
        org.setup_sessions = records
    with pytest.raises(GluonsError):
        setup_sessions.remove_expired(owner, setup["id"], requested["version"])


def test_guided_launch_plan_link_rejects_cancelled_and_reflects_live_pause_cancel(owner):
    setup = setup_sessions.start_guided(owner, "start_business", "guided-launch-state")
    answers = (
        ("business_idea", "Sell kitchen tools"),
        ("market", "IN"),
        ("offer_type", "physical_goods"),
        ("launch_experience", "some_decisions_made"),
        ("product_decision", "owner_decides"),
        ("supplier_decision", "owner_decides"),
        ("storefront_decision", "owner_decides"),
    )
    current = setup
    for question_id, answer in answers:
        current = setup_sessions.answer_guided(owner, setup["id"], question_id, answer, current["version"])
    assert current["guidance"]["status"] == "ready_to_draft"

    cancelled_plan = launch.create_plan(owner, goal="Cancelled plan", country="IN")
    launch.cancel(owner, cancelled_plan["id"], cancelled_plan["version"])
    with pytest.raises(GluonsError) as exc:
        setup_sessions.link_guided_draft(owner, setup["id"], cancelled_plan["id"], current["version"])
    assert exc.value.status == 409

    active_plan = launch.create_plan(owner, goal="Active plan", country="IN")
    linked = setup_sessions.link_guided_draft(owner, setup["id"], active_plan["id"], current["version"])
    assert linked["guidance"]["linked_state"] == {
        "kind": "launch_plan", "id": active_plan["id"], "stage": active_plan["stage"],
        "branch_status": active_plan["branch_status"], "version": active_plan["version"], "started": False,
    }
    paused_plan = launch.pause(owner, active_plan["id"], active_plan["version"])
    resumed_paused = setup_sessions.get_guided(owner, setup["id"])
    assert resumed_paused["guidance"]["linked_state"]["branch_status"] == "PAUSED"
    assert "resume_business_launch_plan" in resumed_paused["guidance"]["next_tools"]
    assert "start_business_launch_plan" not in resumed_paused["guidance"]["next_tools"]

    launch.cancel(owner, active_plan["id"], paused_plan["version"])
    resumed_cancelled = setup_sessions.get_guided(owner, setup["id"])
    assert resumed_cancelled["guidance"]["linked_state"]["branch_status"] == "CANCELLED"
    assert resumed_cancelled["guidance"]["blocker"] is not None
    assert resumed_cancelled["guidance"]["next_tools"] == ["get_business_launch_plan", "start_workflow_setup"]
