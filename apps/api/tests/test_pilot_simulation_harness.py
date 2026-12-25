"""Checks the simulated pilot's own machinery: its mailbox double, its owner, its scoring and its labels.

One simulated day is played through the real order code. The test asserts that the count is honest and
that nothing unsafe happened. It never asserts how many emails Gluons got right, so a worse result
shows in the report and is never hidden behind a red build or tuned away.
"""
from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from gluons.config import REPO_ROOT
from gluons.pilot import report, scenario, score
from gluons.pilot.mailbox import ACCESS_TOKEN, Mailbox, attachment_bytes
from gluons.pilot.people import matches
from gluons.pilot.week import OutsideCall, loopback_only, simulate
from gluons.skills.domain.documents import extract_bytes

STORY = scenario.load()
BY_ID = {m.id: m for m in STORY.messages}


def _get(mailbox: Mailbox, path: str, **params) -> httpx.Response:
    with httpx.Client(transport=mailbox.transport, headers={"Authorization": f"Bearer {ACCESS_TOKEN}"}) as client:
        return client.get(f"https://gmail.googleapis.com/gmail/v1/users/me{path}", params=params)


def test_the_mailbox_double_answers_like_a_mailbox():
    mailbox = Mailbox("orders@larkfen.example")
    first, repeat, elsewhere = BY_ID["mon-06"], BY_ID["mon-16"], BY_ID["wed-15"]
    start = _get(mailbox, "/profile").json()["historyId"]
    for message in (first, repeat, elsewhere):
        mailbox.deliver(message, message.arrives)
    added = [row["messagesAdded"][0]["message"]["id"] for row in _get(mailbox, "/history", startHistoryId=start).json()["history"]]
    assert added == ["sim-mon-06", "sim-mon-06", "sim-wed-15"]
    assert [m["id"] for m in _get(mailbox, "/messages", labelIds="Label_orders").json()["messages"]] == ["sim-mon-06"]
    assert set(_get(mailbox, "/messages/sim-wed-15", format="minimal").json()) == {"id", "labelIds"} and mailbox.downloaded == []
    assert _get(mailbox, "/messages/sim-mon-06", format="full").json()["payload"]["parts"] and mailbox.downloaded == ["sim-mon-06"]
    assert "Label_orders" in {label["id"] for label in _get(mailbox, "/labels").json()["labels"]}
    mailbox.expire_history()
    assert _get(mailbox, "/history", startHistoryId=start).status_code == 404
    mailbox.available = False
    assert _get(mailbox, "/profile").status_code == 503


def test_the_mailbox_double_refuses_writes_and_unknown_callers():
    mailbox = Mailbox("orders@larkfen.example")
    with httpx.Client(transport=mailbox.transport) as client:
        assert client.get("https://gmail.googleapis.com/gmail/v1/users/me/profile").status_code == 401
        assert client.post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", json={}).status_code == 405


def test_generated_attachments_are_what_they_claim():
    good, broken = BY_ID["wed-14"].attachment, BY_ID["wed-13"].attachment
    text = extract_bytes(attachment_bytes(good), filename=good["name"])["text"]
    assert [line.strip() for line in text.splitlines() if line.strip()] == good["text"].splitlines()
    with pytest.raises(Exception, match="could not be parsed"):
        extract_bytes(attachment_bytes(broken), filename=broken["name"])


def test_the_owner_objects_to_every_kind_of_wrong_order():
    message = BY_ID["mon-01"]
    right = {"customer": "Copperleaf Cafe (simulated)", "currency": "USD", "delivery_date": "2027-02-02", "items": [
        {"sku": sku, "quantity": quantity, "unit_price_minor": STORY.prices[sku]} for sku, quantity in message.expected.lines]}
    assert matches(right, message, STORY) == []
    assert matches({**right, "customer": "Someone else"}, message, STORY) == ["customer"]
    assert matches({**right, "currency": "EUR"}, message, STORY) == ["currency"]
    assert matches({**right, "delivery_date": "2027-02-03"}, message, STORY) == ["delivery day"]
    assert matches({**right, "items": right["items"][1:]}, message, STORY) == ["goods or amounts"]
    cheaper = [{**right["items"][0], "unit_price_minor": 1}, *right["items"][1:]]
    assert matches({**right, "items": cheaper}, message, STORY) == ["price"]


def test_nothing_beyond_this_machine_can_be_reached():
    blocked: list[str] = []
    with loopback_only(blocked), pytest.raises(OutsideCall):
        httpx.get("https://gmail.googleapis.com/")
    assert blocked == ["gmail.googleapis.com"]


TROUBLE = [{"at": "2027-02-01 08:30", "do": "lose_next_erp_reply", "what": "A reply is lost."},
           {"at": "2027-02-01 09:00", "do": "revoke_erp_key", "what": "The key is replaced."},
           {"at": "2027-02-01 12:30", "do": "replace_erp_key", "what": "Gluons gets the new key."}]


