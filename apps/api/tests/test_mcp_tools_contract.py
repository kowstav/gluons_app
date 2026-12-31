"""New MCP tools, called by the official SDK client over a real socket, against real PostgreSQL.

These prove the tool contract and Gluons authorization. No Claude or ChatGPT host is involved,
so nothing here shows that a particular assistant product works.
"""
from __future__ import annotations

import json
import re
import socket
import threading
import time
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import anyio
import httpx
import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select

from gluons import approvals, data_export, events, identity, passport, vault
from gluons.api.app import create_app
from gluons.config import get_settings
from gluons.connections import erpnext, gmail_sync, google
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import (
    Automation,
    AutomationPolicy,
    Connection,
    ConnectionSession,
    Membership,
    Notification,
    Organization,
    PhoneRoute,
    ProviderEventSubscription,
    Run,
)
from gluons.db.session import tenant_tx
from gluons.mcp.server import create_mcp_app
from gluons.mcp.server import create_server as create_mcp_server
from gluons.net import GuardedClient
from gluons.oauth import service as oauth
from gluons.runtime import engine, lifecycle
from helpers import World, add_member, drain, make_user
from test_api_foundation import signed_in_org
from test_assistant_oauth import issue
from test_gmail_sync import GmailDouble, connect_gmail
from test_security_hardening import mail_for

ALL_SCOPES = "gluons.read gluons.plan gluons.tasks gluons.connections gluons.approvals"
REQUIRED_TOOLS = {
    # doc 02
    "discover_automations", "inspect_automation", "analyze_business", "create_plan", "estimate_cost", "start_trial",
    "activate_automation", "get_task_status", "list_running_tasks", "set_task_policy", "approve_action", "pause_task",
    "resume_task", "cancel_task", "get_trial_report", "get_spending", "list_connections", "connect_service", "get_alerts",
    # doc 13
    "connections_list", "connection_begin", "connection_status", "connection_disconnect", "phone_route_begin",
    "phone_route_status", "policy_preview", "policy_request_activation", "policy_status",
    # product additions
    "list_missing_connections", "set_budget", "deny_action", "acknowledge_alert",
    "start_workflow_setup", "list_workflow_setups", "get_workflow_setup", "answer_workflow_setup",
    "prepare_workflow_gmail", "link_workflow_draft", "submit_order_trial_case",
    "prepare_workflow_gmail_intake",
    "select_workflow_erpnext",
    "configure_inventory_reorder", "submit_inventory_trial_case", "submit_procurement_trial_case", "get_task_run", "configure_trial_handoff",
    "submit_service_dispatch_trial_case",
}


@pytest.fixture(scope="module")
def mcp_url(database):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_mcp_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


def payload(result):
    assert not result.is_error, result
    return result.structured_content or json.loads(result.content[0].text)


def error_code(result) -> str:
    assert result.is_error, result
    text = result.content[0].text
    return json.loads(text[text.index("{"):])["code"]


def session(url, world, *calls, scopes=ALL_SCOPES):
    """Runs (tool, arguments) pairs through one real client connection and returns raw results."""
    _, _, pair = issue(world, scopes=scopes)

    async def main():
        headers = {"Authorization": f"Bearer {pair['access_token']}"}
        async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                tools = await client.list_tools()
                results = [await client.call_tool(name, arguments) for name, arguments in calls]
                return tools, results

    return anyio.run(main)


def pending_approval(world, *, tier: str, automation_id: str | None = None, action: str = "erp.order.create"):
    with tenant_tx(world.tenant_id) as db:
        row = approvals.request_approval(db, tenant_id=world.tenant_id, action=action, risk_tier=tier, title=f"{tier} action",
                                         payload_hash=new_id("hash"), automation_id=automation_id, run_id=None)
        return row.id, row.version


def test_union_of_doc_02_and_doc_13_tools_is_served_and_none_accepts_a_tenant(mcp_url, world):
    tools, _ = session(mcp_url, world)
    names = {tool.name for tool in tools.tools}
    assert REQUIRED_TOOLS <= names, REQUIRED_TOOLS - names
    for tool in tools.tools:
        assert not {"tenant_id", "tenant", "organization_id"} & set(tool.input_schema.get("properties", {})), tool.name


def test_every_mcp_tool_declares_its_side_effect_label(database):
    for tool in anyio.run(create_mcp_server().list_tools):
        assert tool.annotations is not None and tool.annotations.read_only_hint is not None, tool.name


def test_independent_assistants_share_task_state_and_enforce_current_authority(mcp_url, world):
    draft = world.order_automation()
    user_id, email = make_user(name="Test Operator")
    operator = add_member(world.tenant_id, user_id, "operator")
    operator_world = replace(world, owner=operator, user_id=user_id, email=email)
    first_client, _, first_pair = issue(operator_world)
    second_client, _, second_pair = issue(operator_world)
    first_binding = oauth.resolve_access_token(first_pair["access_token"]).binding_id
    second_binding = oauth.resolve_access_token(second_pair["access_token"]).binding_id
    assert first_binding and second_binding and first_binding != second_binding
    assert first_client["client_id"] != second_client["client_id"]
    with tenant_tx(world.tenant_id, world.user_id) as db:
        member_id = db.execute(select(Membership.id).where(Membership.user_id == user_id)).scalar_one()

    task = {"task_id": draft["id"]}

    async def exercise_both_connections():
        first_headers = {"Authorization": f"Bearer {first_pair['access_token']}"}
        second_headers = {"Authorization": f"Bearer {second_pair['access_token']}"}
        async with (
            httpx2.AsyncClient(headers=first_headers, timeout=30) as first_http,
            httpx2.AsyncClient(headers=second_headers, timeout=30) as second_http,
            Client(streamable_http_client(mcp_url, http_client=first_http)) as first,
            Client(streamable_http_client(mcp_url, http_client=second_http)) as second,
        ):
            trial = payload(await first.call_tool("start_trial", {
                "automation_id": draft["id"], "expected_version": draft["version"], "idempotency_key": "shared-shadow-trial",
            }))
            observed = payload(await second.call_tool("get_task_status", task))
            assert observed["id"] == draft["id"] and observed["mode"] == "shadow"
            assert observed["version"] == trial["version"]
            paused = payload(await second.call_tool("pause_task", task | {
                "expected_version": observed["version"], "idempotency_key": "shared-task-pause",
            }))
            assert paused["status"] == "paused"
            paused_version = paused["version"]
            first_view = payload(await first.call_tool("get_task_status", task))
            assert first_view["status"] == "paused" and first_view["version"] == paused_version

            identity.change_member_role(world.owner, member_id, "viewer")
            for assistant, key in ((first, "first-cannot-resume"), (second, "second-cannot-resume")):
                denied = await assistant.call_tool("resume_task", task | {
                    "expected_version": paused_version, "idempotency_key": key,
                })
                assert error_code(denied) == "FORBIDDEN"

            oauth.revoke_binding(world.owner, first_binding)
            revoked = await first_http.post(
                mcp_url,
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "get_task_status", "arguments": task}},
            )
            assert revoked.status_code == 401
            assert payload(await second.call_tool("get_task_status", task)) == first_view

    anyio.run(exercise_both_connections)
    with pytest.raises(oauth.OAuthError) as revoked:
        oauth.refresh_tokens(client_id=first_client["client_id"], refresh_token=first_pair["refresh_token"],
                             resource_uri=oauth.resource())
    assert revoked.value.code == "invalid_grant"
    renewed = oauth.refresh_tokens(client_id=second_client["client_id"], refresh_token=second_pair["refresh_token"],
                                   resource_uri=oauth.resource())
    assert oauth.resolve_access_token(renewed["access_token"]).binding_id == second_binding


def test_tool_argument_cannot_change_the_tenant(mcp_url, world):
    other = World.create("Another Business")
    _, [created, listed] = session(mcp_url, world,
                                   ("create_automation", {"skill_id": "property_maintenance", "idempotency_key": "tenant-probe",
                                                          "tenant_id": other.tenant_id,
                                                          "config": {"tenant_id": other.tenant_id}}),
                                   ("list_running_tasks", {"tenant_id": other.tenant_id}))
    if not created.is_error:
        row = payload(created)
        assert row["tenant_id"] == world.tenant_id
    assert lifecycle.list_all(other.owner) == []
    assert all(row["tenant_id"] == world.tenant_id for row in payload(listed)["automations"])


def test_cross_tenant_ids_stay_invisible_to_new_tools(mcp_url, world):
    other = World.create("Another Business")
    foreign = other.order_automation()
    _, results = session(mcp_url, world,
                         ("policy_preview", {"automation_id": foreign["id"]}),
                         ("policy_status", {"automation_id": foreign["id"]}),
                         ("list_missing_connections", {"automation_id": foreign["id"]}),
                         ("set_budget", {"monthly_budget_usd": 1, "automation_id": foreign["id"], "idempotency_key": "foreign-budget"}))
    assert [error_code(r) for r in results] == ["NOT_FOUND"] * 4


def _start_workflow(mcp_url, world, intent):
    _, [result] = session(mcp_url, world, ("start_workflow_setup", {"intent": intent, "idempotency_key": f"setup-{intent}"}))
    return payload(result)


