"""One way in: the owner's words lead to one next step, in the right business, from any chat."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import update

from gluons import discovery_sessions, entry, setup_sessions
from gluons.authz import Principal, Role
from gluons.core import GluonsError, utcnow
from gluons.db.models import DiscoverySession, Organization
from gluons.db.session import tenant_tx
from helpers import World, add_member, make_user, order_event
from test_mcp_tools_contract import mcp_url as mcp_url
from test_mcp_tools_contract import payload, session


@pytest.fixture(autouse=True)
def signed_in(world):
    world.owner = replace(world.owner, session_id="browser-session")


WORDS = {
    "new_business": ["build me an online tshirt store", "I want to start a business", "Make me a million-dollar business.", "how to sell online courses",
                     "launch a newsletter about gardening", "give me some business ideas", "help me open a coffee brand", "Start an online business. You decide everything.",
                     "I want to make money on the side", "Plan and start a new business", "Build a shop that rents hats to houseplants."],
    "existing_work": ["Orders arrive in Gmail. Put them in ERPNext.", "Reorder stock when we run low.", "Send a technician when a customer reports a leak.",
                      "automate my invoices", "can you handle our supplier emails", "Text my team whenever stock is short.", "Hand over work I already do",
                      "take over my order inbox", "every booking should go into our calendar and send the customer a quote"],
    "running_work": ["What is running? Stop the stock job.", "what needs my approval", "pause everything", "did anything go wrong, what failed", "status",
                     "See what is running or waiting for me", "anything for me?"],
    "resume": ["Keep going with the plan from my other chat.", "continue", "where were we", "finish setting up", "pick up where I left off"],
    "choose": ["hi", "hello gluons", "what can you do", "help", "tell me about yourself", "banana", "I am a dentist"],
}


@pytest.mark.parametrize(("path", "text"), [(path, text) for path, texts in WORDS.items() for text in texts])
def test_the_owners_words_lead_to_one_path(path, text):
    assert entry.route(text) == path


def test_a_goal_goes_straight_to_its_first_question(world, mcp_url):
    tools, [first] = session(mcp_url, world, ("start_here", {"request": "build me an online t-shirt store"}))
    step = payload(first)
    assert step["path"] == "new_business" and step["business"] == {"id": world.tenant_id, "name": "Acme Foods"}
    assert step["next_step"]["tool"] == "start_business_discovery" and step["next_step"]["arguments"]["archetype_id"]
    assert step["next_step"]["tool"] in {tool.name for tool in tools.tools} and step["question"] is None
    _, [started] = session(mcp_url, world, ("start_business_discovery", {**step["next_step"]["arguments"], "idempotency_key": "entry-plan-1"}))
    assert payload(started)["business"]["name"] == "Acme Foods" and payload(started)["question"]


def test_an_open_question_offers_choices_that_each_lead_somewhere(world):
    asked = entry.begin(world.owner, "hello")
    assert asked["path"] == "choose" and asked["next_step"]["tool"] == "start_here"
    for choice in asked["question"]["choices"]:
        assert entry.begin(world.owner, choice["label"])["path"] == choice["value"]


def test_existing_work_names_what_could_take_it_over(world):
    step = entry.begin(world.owner, "Orders arrive in Gmail. Put them in ERPNext.")
    assert step["next_step"] == {"tool": "start_workflow_setup", "arguments": {"intent": "delegate_workflow"}, "instruction": step["next_step"]["instruction"]}
    assert "multichannel_order_entry" in [option["skill_id"] for option in step["options"]]
    setup = setup_sessions.start_guided(world.owner, "delegate_workflow", "entry-work-1")
    assert setup["business"]["name"] == "Acme Foods"


def test_a_second_chat_finds_what_the_first_one_left_open(world, mcp_url):
    plan = discovery_sessions.start(world.owner)
    _, [found] = session(mcp_url, world, ("start_here", {"request": "keep going with the plan from my other chat"}))
    step = payload(found)
    assert step["path"] == "resume" and step["next_step"]["arguments"] == {"discovery_session_id": plan["discovery_session_id"]}
    _, [resumed] = session(mcp_url, world, (step["next_step"]["tool"], step["next_step"]["arguments"]))
    assert payload(resumed)["question"]["prompt"] == plan["question"]["prompt"]
    # A new goal doesn't quietly throw the open plan away.
    again = entry.begin(world.owner, "start a podcast business")
    assert again["next_step"]["tool"] == "get_business_discovery_state" and "Ask whether to continue it" in again["next_step"]["instruction"]


def test_an_owner_can_start_over(world, mcp_url):
    plan = discovery_sessions.start(world.owner, archetype_id="print_on_demand_merch")
    named = {"discovery_session_id": plan["discovery_session_id"], "expected_version": plan["version"]}
    with pytest.raises(GluonsError):
        discovery_sessions.drop(replace(world.owner, role=Role.APPROVER), named["discovery_session_id"], expected_version=plan["version"])
    _, [stale, dropped, fresh] = session(mcp_url, world, ("drop_business_discovery", {**named, "expected_version": plan["version"] + 1}),
                                         ("drop_business_discovery", named), ("start_here", {"request": "build me an online tshirt store"}))
    assert "VERSION" in str(stale) and payload(dropped)["dropped"] is True
    assert payload(fresh)["next_step"]["tool"] == "start_business_discovery" and payload(fresh)["saved"] == []


def test_a_plan_that_was_created_cannot_be_dropped(world):
    plan = discovery_sessions.start(world.owner)
    with tenant_tx(world.tenant_id, world.user_id) as db:
        db.execute(update(DiscoverySession).where(DiscoverySession.id == plan["discovery_session_id"]).values(status="materialized"))
    with pytest.raises(GluonsError, match="already created"):
        discovery_sessions.drop(world.owner, plan["discovery_session_id"], expected_version=plan["version"])


def test_several_open_setups_are_named_and_an_expired_one_is_not_offered(world):
    plan = discovery_sessions.start(world.owner)
    setup_sessions.start_guided(world.owner, "delegate_workflow", "entry-several")
    step = entry.begin(world.owner, "continue")
    assert [item["kind"] for item in step["saved"]] == ["business_plan", "existing_work"] and "Ask which one" in step["next_step"]["instruction"]
    with tenant_tx(world.tenant_id) as db:
        db.execute(update(DiscoverySession).where(DiscoverySession.id == plan["discovery_session_id"]).values(expires_at=utcnow() - timedelta(minutes=1)))
        org = db.get(Organization, world.tenant_id)
        org.setup_sessions = {key: {**item, "expires_at": (utcnow() - timedelta(minutes=1)).isoformat()} for key, item in org.setup_sessions.items()}
    after = entry.begin(world.owner, "continue")
    assert after["saved"] == [] and after["path"] == "choose", "an abandoned setup that ran out leads to a fresh start"


def test_two_businesses_of_one_owner_never_mix(world, mcp_url):
    second = World.create("Harbor Prints")
    identity_owner = world.user_id
    add_member(second.tenant_id, identity_owner, "owner")
    there = replace(world.owner, tenant_id=second.tenant_id)
    discovery_sessions.start(world.owner)
    here, other = entry.begin(world.owner, "continue"), entry.begin(there, "continue")
    assert (here["business"]["name"], len(here["saved"])) == ("Acme Foods", 1) and (other["business"]["name"], other["saved"]) == ("Harbor Prints", [])
    assert here["other_businesses"] == 1 and "connects Gluons again" in here["switch_business"]
    assert "Harbor Prints" not in str(here), "another business is counted, never named"


def test_someone_who_is_not_the_owner_gets_what_they_may_see(world):
    user_id, _ = make_user()
    add_member(world.tenant_id, user_id, "viewer")
    step = entry.begin(Principal(kind="user", tenant_id=world.tenant_id, user_id=user_id, role=Role.VIEWER), "start a new business")
    assert step["path"] == "running_work" and "Only the owner" in step["next_step"]["instruction"] and step["saved"] == []


def test_running_work_puts_approvals_first(world, erp, sandbox_erp):
    from helpers import drain

    world.connect_erp(sandbox_erp)
    task = world.supervised_automation()["id"]
    assert entry.begin(world.owner, "what is running?")["next_step"]["tool"] == "list_running_tasks"
    order_event(world, task, "entry-order", "2 cases FISH-1")
    drain()
    step = entry.begin(world.owner, "what needs my approval?")
    assert step["next_step"]["tool"] == "list_pending_approvals" and step["work"] == {"automations": 1, "waiting_for_approval": 1}


@pytest.mark.parametrize("text", ["", " ", "x", "y" * 1001])
def test_empty_or_endless_requests_are_refused(world, text):
    with pytest.raises(GluonsError):
        entry.begin(world.owner, text)


@pytest.mark.parametrize(("text", "skill"), [
    ("Orders arrive in Gmail. Put them in ERPNext.", "multichannel_order_entry"), ("Reorder stock when we run low.", "inventory_reorder"),
    ("Send a technician when a customer reports a leak.", "home_service_dispatch"), ("answer phone orders for my restaurant", "restaurant_voice_ordering"),
    ("handle returns for my store", "ecommerce_returns"), ("find a cheaper supplier for our parts", "hardware_procurement"), ("do my bookkeeping", "bookkeeping_reconciliation"),
    ("book couriers and print shipping labels", "outbound_shipping_management"), ("screen applicants for a job", "candidate_screening"),
    ("post on instagram for us", "social_media_operations"), ("follow up my leads", "lead_research_and_outreach"), ("chase our unpaid invoices", "accounting_practice_operations"),
    ("win back abandoned carts", "abandoned_cart_retention"),
])
def test_the_work_people_name_finds_the_skill_that_does_it(text, skill):
    from gluons.skills.catalog import _score
    from gluons.skills.registry import get_registry

    ranked = sorted(get_registry().all(), key=lambda item: _score(item, text), reverse=True)
    assert skill in [item.contract.slug for item in ranked[:2]], [(item.contract.slug, _score(item, text)) for item in ranked[:4]]