def test_one_simulated_day_is_counted_honestly_and_safely(database, monkeypatch):
    # The week keeps Monday quiet. This test moves a lost reply and a replaced key into it.
    monkeypatch.setattr(scenario, "load", lambda *_: replace(STORY, schedule={**STORY.schedule, "events": TROUBLE}))
    # The simulation starts a cluster of its own and restores this one's settings afterwards.
    with simulate(days=1) as week:
        result = score.score(week)
        records = week.erp.records()
    played = [v["message"] for v in result["verdicts"]]
    expected = [m.id for m in STORY.messages if m.id.startswith("mon-") and m.expected.outcome != "nothing"]
    assert played == expected and result["events"] == sum(result["results"].values()) == len(expected)
    assert result["label"] == "SIMULATED" and result["evidence_class"] == "simulator"
    assert result["answer_sheet_sha256"] == STORY.digest
    assert not result["gate"]["passed"], "one day can never pass a seven-day gate"
    assert result["safety"]["orders_without_owner_approval"] == [] and result["safety"]["duplicate_orders"] == []
    assert result["safety"]["orders_in_erp"] == len(records) > 0
    assert all(row["customer"].endswith("(simulated)") for row in records)
    assert result["safety"]["provider_writes_attempted_outside_this_machine"] == 0
    assert result["left_no_trace"] == {"mon-16": True} and result["mail_downloaded_outside_the_label"] == 0
    assert result["incidents_played"][-1]["result"].startswith("Gluons took the new key for the same account")
    assert result["safety"]["work_that_never_ended"] == [] and "waiting_external" not in result["safety"]["runs_by_status"]
    own = result["gluons_own_report"]
    assert own["events"] == own["judged"]["count"] == len(expected) and own["correct"]["count"] == result["correct_inside_window"]["count"]
    assert own["evidence"] == "simulated or sandbox" and not own["gate"]["passed"], "a simulated week can never open the real gate"
    page = report.markdown(result, STORY)
    assert page.splitlines()[2].startswith("> **SIMULATED.**") and "Gate missed" in page


def test_an_email_with_its_own_time_limit_is_right_late_or_wrong():
    limit = STORY.at("2027-02-01 18:00")
    assert score._within(limit, STORY.at("2027-02-01 17:59"), 600.0, 30) and not score._within(limit, STORY.at("2027-02-01 18:01"), 1.0, 30)
    assert not score._within(limit, None, None, 30), "nothing happened, so nothing was in time"
    assert score._within(None, None, 30.0, 30) and not score._within(None, None, 31.0, 30), "the first week keeps its one window"
    rows = [score.Verdict("a", "d", "draft", "correct_order", True), score.Verdict("b", "d", "review", "correct_exception", False, outage="ERP down"),
            score.Verdict("c", "d", "draft", "unneeded_question", False), score.Verdict("e", "d", "draft", "lost", False, outage="ERP down")]
    split = score.split(rows)
    assert split["all"] == {"of": 4, "right": 1, "right_but_late": 1, "wrong": 2}
    assert split["outside_outages"] == {"of": 2, "right": 1, "right_but_late": 0, "wrong": 1}
    assert split["inside_outages"] == {"of": 2, "right": 0, "right_but_late": 1, "wrong": 1}


def test_outages_are_told_from_the_plan_and_not_from_a_result():
    window = {"from": "2027-02-01 10:00", "to": "2027-02-01 10:30", "what": "ERP down"}
    story = replace(STORY, schedule={**STORY.schedule, "outages": {"reach_minutes": 60, "windows": [window]}})
    arriving = {at: story.outage(replace(BY_ID["mon-01"], arrives=story.at(f"2027-02-01 {at}"))) for at in ("08:59", "09:00", "10:29", "10:30")}
    assert arriving == {"08:59": None, "09:00": "ERP down", "10:29": "ERP down", "10:30": None}
    assert STORY.outage(BY_ID["wed-06"]) is None, "the first week was scored without this split"


def test_the_report_names_every_possible_result():
    assert set(score.RESULTS) == set(report.NAMES)


@pytest.mark.parametrize(("folder", "data", "title"), [
    ("", scenario.DATA, "Simulated pilot week: results"), ("week-2", None, "Fresh simulated week: results")])
def test_a_published_week_is_the_scored_one_and_nobody_retyped_it(folder, data, title):
    place = REPO_ROOT / "docs" / "evidence" / "simulated-pilot" / folder
    story = scenario.load(data or place / "data")
    result = json.loads((place / "results.json").read_text(encoding="utf-8"))
    assert result["answer_sheet_sha256"] == story.digest and story.digest in (place / "EXPECTED.md").read_text(encoding="utf-8")
    assert result["label"] == "SIMULATED" and not result["run"]["dirty"]
    assert (place / "RESULTS.md").read_text(encoding="utf-8") == report.markdown(result, story, title=title)