def _answers(setup, answers):
    return [("answer_workflow_setup", {"setup_id": setup["id"], "question_id": question, "answer": value,
                                        "expected_version": setup["version"] + position})
            for position, (question, value) in enumerate(answers)]


def test_launch_intake_reuses_confirmed_passport_and_links_draft_without_authority(mcp_url, world):
    owner = replace(world.owner, session_id="passport-owner")
    passport.update(owner, 1, {"selling_regions": ["IN"]})
    setup = _start_workflow(mcp_url, world, "start_business")
    assert setup["guidance"]["next_question"]["id"] == "business_idea"
    assert _start_workflow(mcp_url, world, "start_business")["id"] == setup["id"]
    answers = _answers(setup, (
        ("business_idea", "Sell office supplies to small businesses"),
        ("market", "IN"),
        ("offer_type", "physical_goods"),
        ("launch_experience", "some_decisions_made"),
        ("product_decision", "assistant_recommends"),
        ("supplier_decision", "already_chosen"),
        ("supplier_name", "Existing Supply Co"),
        ("storefront_decision", "assistant_decides_within_rules"),
        ("storefront_rules", "Consider only a storefront that supports inventory export."),
    ))
    _, results = session(mcp_url, world, *answers,
                         ("create_business_launch_plan", {"goal": "Sell office supplies", "country": "IN",
                                                           "idempotency_key": "office-launch-draft"}))
    states = [payload(result) for result in results]
    assert states[0]["guidance"]["next_question"]["suggested_answer"] == {"value": "IN", "source": "business_passport"}
    assert "market" not in states[0]["guidance"]["answers"]
    assert states[-3]["guidance"]["next_question"]["id"] == "storefront_rules"
    assert states[-2]["guidance"]["status"] == "ready_to_draft"
    draft = states[-1]
    _, [linked, listed] = session(mcp_url, world,
                                  ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": draft["id"],
                                                           "expected_version": states[-2]["version"]}),
                                  ("list_workflow_setups", {}))
    linked = payload(linked)
    assert linked["guidance"]["workflow_draft"] == {"kind": "launch_plan", "id": draft["id"]}
    assert linked["guidance"]["authorization"] == "none"
    assert linked["guidance"]["decision_plan"] == [
        {"decision": "product_decision", "label": "Choose the offer", "mode": "assistant_recommends"},
        {"decision": "supplier_decision", "label": "Choose a supplier", "mode": "already_chosen", "owner_choice": "Existing Supply Co"},
        {"decision": "storefront_decision", "label": "Choose the storefront approach", "mode": "assistant_decides_within_rules",
         "rules": "Consider only a storefront that supports inventory export."},
    ]
    assert {area["id"] for area in linked["guidance"]["setup_areas"]} == {
        "web_and_storefront", "receive_payments", "shipping_and_fulfillment", "send_payments",
    }
    assert "authorize_spending" in linked["guidance"]["owner_only"]
    assert payload(listed)["sessions"][0]["workflow_artifact"]["id"] == draft["id"]
    exported = data_export.export_page(owner, "setup_sessions")
    assert "assistant_recommends" in str(exported)
    assert "link_hash" not in str(exported) and "idempotency_hash" not in str(exported)


def test_digital_business_resumes_in_chat_and_does_not_link_physical_commerce(mcp_url, world):
    setup = _start_workflow(mcp_url, world, "start_business")
    _, results = session(mcp_url, world, *_answers(setup, (
        ("business_idea", "Sell online courses to hobbyists"),
        ("market", "IN"),
        ("offer_type", "digital_products"),
        ("launch_experience", "starting_from_scratch"),
        ("product_decision", "assistant_decides_within_rules"),
        ("product_rules", "Favor courses I can teach with my current equipment."),
        ("storefront_decision", "owner_decides"),
    )))
    completed = payload(results[-1])
    guidance = completed["guidance"]
    assert guidance["status"] == "planning_only" and guidance["next_question"] is None
    assert [area["id"] for area in guidance["setup_areas"]] == ["web_and_storefront", "receive_payments"]
    assert [row["decision"] for row in guidance["decision_plan"]] == ["product_decision", "storefront_decision"]
    assert "create_business_launch_plan" not in guidance["next_tools"]
    _, [resumed, rejected, corrected] = session(
        mcp_url, world,
        ("get_workflow_setup", {"setup_id": setup["id"]}),
        ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": "lnp_unused", "expected_version": completed["version"]}),
        *_answers(completed, (("offer_type", "physical_goods"),)),
    )
    assert payload(resumed) == completed
    assert error_code(rejected) == "CONFLICT"
    guidance = payload(corrected)["guidance"]
    assert guidance["next_question"]["id"] == "product_decision"
    assert guidance["decision_plan"] == [] and "product_rules" not in guidance["answers"]
    _, [chosen, confirmed] = session(mcp_url, world, *_answers(payload(corrected), (
        ("product_decision", "already_chosen"), ("chosen_offer", "Printed workshop guides"),
    )))
    assert payload(chosen)["guidance"]["next_question"]["id"] == "chosen_offer"
    assert payload(confirmed)["guidance"]["decision_plan"][0]["owner_choice"] == "Printed workshop guides"


def test_legacy_launch_setup_resumes_with_its_original_questions(mcp_url, world):
    setup = _start_workflow(mcp_url, world, "start_business")
    with tenant_tx(world.tenant_id) as db:
        org = db.get(Organization, world.tenant_id)
        records = dict(org.setup_sessions)
        legacy = dict(records[setup["id"]])
        legacy.pop("questionnaire_version")
        legacy.update(answers={"business_idea": "Sell office supplies", "market": "IN"}, version=3)
        org.setup_sessions = {**records, setup["id"]: legacy}
    resumed = _start_workflow(mcp_url, world, "start_business")
    assert resumed["id"] == setup["id"] and resumed["version"] == 3
    assert resumed["guidance"]["next_question"]["id"] == "product_decision"
    assert resumed["guidance"]["authorization"] == "none"


def test_workflow_answers_check_scope_version_tenant_and_relevant_questions(mcp_url, world):
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, [foreign] = session(mcp_url, World.create("Different business"),
                           ("get_workflow_setup", {"setup_id": setup["id"]}))
    assert error_code(foreign) == "NOT_FOUND"
    call = _answers(setup, (("process", "other"),))[0]
    _, [read_only] = session(mcp_url, world, call, scopes="gluons.read")
    assert error_code(read_only) == "FORBIDDEN"
    _, [invalid, saved, duplicate, stale] = session(
        mcp_url, world,
        _answers(setup, (("intake_channel", "gmail"),))[0], call, call,
        _answers(setup, (("process", "order_intake"),))[0],
    )
    assert payload(saved) == payload(duplicate)
    assert [error_code(r) for r in (invalid, stale)] == ["VALIDATION_FAILED", "CONFLICT_VERSION"]
    question = payload(saved)["guidance"]["next_question"]
    assert question["choice_labels"]["receive_payments"] == "Receive payments"
    assert question["choice_labels"]["send_payments"] == "Send payments"
    _, prelim = session(mcp_url, world, *_answers(payload(saved), (
        ("primary_setup_area", "alerts_and_escalations"), ("handoff_readiness", "have_examples"),
    )))
    following = payload(prelim[-1])
    _, [secret] = session(mcp_url, world, *_answers(following, (("process_example", "password: sample"),)))
    assert error_code(secret) == "VALIDATION_FAILED"
    _, results = session(mcp_url, world, *_answers(following, (
        ("process_example", "Stock falls below ten units"),
        ("system_of_record", "The warehouse"),
        ("routine_decision", "assistant_recommends"),
        ("exceptions", "Ask about price changes. Done when the supplier accepts."),
    )))
    guidance = payload(results[-1])["guidance"]
    assert guidance["status"] == "planning_only"
    assert [area["id"] for area in guidance["setup_areas"]] == ["alerts_and_escalations"]
    assert guidance["authorization"] == "none"


