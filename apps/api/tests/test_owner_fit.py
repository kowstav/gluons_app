"""Owner fit splits a launch roadmap by who acts, and never hands Gluons money, sign-ins or publishing."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from gluons.api.app import create_app
from gluons.archetypes import owner_fit
from gluons.archetypes.catalog import get_catalog
from gluons.core import GluonsError
from test_api_foundation import signed_in_org
from test_mcp_tools_contract import mcp_url, payload, session  # noqa: F401

FIRST_TIMER = {"selling_experience": "never", "creative_assets": "ready", "weekly_hours": "5_10", "hands_on": "handle_it"}


class Reader:
    def require(self, *_: str) -> None:
        return None


def titles(result, bucket):
    return [item["title"] for item in result["split"][bucket]]


def test_tshirt_first_timer_keeps_spending_sign_ins_and_publishing(database):
    result = owner_fit.assess(Reader(), "print_on_demand_merch", FIRST_TIMER)
    decide = titles(result, "you_decide")
    assert "Order physical samples of each design" in decide
    assert "Connect the print partner" in decide and "Publish listings after sample approval" in decide
    assert "Prepare 5-10 designs and pick blanks" in titles(result, "you_do")
    assert "Review shipping exceptions" in titles(result, "gluons")
    assert result["grants_authority"] is False and result["summary"].startswith("You're a first-time seller")
    assert sum(result["counts"].values()) == 12


def test_hands_on_answer_moves_work_toward_the_owner(database):
    handled = owner_fit.assess(Reader(), "print_on_demand_merch", FIRST_TIMER)
    yourself = owner_fit.assess(Reader(), "print_on_demand_merch", {**FIRST_TIMER, "hands_on": "show_me"})
    assert yourself["counts"]["gluons"] < handled["counts"]["gluons"]


@pytest.mark.parametrize("archetype_id", [a.id for a in get_catalog().all()])
def test_money_sign_ins_and_publishing_never_land_with_gluons(database, archetype_id):
    for hands_on in ("handle_it", "draft_for_me", "show_me"):
        result = owner_fit.assess(Reader(), archetype_id, {**FIRST_TIMER, "hands_on": hands_on, "creative_assets": "need_help"})
        for item in result["split"]["gluons"]:
            assert item["setup_area"] is None
            assert not owner_fit._MONEY.search(item["title"]) and not owner_fit._PUBLISH.search(item["title"])


def test_answers_are_validated(database):
    with pytest.raises(GluonsError):
        owner_fit.assess(Reader(), "print_on_demand_merch", {**FIRST_TIMER, "weekly_hours": "all_day"})
    with pytest.raises(GluonsError):
        owner_fit.assess(Reader(), "print_on_demand_merch", {**FIRST_TIMER, "password": "x"})


def test_rest_owner_fit(world):
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    asked = client.get("/v1/archetypes/print_on_demand_merch/owner-fit", headers=headers)
    assert asked.status_code == 200 and [q["id"] for q in asked.json()["questions"]] == list(FIRST_TIMER)
    split = client.post("/v1/archetypes/print_on_demand_merch/owner-fit", headers=headers, json={"answers": FIRST_TIMER})
    assert split.status_code == 200 and split.json()["counts"]["you_decide"] >= 3
    bad = client.post("/v1/archetypes/print_on_demand_merch/owner-fit", headers=headers, json={"answers": {"hands_on": "x"}})
    assert bad.status_code == 422


def test_mcp_owner_fit_tools(mcp_url, world):  # noqa: F811
    tools, (asked, split) = session(mcp_url, world, ("get_owner_fit_questions", {"archetype_id": "print_on_demand_merch"}),
                                    ("assess_owner_fit", {"archetype_id": "print_on_demand_merch", **FIRST_TIMER}))
    assert {"get_owner_fit_questions", "assess_owner_fit"} <= {tool.name for tool in tools.tools}
    assert len(payload(asked)["questions"]) == 4
    assert payload(split)["next_step"]["tool"] == "materialize_business_blueprint"


@pytest.mark.parametrize(("goal", "expected"), [
    ("build me an online tshirt store", "print_on_demand_merch"),
    ("@gluons build me an ecom brand", "ecommerce_d2c_brand"),
    ("start a paid newsletter", "paid_newsletter_media"),
])
def test_plain_goals_match_a_business_type(database, goal, expected):
    from gluons.archetypes import service
    assert service.match_goal(Reader(), goal)["match"]["archetype_id"] == expected


def test_unmatched_goal_points_to_the_catalog(world):
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    result = client.post("/v1/discovery/match", headers=headers, json={"goal": "something quite unusual"}).json()
    assert result["match"] is None and result["next_step"]["tool"] == "list_business_archetypes"


def test_mcp_matches_a_goal(mcp_url, world):  # noqa: F811
    _, (matched,) = session(mcp_url, world, ("match_business_goal", {"goal": "build me an online tshirt store"}))
    assert payload(matched)["match"]["archetype_id"] == "print_on_demand_merch"
