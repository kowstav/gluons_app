"""Chat guidance and typed handoffs exercised through the authenticated MCP transport."""
from __future__ import annotations

import re

from sqlalchemy import select

from gluons.db.models import Automation, Organization, Run
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle, worker
from test_mcp_tools_contract import error_code, payload, session
from test_mcp_tools_contract import mcp_url as mcp_url


def test_assistants_can_read_guides_with_existing_tools_and_no_business_mutation(mcp_url, world):
    expected_tools = {
        "first_request": ("discover_automations", "inspect_automation", "create_automation", "start_trial", "get_task_evidence"),
        "change_settings": ("configure_automation", "configure_alert_setting", "set_budget", "set_task_policy", "set_skill_model"),
        "start_business": ("start_business_discovery", "start_workflow_setup", "answer_workflow_setup", "link_workflow_draft"),
        "discover_business": ("get_business_discovery_state", "start_business_discovery", "answer_business_discovery",
                              "revise_business_discovery_answer", "get_business_archetype", "get_owner_fit_questions",
                              "assess_owner_fit", "materialize_business_blueprint",
                              "start_trial"),
        "delegate_workflow": ("prepare_workflow_gmail", "prepare_workflow_gmail_intake", "inspect_automation", "submit_service_dispatch_trial_case"),
        "run_and_combine": ("start_trial", "configure_trial_handoff", "policy_request_activation"),
        "monitor_and_recover": ("get_task_run", "get_alerts", "acknowledge_alert", "pause_task", "resume_task", "cancel_task"),
    }
    calls = [("get_assistant_guide", {"guide_id": guide_id}) for guide_id in expected_tools]
    listed, answers = session(mcp_url, world, *calls, scopes="gluons.read")
    available = {tool.name: tool for tool in listed.tools}
    assert available["get_assistant_guide"].annotations.read_only_hint is True
    for guide_id, answer in zip(expected_tools, answers, strict=True):
        guide = payload(answer)
        assert guide["guide_id"] == guide_id and len(guide["revision"]) == 64
        mentioned = set(re.findall(r"`([a-z_]+)`", guide["instructions"])) - {"start_business", "delegate_workflow"}
        assert set(expected_tools[guide_id]) <= mentioned <= available.keys()
        assert guide["instructions"].startswith("# ")
    _, (denied,) = session(mcp_url, world, calls[0], scopes="gluons.tasks")
    assert error_code(denied) == "FORBIDDEN"
    with tenant_tx(world.tenant_id) as db:
        assert not db.get(Organization, world.tenant_id).setup_sessions
        assert not db.scalars(select(Automation.id)).all()


def test_chat_links_one_clean_order_to_shipping_review_and_keeps_exceptions_at_source(mcp_url, world, erp, sandbox_erp):
    world.connect_erp(sandbox_erp)
    draft = world.order_automation()
    shipping = lifecycle.create(world.owner, skill_id="outbound_shipping_management")
    source = lifecycle.start_trial(world.owner, draft["id"], "shadow", draft["version"])
    target = lifecycle.start_trial(world.owner, shipping["id"], "shadow", shipping["version"])
    wrong = lifecycle.create(world.owner, skill_id="hardware_procurement")

    def link(target_id):
        return ("configure_trial_handoff", {"automation_id": source["id"], "target_automation_id": target_id,
                                            "expected_version": source["version"]})

    def sample(key, text):
        return ("submit_order_trial_case", {"automation_id": source["id"], "idempotency_key": key,
                                           "sample_sender": "orders@harbor-bistro.com", "text": text})

    order = sample("shipping-known-order", "2 cases FISH-1")
    review = sample("shipping-ambiguous-order", "3 oil")
    _, (wrong_link, linked, submitted, repeat, ambiguous) = session(
        mcp_url, world, link(wrong["id"]), link(target["id"]), order, order, review,
    )
    assert error_code(wrong_link) == "VALIDATION_FAILED"
    assert payload(linked)["trial_handoff_target_id"] == target["id"]
    source_run_id = payload(submitted)["run_id"]
    assert payload(repeat) == {"run_id": source_run_id, "duplicate": True}
    worker.drain()
    with tenant_tx(world.tenant_id) as db:
        result = db.get(Run, source_run_id).outcome["trial_handoff"]
        assert result["status"] == "queued"
        assert db.get(Run, payload(ambiguous)["run_id"]).outcome["trial_handoff"]["reason"] == "order_review_required"
        assert db.scalars(select(Run.id).where(Run.automation_id == target["id"])).all() == [result["run_id"]]
        downstream = db.get(Run, result["run_id"])
        assert downstream.policy_id is None
        assert downstream.input == {"facts": {"order_basis": "order_trial_draft", "currency": "USD",
                                              "requested_delivery_date": None, "order_lines": [{"sku": "FISH-1", "quantity": 2}]},
                                    "source_evidence": [source_run_id]}
    _, (observed, evidence) = session(mcp_url, world, ("get_task_run", {"run_id": result["run_id"]}),
                                      ("get_task_evidence", {"task_id": target["id"]}))
    shipping_run = payload(observed)
    assert shipping_run["source_trial_run_id"] == source_run_id
    assert shipping_run["outcome"]["draft"]["external_actions_performed"] == 0
    assert payload(evidence)["receipts"] == [] and erp.orders() == []
    lifecycle.pause(world.owner, target["id"], target["version"])
    _, (blocked,) = session(mcp_url, world, sample("shipping-paused-destination", "4 cases FISH-1"))
    worker.drain()
    with tenant_tx(world.tenant_id) as db:
        assert db.get(Run, payload(blocked)["run_id"]).outcome["trial_handoff"]["reason"] == "target_trial_inactive_or_mode_mismatch"


def test_a_missing_permission_comes_with_the_page_where_the_owner_can_act(world):
    import pytest

    from gluons.authz import Principal, Role
    from gluons.core import GluonsError

    assistant = Principal(kind="assistant", tenant_id=world.tenant_id, user_id=world.user_id, role=Role.OWNER, scopes=frozenset({"gluons.read"}))
    with pytest.raises(GluonsError) as refused:
        assistant.require("connections:manage")
    details = refused.value.details
    assert details["owner_url"].endswith("/connections") and details["missing_scope"] == "gluons.connections"
    with pytest.raises(GluonsError) as refused:
        assistant.require("policies:sign")
    assert "missing_scope" not in refused.value.details, "no scope lets an assistant sign"
    viewer = Principal(kind="assistant", tenant_id=world.tenant_id, user_id=world.user_id, role=Role.VIEWER, scopes=frozenset({"gluons.read"}))
    with pytest.raises(GluonsError) as refused:
        viewer.require("connections:manage")
    assert refused.value.details == {}, "the person can't do it either, so there is no page to send them to"