@pytest.mark.parametrize("prepare_in_browser", [False, True])
def test_chat_gmail_handoff_is_scoped_and_resumable_without_provider_access(mcp_url, world, monkeypatch, prepare_in_browser):
    monkeypatch.setattr(google, "configured", lambda: True)
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, results = session(mcp_url, world, *_answers(setup, (
        ("process", "order_intake"), ("intake_channel", "gmail"),
        ("handoff_readiness", "have_examples"),
        ("process_example", "A customer sends a purchase order."),
        ("system_of_record", "ERPNext"),
        ("routine_decision", "assistant_recommends"),
        ("exceptions", "Review unknown items. Done after order readback."),
    )))
    ready = payload(results[-1])
    assert ready["guidance"]["status"] == "needs_connection"
    read = ("get_workflow_setup", {"setup_id": setup["id"]})
    call = ("prepare_workflow_gmail", {"setup_id": setup["id"], "expected_version": ready["version"],
                                      "idempotency_key": "request-gmail-intake"})
    _, [fallback, no_scope] = session(mcp_url, world, read, call, scopes="gluons.read gluons.plan")
    assert error_code(no_scope) == "FORBIDDEN"
    fallback = payload(fallback)
    fallback_path = f"/connect/gmail/{setup['id']}"
    assert fallback["next_actions"][0]["owner_url"].endswith(fallback_path)
    assert "prepare_workflow_gmail" not in fallback["guidance"]["next_tools"]
    if prepare_in_browser:
        with TestClient(create_app()) as browser:
            headers = signed_in_org(browser, world) | {"Idempotency-Key": "browser-gmail-fallback"}
            path = f"/v1/setup-sessions/{setup['id']}"
            saved = browser.get(path, headers=headers).json()
            assert saved["next_actions"][0]["owner_url"] == fallback_path
            body = {"provider": "gmail", "capabilities": ["read_order_messages"], "expected_version": saved["version"]}
            opened = browser.post(f"{path}/connection/request", headers=headers, json=body)
            assert opened.status_code == 200
            assert browser.post(f"{path}/connection/request", headers=headers, json=body).json() == opened.json()
        _, [handoff] = session(mcp_url, world, read)
        handoff = payload(handoff)
    else:
        _, [handoff, replay] = session(mcp_url, world, call, call)
        handoff = payload(handoff)
        assert handoff == payload(replay)
    assert handoff["next_actions"][0]["owner_url"].startswith("http")
    assert handoff["next_actions"][0]["owner_url"].endswith(f"/setup/{handoff['connection']['id']}")
    assert not any(scope.endswith(".send") for scope in handoff["connection"]["requested_scopes"])
    _, [resumed] = session(mcp_url, world, read)
    assert payload(resumed) == handoff
    with tenant_tx(world.tenant_id) as db:
        saved = db.get(ConnectionSession, handoff["connection"]["id"])
        assert saved.connection_id is None and saved.state_hash is None


def test_chat_gmail_label_review_binds_exact_version_and_requires_browser_owner(mcp_url, world):
    mailbox_id = connect_gmail(world)
    with tenant_tx(world.tenant_id) as db:
        db.get(Connection, mailbox_id).last_checked_at = utcnow()
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, answers = session(mcp_url, world, *_answers(setup, (
        ("process", "order_intake"), ("intake_channel", "gmail"),
        ("handoff_readiness", "have_examples"), ("process_example", "Customers email purchase orders."),
        ("system_of_record", "ERPNext"), ("routine_decision", "owner_decides"),
        ("exceptions", "Ask the owner about unknown items."),
    )))
    keys = {"setup_id": setup["id"]}
    _, [reused, task] = session(
        mcp_url, world,
        ("prepare_workflow_gmail", keys | {"connection_id": mailbox_id, "idempotency_key": "test-label-reuse",
                                         "expected_version": payload(answers[-1])["version"]}),
        ("create_automation", {"skill_id": "multichannel_order_entry", "idempotency_key": "test-label-order",
                               "config": {"connections": {"email": mailbox_id}}}),
    )
    task = payload(task)
    _, [linked] = session(mcp_url, world, ("link_workflow_draft", keys | {
        "draft_id": task["id"], "expected_version": payload(reused)["version"],
    }))
    linked = payload(linked)
    name = "prepare_workflow_gmail_intake"
    assert name in linked["guidance"]["next_tools"]
    first_args = keys | {"labels": ["INBOX"], "expected_version": linked["version"]}
    _, [denied] = session(mcp_url, world, (name, first_args), scopes="gluons.read gluons.plan")
    assert error_code(denied) == "FORBIDDEN"
    _, [first, repeated] = session(mcp_url, world, (name, first_args), (name, first_args))
    first = payload(first)
    review = first["gmail_intake"]
    assert payload(repeated) == first
    assert review["status"] == "awaiting_owner" and review["labels"] == ["INBOX"]
    assert first["guidance"]["authorization"] == "none"
    assert review["owner_url"].endswith(f"/connect/gmail-intake/{setup['id']}")
    with tenant_tx(world.tenant_id) as db:
        assert "gmail_ingestion" not in db.get(Automation, task["id"]).config
        assert db.scalar(select(ProviderEventSubscription)) is None

    path = f"/v1/setup-sessions/{setup['id']}/gmail-intake"
    with TestClient(create_app()) as browser, TestClient(create_app()) as other_browser:
        headers = signed_in_org(browser, world)
        other = signed_in_org(other_browser, World.create("Other Fictional Business"))
        assert other_browser.get(path, headers=other).status_code == 404
        assert browser.get(path, headers=headers).json()["labels"] == ["INBOX"]
        _, [narrowed] = session(mcp_url, world, (name, keys | {
            "labels": ["Label_Orders"], "expected_version": first["version"],
        }))
        narrowed = payload(narrowed)
        assert browser.post(path, headers=headers, json={"expected_version": first["version"]}).status_code == 409
        approval = {"expected_version": narrowed["version"]}
        assert browser.post(path, headers=headers, json=approval | {"labels": ["INBOX"]}).status_code == 422
        granted = browser.post(path, headers=headers, json=approval)
        assert granted.status_code == 200, granted.text
        assert granted.json()["status"] == "approved"
        assert granted.json()["labels"] == ["Label_Orders"]
        assert browser.post(path, headers=headers, json=approval).json() == granted.json()

    with tenant_tx(world.tenant_id) as db:
        automation = db.get(Automation, task["id"])
        assert automation.current_policy_id is None
        assert automation.status == "ready"
        grant = automation.config["gmail_ingestion"]["grant"]
        assert grant["connection_id"] == mailbox_id and grant["labels"] == ["Label_Orders"] and grant["watch"] is False
        assert db.scalars(select(ProviderEventSubscription)).one().topic == "gmail.poll"
        current_version = automation.version
    lifecycle.start_trial(world.owner, task["id"], "shadow", current_version)
    provider = GmailDouble()
    with httpx.MockTransport(provider) as transport:
        args = (world.tenant_id, mailbox_id, "message-1")
        assert gmail_sync.ingest_message(*args, transport=transport)["status"] == "outside_owner_label_scope"
        provider.document["labelIds"].append("Label_Orders")
        assert gmail_sync.ingest_message(*args, transport=transport)["status"] == "ingested"
    _, [resumed] = session(mcp_url, world, ("get_workflow_setup", keys))
    assert payload(resumed)["gmail_intake"]["status"] == "approved"


def test_list_workflow_setups_returns_resumption_context_across_setups(mcp_url, world):
    launch_setup = _start_workflow(mcp_url, world, "start_business")
    _, launch_steps = session(mcp_url, world, *_answers(launch_setup, (
        ("business_idea", "Sell workshop kits"),
        ("market", "IN"),
    )))
    assert payload(launch_steps[-1])["guidance"]["next_question"]["id"] == "offer_type"

    reorder_setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, reorder_steps = session(
        mcp_url, world,
        *_answers(reorder_setup, (
            ("process", "inventory_reorder"),
            ("handoff_readiness", "have_written_rules"),
            ("process_example", "Count stock each morning"),
            ("system_of_record", "Main warehouse sheet"),
            ("routine_decision", "assistant_recommends"),
            ("exceptions", "Flag missing prices. Done when reviewed."),
        )),
        ("create_automation", {"skill_id": "inventory_reorder", "idempotency_key": "resume-list-reorder"}),
    )
    ready = payload(reorder_steps[-2])
    draft = payload(reorder_steps[-1])
    _, [linked, listed] = session(
        mcp_url, world,
        ("link_workflow_draft", {"setup_id": reorder_setup["id"], "draft_id": draft["id"], "expected_version": ready["version"]}),
        ("list_workflow_setups", {}),
    )
    assert payload(linked)["guidance"]["linked_state"]["status"] == "ready"
    by_id = {row["id"]: row for row in payload(listed)["sessions"]}
    assert by_id[launch_setup["id"]]["status"] == "needs_answer"
    assert by_id[launch_setup["id"]]["next_question_id"] == "offer_type"
    assert by_id[launch_setup["id"]]["answered_count"] == 2
    assert by_id[launch_setup["id"]]["workflow_type"] is None
    assert by_id[launch_setup["id"]]["linked_state"] is None
    assert by_id[reorder_setup["id"]]["status"] == "workflow_linked"
    assert by_id[reorder_setup["id"]]["next_question_id"] is None
    assert by_id[reorder_setup["id"]]["workflow_type"] == "inventory_reorder"
    assert by_id[reorder_setup["id"]]["automation_skill_id"] == "inventory_reorder"
    assert by_id[reorder_setup["id"]]["linked_state"]["id"] == draft["id"]
    assert by_id[reorder_setup["id"]]["linked_state"]["status"] == "ready"

    _, [other_list] = session(mcp_url, World.create("Unrelated Business"), ("list_workflow_setups", {}))
    assert payload(other_list)["sessions"] == []


def test_setup_areas_surface_only_confirmed_healthy_accounts_and_fresh_passport_country(mcp_url, world):
    owner = replace(world.owner, session_id="passport-country-owner")
    org_view = passport.update_organization_fields(owner, 1, {"country": "GB"})
    passport.confirm_organization_fields(owner, ["country"], org_view["version"], org_view["organization"]["version"])
    launch_setup = _start_workflow(mcp_url, world, "start_business")
    _, [after_idea] = session(mcp_url, world, *_answers(launch_setup, (("business_idea", "Sell handmade ceramics"),)))
    assert payload(after_idea)["guidance"]["next_question"]["suggested_answer"] == {"value": "GB", "source": "business_passport"}
    assert "market" not in payload(after_idea)["guidance"]["answers"]
    passport.update_organization_fields(owner, org_view["organization"]["version"], {"country": "US"})
    _, [stale_check] = session(mcp_url, world, ("get_workflow_setup", {"setup_id": launch_setup["id"]}))
    assert "suggested_answer" not in payload(stale_check)["guidance"]["next_question"]

    with tenant_tx(world.tenant_id, world.user_id) as db:
        confirmed_ref = vault.store(db, world.tenant_id, "erpnext", {"api_key": "secret-key-1", "api_secret": "secret-val-1"})
        confirmed_erp = Connection(
            id=new_id("con"), tenant_id=world.tenant_id, provider="erpnext", environment="sandbox",
            external_account_id="erp-confirmed", account_display="pilot@erp.example", created_by=world.user_id,
            credential_ref=confirmed_ref, status="connected", account_confirmed_at=utcnow(), last_checked_at=utcnow(),
            metadata_json={"base_url": "https://erp.example.com"},
        )
        unconfirmed_ref = vault.store(db, world.tenant_id, "erpnext", {"api_key": "secret-key-2", "api_secret": "secret-val-2"})
        unconfirmed_erp = Connection(
            id=new_id("con"), tenant_id=world.tenant_id, provider="erpnext", environment="sandbox",
            external_account_id="erp-unconfirmed", account_display="unconfirmed@erp.example", created_by=world.user_id,
            credential_ref=unconfirmed_ref, status="connected", account_confirmed_at=None, last_checked_at=utcnow(),
            metadata_json={"base_url": "https://erp.example.com"},
        )
        disconnected_erp = Connection(
            id=new_id("con"), tenant_id=world.tenant_id, provider="erpnext", environment="sandbox",
            external_account_id="erp-disconnected", account_display="gone@erp.example", created_by=world.user_id,
            credential_ref=None, status="disconnected", account_confirmed_at=utcnow(), disconnected_at=utcnow(),
            metadata_json={"base_url": "https://erp.example.com"},
        )
        db.add_all([confirmed_erp, unconfirmed_erp, disconnected_erp])
        confirmed_id = confirmed_erp.id

    other = World.create("Other Tenant")
    with tenant_tx(other.tenant_id, other.user_id) as db:
        other_ref = vault.store(db, other.tenant_id, "erpnext", {"api_key": "other-key", "api_secret": "other-val"})
        db.add(Connection(
            id=new_id("con"), tenant_id=other.tenant_id, provider="erpnext", environment="sandbox",
            external_account_id="other-erp", account_display="foreign@erp.example", created_by=other.user_id,
            credential_ref=other_ref, status="connected", account_confirmed_at=utcnow(), last_checked_at=utcnow(),
            metadata_json={"base_url": "https://other.example.com"},
        ))

    order_setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, steps = session(mcp_url, world, *_answers(order_setup, (
        ("process", "order_intake"), ("intake_channel", "manual"),
        ("handoff_readiness", "have_examples"),
        ("process_example", "A buyer uploads a purchase order."),
        ("system_of_record", "ERPNext"),
        ("routine_decision", "owner_decides"),
        ("exceptions", "Ask on price differences. Done on readback."),
    )))
    completed = payload(steps[-1])
    areas = {area["id"]: area for area in completed["guidance"]["setup_areas"]}
    assert areas["business_records"]["confirmed_accounts"] == [{
        "connection_id": confirmed_id, "provider": "erpnext", "account_display": "pilot@erp.example",
        "environment": "sandbox", "grants_authority": False,
    }]
    assert "secret-key-1" not in json.dumps(completed)
    assert "foreign@erp.example" not in json.dumps(completed)
    assert completed["guidance"]["authorization"] == "none"


def test_resuming_linked_workflow_tracks_pause_cancel_and_gmail_revocation(mcp_url, world):
    with tenant_tx(world.tenant_id, world.user_id) as db:
        ref = vault.store(db, world.tenant_id, "gmail", {"access_token": "synthetic-gmail-token"})
        gmail_conn = Connection(
            id=new_id("con"), tenant_id=world.tenant_id, provider="gmail", environment="production",
            external_account_id="gmail-sub-1", account_display="orders@example.com", created_by=world.user_id,
            credential_ref=ref, status="connected", granted_scopes=[google.READ_SCOPE],
            account_confirmed_at=utcnow(), last_checked_at=utcnow(),
            metadata_json={"account_email": "orders@example.com"},
        )
        db.add(gmail_conn)
        gmail_id = gmail_conn.id

    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, steps = session(mcp_url, world, *_answers(setup, (
        ("process", "order_intake"), ("intake_channel", "gmail"),
        ("handoff_readiness", "have_examples"),
        ("process_example", "Orders arrive by email."),
        ("system_of_record", "ERPNext"),
        ("routine_decision", "owner_decides"),
        ("exceptions", "Escalate unknown items. Done after draft readback."),
    )))
    needs_conn = payload(steps[-1])
    assert needs_conn["guidance"]["status"] == "needs_connection"
    _, [reused, draft_res] = session(
        mcp_url, world,
        ("prepare_workflow_gmail", {"setup_id": setup["id"], "expected_version": needs_conn["version"],
                                    "idempotency_key": "reuse-confirmed-gmail", "connection_id": gmail_id}),
        ("create_automation", {"skill_id": "multichannel_order_entry", "idempotency_key": "order-draft-resume"}),
    )
    reused_body = payload(reused)
    draft = payload(draft_res)
    assert reused_body["guidance"]["status"] == "ready_to_draft"
    assert reused_body["connection"]["kind"] == "existing_connection"
    with tenant_tx(world.tenant_id) as db:
        assert db.scalars(select(ConnectionSession)).all() == []

    _, [linked] = session(mcp_url, world, ("link_workflow_draft", {
        "setup_id": setup["id"], "draft_id": draft["id"], "expected_version": reused_body["version"],
    }))
    linked_body = payload(linked)
    assert linked_body["guidance"]["status"] == "workflow_linked"
    assert linked_body["guidance"]["linked_state"] == {
        "kind": "automation", "id": draft["id"], "skill_id": "multichannel_order_entry",
        "status": "ready", "mode": "shadow", "version": draft["version"], "has_signed_policy": False,
    }

    _, [trial_res] = session(
        mcp_url, world,
        ("start_trial", {"automation_id": draft["id"], "expected_version": draft["version"],
                         "idempotency_key": "start-linked-shadow", "mode": "shadow"}),
    )
    trial_body = payload(trial_res)
    _, [paused, resumed_paused] = session(
        mcp_url, world,
        ("pause_task", {"task_id": draft["id"], "expected_version": trial_body["version"],
                        "idempotency_key": "pause-linked"}),
        ("get_workflow_setup", {"setup_id": setup["id"]}),
    )
    paused_body = payload(paused)
    paused_setup = payload(resumed_paused)["guidance"]
    assert paused_setup["status"] == "workflow_linked"
    assert paused_setup["linked_state"]["status"] == "paused"
    assert "resume_task" in paused_setup["next_tools"]
    assert "pause_task" not in paused_setup["next_tools"]
    assert "start_trial" not in paused_setup["next_tools"]

    with tenant_tx(world.tenant_id) as db:
        conn = db.get(Connection, gmail_id)
        conn.status = "disconnected"
        conn.disconnected_at = utcnow()
    _, [after_revoke] = session(mcp_url, world, ("get_workflow_setup", {"setup_id": setup["id"]}))
    revoked_setup = payload(after_revoke)
    assert revoked_setup["guidance"]["status"] == "needs_connection"
    assert revoked_setup["next_actions"][0]["code"] == "reconnect_account"
    assert revoked_setup["guidance"]["workflow_draft"] == {"kind": "automation", "id": draft["id"]}

    with tenant_tx(world.tenant_id) as db:
        conn = db.get(Connection, gmail_id)
        conn.status = "connected"
        conn.disconnected_at = None
        conn.last_checked_at = utcnow()
    _, [_, after_cancel] = session(
        mcp_url, world,
        ("cancel_task", {"task_id": draft["id"], "expected_version": paused_body["version"], "idempotency_key": "cancel-linked"}),
        ("get_workflow_setup", {"setup_id": setup["id"]}),
    )
    cancelled_guidance = payload(after_cancel)["guidance"]
    assert cancelled_guidance["linked_state"]["status"] in {"cancel_requested", "cancelled"}
    assert cancelled_guidance["blocker"] is not None
    assert cancelled_guidance["next_tools"] == ["get_task_status", "get_task_evidence", "start_workflow_setup"]


def test_answer_correction_clears_stale_decision_rules_and_gates_channel_change(mcp_url, world):
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, steps = session(mcp_url, world, *_answers(setup, (
        ("process", "order_intake"), ("intake_channel", "manual"),
        ("handoff_readiness", "have_written_rules"),
        ("process_example", "A regular buyer uploads a CSV."),
        ("system_of_record", "ERPNext"),
        ("routine_decision", "assistant_decides_within_rules"),
        ("routine_rules", "Draft only orders with known SKUs under 500 USD."),
        ("exceptions", "Ask on unknown SKUs. Done when read back."),
    )))
    ready = payload(steps[-1])
    assert ready["guidance"]["status"] == "ready_to_draft"
    assert ready["guidance"]["decision_plan"] == [{
        "decision": "routine_decision", "label": "Handle routine cases",
        "mode": "assistant_decides_within_rules",
        "rules": "Draft only orders with known SKUs under 500 USD.",
    }]
    _, [owner_owned] = session(mcp_url, world, *_answers(ready, (("routine_decision", "owner_decides"),)))
    owner_body = payload(owner_owned)
    assert "routine_rules" not in owner_body["guidance"]["answers"]
    assert owner_body["guidance"]["decision_plan"] == [{
        "decision": "routine_decision", "label": "Handle routine cases", "mode": "owner_decides",
    }]
    assert owner_body["guidance"]["authorization"] == "none"

    _, [switched, blocked_link] = session(
        mcp_url, world,
        *_answers(owner_body, (("intake_channel", "gmail"),)),
        ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": "aut_unused", "expected_version": owner_body["version"] + 1}),
    )
    assert payload(switched)["guidance"]["status"] == "needs_connection"
    assert error_code(blocked_link) == "CONFLICT"

    with tenant_tx(world.tenant_id) as db:
        org = db.get(Organization, world.tenant_id)
        records = dict(org.setup_sessions)
        stale_session = dict(records[setup["id"]])
        stale_session["expires_at"] = (utcnow() - timedelta(seconds=1)).isoformat()
        org.setup_sessions = {**records, setup["id"]: stale_session}
    _, [expired_list] = session(mcp_url, world, ("list_workflow_setups", {}))
    item = next(row for row in payload(expired_list)["sessions"] if row["id"] == setup["id"])
    assert item["expired"] is True and item["status"] == "expired"


def test_chat_erpnext_handoff_checks_owner_and_vaults_only_verified_account(mcp_url, world, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "erpnext_base_url", "https://erp.example.com")
    monkeypatch.setattr(settings, "erpnext_environment", "sandbox")
    credentials = {"api_key": "synthetic-key", "api_secret": "synthetic-secret"}
    requests = []
    remote_account = "Administrator"

    def provider(request):
        requests.append((request.method, request.url.path))
        assert request.url.host == "erp.example.com"
        assert request.headers["Authorization"] == "token synthetic-key:synthetic-secret"
        if request.url.path == "/api/method/frappe.auth.get_logged_user":
            return httpx.Response(200, json={"message": remote_account})
        assert request.url.path == "/api/resource/Sales Order"
        return httpx.Response(200, json={"data": []})

    def provider_client(*args, **kwargs):
        return GuardedClient(*args, transport=httpx.MockTransport(provider), **kwargs)

    monkeypatch.setattr(erpnext, "GuardedClient", provider_client)
    _, [opened] = session(mcp_url, world, ("connect_service", {
        "provider": "erpnext", "capabilities": ["read_sales_orders"], "idempotency_key": "erp-handoff-test",
    }))
    setup = payload(opened)
    assert setup["setup_url"].endswith(f"/connect/erpnext/{setup['session_id']}")
    assert requests == [] and setup["connection_id"] is None

    path = f"/v1/connections/sessions/{setup['session_id']}"
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    assert client.post(path + "/erpnext", json=credentials).status_code == 403
    assert client.post(path + "/erpnext", headers=headers, json=credentials | {"url": "https://other.example.com"}).status_code == 422
    with TestClient(create_app()) as other_client:
        other_headers = signed_in_org(other_client, World.create("Different owner"))
        assert other_client.post(path + "/erpnext", headers=other_headers, json=credentials).status_code == 404
    with monkeypatch.context() as changed_site:
        changed_site.setattr(settings, "erpnext_base_url", "https://changed-erp.example.com")
        assert client.post(path + "/erpnext", headers=headers, json=credentials).status_code == 409
    assert requests == []

    refused = client.post(path + "/erpnext", headers=headers, json=credentials)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "PROVIDER_IDENTITY_UNVERIFIED"
    assert client.get(path).json()["connection_id"] is None
    remote_account = "orders-agent@example.com"
    accepted = client.post(path + "/erpnext", headers=headers, json=credentials)
    assert accepted.status_code == 200, accepted.text
    connection_id = accepted.json()["connection_id"]
    assert accepted.json()["account"] == {"display": remote_account, "confirmed": False, "status": "connected"}
    assert set(requests) == {("GET", "/api/method/frappe.auth.get_logged_user"), ("GET", "/api/resource/Sales Order")}
    assert not any(value in accepted.text for value in credentials.values())
    assert client.post(path + "/erpnext", headers=headers, json=credentials).status_code == 409
    with tenant_tx(world.tenant_id, world.user_id) as db:
        row = db.get(Connection, connection_id)
        assert row.environment == "sandbox" and row.account_confirmed_at is None
        assert vault.read(db, world.tenant_id, row.credential_ref) == credentials
    assert client.post(f"/v1/connections/{connection_id}/confirm", headers=headers).status_code == 200
    _, [listed] = session(mcp_url, world, ("get_connection_readiness", {"connection_id": connection_id}))
    assert payload(listed)["account_confirmed"]
    assert not any(value in str(payload(listed)) for value in credentials.values())


def test_chat_order_draft_runs_only_a_shadow_case_and_can_be_monitored_and_paused(mcp_url, world, erp, sandbox_erp):
    erp_id = world.connect_erp(sandbox_erp)
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, results = session(mcp_url, world, *_answers(setup, (
        ("process", "order_intake"), ("intake_channel", "manual"),
        ("handoff_readiness", "have_written_rules"),
        ("process_example", "Enter routine synthetic orders."),
        ("system_of_record", "ERPNext simulator"),
        ("routine_decision", "assistant_decides_within_rules"),
        ("routine_rules", "Use the stated unit quantities and report unknown items for review."),
        ("exceptions", "Review unknown items and report the simulated outcome."),
    )), ("create_automation", {"skill_id": "multichannel_order_entry", "idempotency_key": "create-order-draft",
                               "config": {"currency": "USD"}}))
    setup, draft = map(payload, results[-2:])
    sample = ("submit_order_trial_case", {"automation_id": draft["id"], "text": "2 cases FISH-1",
                                         "sample_sender": "orders@harbor-bistro.com", "idempotency_key": "sample-fish-order"})
    _, [linked, rejected] = session(
        mcp_url, world,
        ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": draft["id"], "expected_version": setup["version"]}),
        ("submit_order_trial_case", sample[1] | {"idempotency_key": "before-trial"}),
    )
    linked = payload(linked)
    assert linked["guidance"]["status"] == "workflow_linked"
    assert "select_workflow_erpnext" in linked["guidance"]["next_tools"]
    assert error_code(rejected) == "CONFLICT"
    choose = {"setup_id": setup["id"], "connection_id": erp_id, "expected_version": linked["version"],
              "expected_task_version": draft["version"]}
    other_account = World.create("Unrelated ERP business").connect_erp(sandbox_erp)
    _, [missing_scope] = session(mcp_url, world, ("select_workflow_erpnext", choose), scopes="gluons.read gluons.plan")
    assert error_code(missing_scope) == "FORBIDDEN"
    _, [cross_tenant, stale, selected, replay] = session(
        mcp_url, world,
        ("select_workflow_erpnext", choose | {"connection_id": other_account}),
        ("select_workflow_erpnext", choose | {"expected_task_version": draft["version"] + 1}),
        ("select_workflow_erpnext", choose), ("select_workflow_erpnext", choose),
    )
    assert error_code(cross_tenant) == "NOT_FOUND"
    assert error_code(stale) == "CONFLICT_VERSION"
    assert payload(selected) == payload(replay)
    task = payload(selected)["guidance"]["linked_state"]
    assert task["erpnext_account"] == {"id": erp_id, "status": "ready", "grants_authority": False,
                                      "account_display": "Sandbox ERP (simulator)", "environment": "simulator"}
    assert not task["has_signed_policy"]
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Automation, draft["id"]).config == {"currency": "USD", "connections": {"erp": erp_id}}
    _, [trial, run, duplicate, changed] = session(
        mcp_url, world,
        ("start_trial", {"automation_id": draft["id"], "expected_version": task["version"], "idempotency_key": "start-order-shadow"}),
        sample, sample, ("submit_order_trial_case", sample[1] | {"text": "3 cases FISH-1"}),
    )
    assert payload(duplicate) == {"run_id": payload(run)["run_id"], "duplicate": True}
    assert error_code(changed) == "CONFLICT"
    assert drain() > 0
    with tenant_tx(world.tenant_id) as db:
        completed = db.get(Run, payload(run)["run_id"])
        assert completed.outcome["simulated"] and completed.outcome["outcome"] == "shadow_would_create_order"
    _, [status, evidence, paused] = session(
        mcp_url, world,
        ("get_task_status", {"task_id": draft["id"]}),
        ("get_task_evidence", {"task_id": draft["id"]}),
        ("pause_task", {"task_id": draft["id"], "expected_version": payload(trial)["version"], "idempotency_key": "pause-order-shadow"}),
    )
    assert payload(status)["mode"] == "shadow"
    assert all(not receipt["verified"] for receipt in payload(evidence)["receipts"])
    assert payload(paused)["status"] == "paused" and erp.orders() == []
    with tenant_tx(world.tenant_id) as db:
        db.get(Connection, erp_id).status = "needs_reauth"
    _, [resumed, refused] = session(mcp_url, world, ("get_workflow_setup", {"setup_id": setup["id"]}),
                                    ("select_workflow_erpnext", choose))
    assert payload(resumed)["guidance"]["linked_state"]["erpnext_account"]["status"] == "action_required"
    assert error_code(refused) == "CONFLICT"


def test_chat_reorder_uses_saved_rules_and_groups_only_reviewable_lines(mcp_url):
    world = World.create("Demo Workshop Supply")
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, results = session(mcp_url, world, *_answers(setup, (
        ("process", "inventory_reorder"),
        ("handoff_readiness", "have_examples"),
        ("process_example", "Review low stock each morning."),
        ("system_of_record", "Warehouse counts"),
        ("routine_decision", "assistant_recommends"),
        ("exceptions", "Ask about missing costs and excessive quantities."),
    )), ("create_automation", {"skill_id": "inventory_reorder", "idempotency_key": "reorder-automation"}))
    setup, draft = map(payload, results[-2:])
    assert setup["guidance"]["automation_skill_id"] == "inventory_reorder"
    _, [linked, configured] = session(
        mcp_url, world,
        ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": draft["id"], "expected_version": setup["version"]}),
        ("configure_inventory_reorder", {"automation_id": draft["id"], "expected_version": draft["version"],
                                         "idempotency_key": "reorder-rules",
                                         "rules": {"stock_location": "Main warehouse", "currency": "INR", "items": [
                                             {"sku": "BEANS", "supplier": "Supply Co", "reorder_below": 10, "target": 22,
                                              "max_order": 25, "pack_size": 6, "unit_cost_minor": 450},
                                             {"sku": "CUPS", "supplier": "Supply Co", "reorder_below": 5, "target": 10,
                                              "max_order": 10, "unit_cost_minor": 5},
                                             {"sku": "LIDS", "supplier": "Supply Co", "reorder_below": 5, "target": 10,
                                              "max_order": 5, "unit_cost_minor": 10},
                                             {"sku": "BAGS", "supplier": "Other Co", "reorder_below": 5, "target": 8,
                                              "max_order": 8},
                                         ]}}),
    )
    assert payload(linked)["guidance"]["status"] == "workflow_linked"
    assert "configure_inventory_reorder" in payload(linked)["guidance"]["next_tools"]
    case = ("submit_inventory_trial_case", {"automation_id": draft["id"], "idempotency_key": "warehouse-count",
                                            "snapshot": {"stock_location": "Main warehouse",
                                                         "observed_at": "2026-11-10T08:00:00Z", "basis": "owner_supplied",
                                                         "counts": [{"sku": "BEANS", "available": 3, "on_order": 2},
                                                                    {"sku": "CUPS", "available": 4, "on_order": 0},
                                                                    {"sku": "LIDS", "available": 0, "on_order": 0},
                                                                    {"sku": "BAGS", "available": 0, "on_order": 0}]}})
    _, [before_trial, trial, started, retry] = session(
        mcp_url, world, case,
        ("start_trial", {"automation_id": draft["id"], "expected_version": payload(configured)["version"],
                         "idempotency_key": "reorder-shadow"}), case, case,
    )
    assert error_code(before_trial) == "CONFLICT"
    run_id = payload(started)["run_id"]
    assert payload(retry) == {"run_id": run_id, "duplicate": True}
    assert drain() > 0
    _, [report, evidence, paused] = session(
        mcp_url, world,
        ("get_task_run", {"run_id": run_id}),
        ("get_task_evidence", {"task_id": draft["id"]}),
        ("pause_task", {"task_id": draft["id"], "expected_version": payload(trial)["version"],
                        "idempotency_key": "pause-inventory-trial"}),
    )
    outcome = payload(report)["outcome"]
    assert outcome["simulated"] and outcome["outcome"] == "reorder_review_prepared"
    review = outcome["reorder_review"]
    assert review["external_actions_performed"] == 0 and review["basis"] == "owner_supplied" and review["currency"] == "INR"
    assert len(review["drafts"]) == 1
    grouped = review["drafts"][0]
    assert grouped["supplier"] == "Supply Co" and grouped["estimated_total_minor"] == 8130
    assert [(row["sku"], row["quantity"]) for row in grouped["lines"]] == [("BEANS", 18), ("CUPS", 6)]
    assert [(row["sku"], row["reason"]) for row in review["rows"] if row["status"] == "needs_review"] == [
        ("LIDS", "quantity_limit_exceeded"), ("BAGS", "missing_price"),
    ]
    assert payload(evidence)["receipts"] == [] and payload(paused)["status"] == "paused"
    _, [foreign] = session(mcp_url, World.create("Another warehouse"), ("get_task_run", {"run_id": run_id}))
    assert error_code(foreign) == "NOT_FOUND"


def test_chat_service_dispatch_rehearses_a_schedule_and_escalates_an_emergency(mcp_url, monkeypatch):
    world = World.create("Fieldstone Service Trial")
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", world.email)
    setup = _start_workflow(mcp_url, world, "delegate_workflow")
    _, results = session(mcp_url, world, *_answers(setup, (
        ("process", "service_dispatch"),
        ("handoff_readiness", "have_written_rules"),
        ("process_example", "Review the next day's jobs at the end of the shift."),
        ("system_of_record", "Fieldstone service calendar"),
        ("routine_decision", "assistant_recommends"),
        ("exceptions", "Escalate emergencies and leave unstaffed work for review."),
    )), ("create_automation", {"skill_id": "home_service_dispatch", "idempotency_key": "fieldstone-draft"}))
    setup, draft = map(payload, results[-2:])
    assert setup["guidance"]["status"] == "ready_to_draft"
    assert setup["guidance"]["automation_skill_id"] == "home_service_dispatch"

    job = {"id": "case-14", "location": 1, "duration_minutes": 45, "window_start": 600, "window_end": 700,
           "required_skills": ["ventilation", "maintenance"], "service_area": "north"}
    technician = {"id": "tech-a", "skills": ["ventilation", "maintenance"], "service_areas": ["north"],
                  "shift_start": 540, "shift_end": 1020, "start_location": 0, "end_location": 0}
    problem = {"service_date": "2026-12-07", "travel_minutes": [[0, 20], [25, 0]], "jobs": [job],
               "technicians": [technician]}
    tool = "submit_service_dispatch_trial_case"
    case = {"automation_id": draft["id"], "problem": problem, "sample_reference": "fixture:fieldstone-day",
            "idempotency_key": "fieldstone-sample"}
    reordered = problem | {"technicians": [technician | {"skills": ["maintenance", "ventilation"]}]}
    emergency = problem | {"jobs": [job | {"emergency": True}]}
    _, [linked, before, trial, queued, repeated, changed, urgent] = session(
        mcp_url, world,
        ("link_workflow_draft", {"setup_id": setup["id"], "draft_id": draft["id"], "expected_version": setup["version"]}),
        (tool, case),
        ("start_trial", {"automation_id": draft["id"], "expected_version": draft["version"],
                         "idempotency_key": "fieldstone-shadow"}),
        (tool, case),
        (tool, case | {"problem": reordered}),
        (tool, case | {"problem": emergency}),
        (tool, case | {"problem": emergency, "idempotency_key": "fieldstone-urgent"}),
    )
    guidance = payload(linked)["guidance"]
    assert tool in guidance["next_tools"] and guidance["authorization"] == "none"
    assert "policy_request_activation" not in guidance["next_tools"]
    assert error_code(before) == error_code(changed) == "CONFLICT"
    assert payload(trial)["status"] == "trial_shadow"
    run_id, urgent_id = payload(queued)["run_id"], payload(urgent)["run_id"]
    assert payload(repeated) == {"run_id": run_id, "duplicate": True}
    assert drain() > 0

    _, [planned, stopped, evidence, paused, after_pause] = session(
        mcp_url, world,
        ("get_task_run", {"run_id": run_id}),
        ("get_task_run", {"run_id": urgent_id}),
        ("get_task_evidence", {"task_id": draft["id"]}),
        ("pause_task", {"task_id": draft["id"], "expected_version": payload(trial)["version"],
                        "idempotency_key": "pause-fieldstone-shadow"}),
        (tool, case | {"idempotency_key": "after-fieldstone-pause"}),
    )
    planned, stopped = map(payload, (planned, stopped))
    assert payload(evidence)["receipts"] == []
    schedule = planned["outcome"]["draft"]
    assert schedule["source_evidence"] == ["fixture:fieldstone-day"]
    assert schedule["external_actions_performed"] == 0
    assert schedule["calculations"]["constraint_verified"] and not schedule["calculations"]["provider_verified"]
    assert [(row["job_id"], row["technician_id"]) for row in schedule["calculations"]["assignments"]] == [("case-14", "tech-a")]
    urgent_draft = stopped["outcome"]["draft"]
    assert urgent_draft["calculations"]["assignments"] == [] and urgent_draft["escalation"]["routine_work_blocked"]
    assert events.deliver_urgent() == 0
    with tenant_tx(world.tenant_id) as db:
        alert = db.scalar(select(Notification).where(Notification.kind == events.TRIAL_SAFETY_ALERT, Notification.resource_id == urgent_id))
        assert alert is not None and alert.delivered_at is None
    assert not any("Urgent review in a draft trial" in message["subject"] for message in mail_for(world.email))
    assert payload(paused)["status"] == "paused"
    assert error_code(after_pause) == "CONFLICT"


def _make_handoff_trials(world):
    source = lifecycle.create(world.owner, skill_id="inventory_reorder", config={"inventory_rules": {
        "stock_location": "Parts Room", "currency": "INR", "items": [{
            "sku": "RELAY-12V", "supplier": "Parts Co", "reorder_below": 5, "target": 10,
            "max_order": 10, "unit_cost_minor": 2500,
        }],
    }})
    target = lifecycle.create(world.owner, skill_id="hardware_procurement")
    return (lifecycle.start_trial(world.owner, draft["id"], "shadow", draft["version"])
            for draft in (source, target))


def _handoff_link(source, target_id):
    return ("configure_trial_handoff", {"automation_id": source["id"], "target_automation_id": target_id,
                                        "expected_version": source["version"]})


def _handoff_case(source, key, *, count=2):
    return ("submit_inventory_trial_case", {"automation_id": source["id"], "idempotency_key": key, "snapshot": {
        "stock_location": "Parts Room", "observed_at": "2026-11-25T08:00:00Z", "basis": "synthetic",
        "counts": [{"sku": "RELAY-12V", "available": count, "on_order": 0}],
    }})


def test_inventory_handoff_queues_one_linked_procurement_draft_and_exports_provenance(mcp_url, world):
    source, target = _make_handoff_trials(world)
    case = _handoff_case(source, "relay-sample")
    _, [link, submitted, repeated] = session(mcp_url, world, _handoff_link(source, target["id"]), case, case)
    assert payload(link)["trial_handoff_target_id"] == target["id"]
    source_run_id = payload(submitted)["run_id"]
    assert payload(repeated) == {"run_id": source_run_id, "duplicate": True}
    assert drain() > 0
    assert engine.advance(world.tenant_id, source_run_id, "retry").status == "busy_or_finished"
    _, [source_run] = session(mcp_url, world, ("get_task_run", {"run_id": source_run_id}))
    link_result = payload(source_run)["outcome"]["trial_handoff"]
    assert link_result["status"] == "queued" and link_result["target_automation_id"] == target["id"]
    target_run_id = link_result["run_id"]
    _, [target_run, evidence] = session(mcp_url, world, ("get_task_run", {"run_id": target_run_id}),
                                        ("get_task_evidence", {"task_id": target["id"]}))
    report = payload(target_run)
    assert report["status"] == "completed" and report["source_trial_run_id"] == source_run_id
    assert report["outcome"]["simulated"] and report["outcome"]["would_escalate"]
    assert report["outcome"]["draft"]["source_evidence"] == [source_run_id]
    assert report["outcome"]["draft"]["external_actions_performed"] == 0
    assert payload(evidence)["receipts"] == []
    with tenant_tx(world.tenant_id) as db:
        runs = db.scalars(select(Run).where(Run.automation_id == target["id"])).all()
        assert len(runs) == 1 and runs[0].policy_id is None
        assert runs[0].input["facts"] == {"bom": [{"part_number": "RELAY-12V", "quantity": 8, "supplier": "Parts Co",
                                                    "estimated_total_minor": 20000}], "currency": "INR",
                                         "inventory_basis": "synthetic", "cost_basis": "configured_unit_estimates"}
    with TestClient(create_app()) as browser:
        headers = signed_in_org(browser, world)
        exported = browser.post("/v1/data-export/runs", headers=headers, json={})
    assert exported.status_code == 200
    runs = {row["id"]: row for row in exported.json()["records"]}
    assert runs[source_run_id]["trial_handoff"] == link_result
    assert runs[target_run_id]["source_trial_run_id"] == source_run_id


def test_inventory_handoff_rejects_invalid_links_and_skips_inactive_or_empty_trials(mcp_url, world):
    source, target = _make_handoff_trials(world)
    foreign = World.create("Another Company")
    foreign_target = lifecycle.create(foreign.owner, skill_id="hardware_procurement")
    _, [denied] = session(mcp_url, world, _handoff_link(source, target["id"]), scopes="gluons.read")
    assert error_code(denied) == "FORBIDDEN"
    _, [cross_tenant, wrong_skill, link, stale] = session(
        mcp_url, world, _handoff_link(source, foreign_target["id"]), _handoff_link(source, source["id"]),
        _handoff_link(source, target["id"]), _handoff_link(source, None),
    )
    assert error_code(cross_tenant) == "NOT_FOUND"
    assert error_code(wrong_skill) == "VALIDATION_FAILED"
    assert error_code(stale) == "CONFLICT_VERSION"
    source = payload(link)
    _, [no_reorder] = session(mcp_url, world, _handoff_case(source, "stock-sufficient", count=10))
    lifecycle.pause(world.owner, target["id"], target["version"])
    _, [paused] = session(mcp_url, world, _handoff_case(source, "target-paused"))
    assert drain() > 0
    with tenant_tx(world.tenant_id) as db:
        for response, expected in [(no_reorder, "no_reorder_drafts"), (paused, "target_trial_inactive_or_mode_mismatch")]:
            run = db.get(Run, payload(response)["run_id"])
            assert run.status == "completed" and run.outcome["trial_handoff"]["reason"] == expected
        assert db.scalar(select(Run.id).where(Run.automation_id == target["id"])) is None
    with pytest.raises(GluonsError, match="generated by Gluons"):
        lifecycle.submit_event(world.tenant_id, target["id"], source="manual", source_event_id="trial-handoff:forged",
                               payload={}, actor=world.owner)
    _, [unlinked] = session(mcp_url, world, _handoff_link(source, None))
    assert payload(unlinked)["trial_handoff_target_id"] is None


def test_estimate_cost_never_invents_a_model_price(mcp_url, world):
    _, [draft, live] = session(mcp_url, world, ("estimate_cost", {"skill_id": "property_maintenance"}),
                               ("estimate_cost", {"skill_id": "multichannel_order_entry"}))
    assert payload(draft)["model_cost"]["status"] == "deterministic_no_model"
    unpriced = payload(live)["model_cost"]
    assert unpriced["status"] == "no_evaluated_model_configured" and unpriced["usd_per_task_high"] is None


def test_missing_connections_reflects_real_rows(mcp_url, world):
    _, [result] = session(mcp_url, world, ("list_missing_connections", {"skill_id": "multichannel_order_entry"}))
    missing = payload(result)["missing"]
    assert missing and {row["capability"] for row in missing} >= {"erp"}
    world.connect_erp("http://127.0.0.1:1/simulator")
    automation = world.order_automation()
    _, [bound] = session(mcp_url, world, ("list_missing_connections", {"automation_id": automation["id"]}))
    data = payload(bound)
    assert "erp" in {row["capability"] for row in data["ready"]} and "erp" not in {row["capability"] for row in data["missing"]}


def test_policy_tools_grant_nothing_and_activation_never_self_approves(mcp_url, world):
    world.connect_erp("http://127.0.0.1:1/simulator")
    automation = world.order_automation()
    target = automation["id"]
    _, [preview, status, requested, change] = session(
        mcp_url, world,
        ("policy_preview", {"automation_id": target}),
        ("policy_status", {"automation_id": target}),
        ("policy_request_activation", {"automation_id": target, "mode": "live", "idempotency_key": "ask-owner-activate"}),
        ("set_task_policy", {"automation_id": target, "mode": "supervised", "allowed_actions": ["erp.order.create"],
                             "idempotency_key": "ask-owner-policy", "per_action_limit_minor": 1000}),
    )
    assert payload(preview)["grants_nothing"] is True
    assert "erp.order.create" in {a["name"] for a in payload(preview)["proposed"]["actions"]}
    assert payload(status)["signed_policy"] is None and payload(status)["live"] is False
    asked = payload(requested)
    assert asked["status"] == "owner_confirmation_required" and asked["self_approved"] is False
    assert any("Sign the policy yourself" in step for step in asked["required_owner_steps"])
    assert {m["kind"] for m in asked["missing"]} >= {"policy"}
    assert payload(change)["applied"] is False and payload(change)["diff"]["actions_added"] == ["erp.order.create"]
    with tenant_tx(world.tenant_id) as db:
        assert db.execute(select(AutomationPolicy)).first() is None
        row = db.get(Automation, target)
        assert row.status == "ready" and row.current_policy_id is None
        kinds = set(db.execute(select(Notification.kind)).scalars())
    assert {"policy_activation_requested", "policy_change_requested"} <= kinds


def test_set_task_policy_rejects_an_action_the_skill_does_not_declare(mcp_url, world):
    automation = world.order_automation()
    _, [result] = session(mcp_url, world, ("set_task_policy", {"automation_id": automation["id"], "mode": "live",
                                                               "allowed_actions": ["wire.transfer"],
                                                               "idempotency_key": "undeclared-action"}))
    assert error_code(result) == "VALIDATION_FAILED"


def test_assistant_can_tighten_a_budget_but_never_raise_one(mcp_url, world):
    automation = lifecycle.create(world.owner, skill_id="property_maintenance", monthly_budget_usd=Decimal("50"))
    _, [lowered, raised] = session(mcp_url, world,
                                   ("set_budget", {"monthly_budget_usd": 20, "automation_id": automation["id"],
                                                   "expected_version": automation["version"], "idempotency_key": "lower-budget-1"}),
                                   ("set_budget", {"monthly_budget_usd": 90, "automation_id": automation["id"],
                                                   "idempotency_key": "raise-budget-1"}))
    assert payload(lowered)["monthly_budget_usd"] == "20.00"
    assert error_code(raised) == "OWNER_WEB_REQUIRED"
    assert f"/tasks/{automation['id']}/budget" in raised.content[0].text
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Automation, automation["id"]).monthly_budget_usd == Decimal("20.00")
    # The first ceiling on an unlimited budget is a tightening; the owner can raise it on the web.
    _, [first] = session(mcp_url, world, ("set_budget", {"monthly_budget_usd": 5, "idempotency_key": "org-budget-1"}))
    assert payload(first)["previous_budget_usd"] is None
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Organization, world.tenant_id).monthly_budget_usd == Decimal("5.00")


def test_read_only_assistant_cannot_use_mutating_tools(mcp_url, world):
    automation = world.order_automation()
    _, results = session(mcp_url, world,
                         ("policy_request_activation", {"automation_id": automation["id"], "mode": "live", "idempotency_key": "readonly-ask"}),
                         ("set_budget", {"monthly_budget_usd": 1, "idempotency_key": "readonly-budget"}),
                         ("connection_disconnect", {"connection_id": "con_x", "idempotency_key": "readonly-disc"}),
                         ("phone_route_begin", {"mode": "new_number", "idempotency_key": "readonly-phone"}),
                         scopes="gluons.read")
    assert [error_code(r) for r in results] == ["FORBIDDEN"] * 4


@pytest.mark.parametrize("tier", ["R3", "R4"])
def test_no_assistant_can_approve_high_risk_but_can_deny_it(mcp_url, world, tier):
    first_id, first_version = pending_approval(world, tier=tier)
    second_id, second_version = pending_approval(world, tier=tier)
    _, [approved, denied, denied_again] = session(
        mcp_url, world,
        ("approve_action", {"approval_id": first_id, "decision": "approve", "expected_version": first_version,
                            "idempotency_key": f"approve-high-{tier}"}),
        ("deny_action", {"approval_id": second_id, "expected_version": second_version, "reason": "Not this one",
                         "idempotency_key": f"deny-high-{tier}"}),
        ("approve_action", {"approval_id": first_id, "decision": "deny", "expected_version": first_version,
                            "idempotency_key": f"deny-through-approve-{tier}"}),
    )
    assert error_code(approved) == "FORBIDDEN"
    assert payload(denied)["status"] == "denied"
    assert payload(denied_again)["status"] == "denied"


def test_assistant_binding_inside_its_tier_can_still_approve(mcp_url, world):
    approval_id, version = pending_approval(world, tier="R1")
    _, [result] = session(mcp_url, world, ("approve_action", {"approval_id": approval_id, "decision": "approve",
                                                              "expected_version": version, "idempotency_key": "approve-low-tier"}))
    assert payload(result)["status"] == "approved"


def test_deny_without_the_approvals_scope_is_refused(mcp_url, world):
    approval_id, version = pending_approval(world, tier="R3")
    _, [result] = session(mcp_url, world, ("deny_action", {"approval_id": approval_id, "expected_version": version,
                                                           "idempotency_key": "deny-no-scope"}),
                          scopes="gluons.read gluons.plan gluons.tasks")
    assert error_code(result) == "FORBIDDEN"


def test_business_launch_approval_stays_web_only_but_can_be_denied(mcp_url, world):
    first_id, first_version = pending_approval(world, tier="R1", action="business_launch.plan")
    second_id, second_version = pending_approval(world, tier="R1", action="business_launch.other")
    _, [approved, denied] = session(mcp_url, world,
                                    ("approve_action", {"approval_id": first_id, "decision": "approve", "expected_version": first_version,
                                                        "idempotency_key": "launch-approve"}),
                                    ("deny_action", {"approval_id": second_id, "expected_version": second_version,
                                                     "idempotency_key": "launch-deny"}))
    assert error_code(approved) == "FORBIDDEN" and payload(denied)["status"] == "denied"


def test_phone_tools_only_record_a_request(mcp_url, world):
    _, [begun] = session(mcp_url, world, ("phone_route_begin", {"mode": "carrier_forwarding", "number_hint": "+15550100123",
                                                                "country": "US", "idempotency_key": "phone-begin-1"}))
    route = payload(begun)
    assert route["state"] == "awaiting_provider_setup" and route["test_call_verified"] is False
    _, [status] = session(mcp_url, world, ("phone_route_status", {"route_id": route["route_id"]}))
    assert payload(status)["network_routing_verified"] is False
    with tenant_tx(world.tenant_id) as db:
        assert db.get(PhoneRoute, route["route_id"]).number == "unassigned"


def test_connection_session_tools_return_no_secret_and_disconnect_fences(mcp_url, world):
    connection_id = world.connect_erp("http://127.0.0.1:1/simulator")
    automation = world.order_automation()
    _, [begun] = session(mcp_url, world, ("connection_begin", {"provider": "gmail", "requested_capabilities": ["read_order_messages"],
                                                               "idempotency_key": "conn-begin-1"}))
    started = payload(begun)
    assert "authorization_url" not in started and "token" not in json.dumps(started).lower()
    _, [status, disconnected] = session(mcp_url, world,
                                        ("connection_status", {"session_id": started["session_id"]}),
                                        ("connection_disconnect", {"connection_id": connection_id, "idempotency_key": "conn-off-1"}))
    assert payload(status)["session_id"] == started["session_id"]
    assert payload(disconnected)["status"] == "disconnected"
    assert automation["id"] in payload(disconnected)["affected_automations"]
    assert lifecycle.get(world.owner, automation["id"])["status"] == "waiting_external"


def test_mutating_tools_replay_idempotently(mcp_url, world):
    args = {"monthly_budget_usd": 7, "idempotency_key": "budget-replay-key"}
    _, [first, second] = session(mcp_url, world, ("set_budget", args), ("set_budget", args))
    assert payload(first) == payload(second)



def test_every_tool_says_whether_it_can_reach_outside_gluons(mcp_url, world):
    listed, _ = session(mcp_url, world)
    hints = {tool.name: tool.annotations.open_world_hint for tool in listed.tools}
    assert None not in hints.values(), [name for name, hint in hints.items() if hint is None]
    assert {name for name, hint in hints.items() if hint} == {
        "activate_automation", "resume_task", "approve_action", "check_unresolved_action", "connection_disconnect",
        "start_business_launch_plan", "resume_business_launch_plan"}


def test_plan_tools_render_the_gluons_card_in_mcp_app_hosts(mcp_url, world):
    listed, _ = session(mcp_url, world)
    tools = {tool.name: tool for tool in listed.tools}
    for name in ("start_business_discovery", "answer_business_discovery", "get_business_discovery_state",
                 "get_owner_fit_questions", "assess_owner_fit", "materialize_business_blueprint"):
        meta = tools[name].meta or {}
        assert meta["ui"]["resourceUri"] == "ui://gluons/card-v2.html" == meta["openai/outputTemplate"]
        assert tools[name].annotations.open_world_hint is False
    # Matching a goal is a step for the assistant. A card there would put an extra tap before the first question.
    for name in ("get_assistant_guide", "match_business_goal"):
        assert "ui" not in (tools[name].meta or {})
    _, _, pair = issue(world, scopes=ALL_SCOPES)

    async def read():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {pair['access_token']}"}, timeout=30) as http:
            async with Client(streamable_http_client(mcp_url, http_client=http)) as client:
                return await client.read_resource("ui://gluons/card-v2.html")

    card = anyio.run(read).contents[0]
    assert card.mime_type == "text/html;profile=mcp-app"
    assert "ui/notifications/tool-result" in card.text and "answer_business_discovery" in card.text

    # ChatGPT lets a card call only the tools that say so. Every tool named in the card has to be one of them, and
    # nothing that signs, approves, connects or spends may be.
    called = set(re.findall(r'callTool\("([a-z_]+)"', card.text))
    reachable = {name for name, tool in tools.items() if (tool.meta or {}).get("openai/widgetAccessible") is True}
    assert called and called <= reachable
    assert reachable == {"start_business_discovery", "answer_business_discovery", "revise_business_discovery_answer",
                         "get_business_discovery_state", "get_owner_fit_questions", "assess_owner_fit",
                         "materialize_business_blueprint"}
    assert all(tools[name].meta["ui"]["visibility"] == ["model", "app"] for name in reachable)
    # It loads nothing from anywhere, and may only open Gluons Web.
    assert card.meta["ui"]["csp"] == {"connectDomains": [], "resourceDomains": []}
    assert card.meta["openai/widgetCSP"] == {"connect_domains": [], "resource_domains": [],
                                             "redirect_domains": get_settings().web_origins}
    assert not re.search(r"""(?:src|href)=["']https?:|@import|url\((?!#)""", card.text), "only a gradient drawn in the card itself"
