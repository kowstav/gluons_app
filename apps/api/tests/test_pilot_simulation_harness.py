"""Checks the simulated pilot's own machinery: its mailbox double, its owner, its scoring and its labels.

One simulated day is played through the real order code. The test asserts that the count is honest and
that nothing unsafe happened. It never asserts how many emails Gluons got right, so a worse result
shows in the report and is never hidden behind a red build or tuned away.
"""
from __future__ import annotations

import json
import os
import socket
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from gluons.config import REPO_ROOT
from gluons.pilot import model_plan, report, scenario, score
from gluons.pilot.mailbox import ACCESS_TOKEN, Mailbox, attachment_bytes
from gluons.pilot.model_door import NOBODY, REAL, STAND_IN, ModelDoor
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


@pytest.fixture
def model_calls(monkeypatch):
    """Stands where the product calls a provider, so no test spends money or sends an email anywhere."""
    from gluons.models import providers

    seen = []

    def infer(**request):
        seen.append({"proxy": os.environ.get("HTTPS_PROXY"), "lookup": socket.getaddrinfo, **request})
        if request["provider"] == "reaches-out":
            socket.getaddrinfo("api.example.com", 443)
        return providers.InferenceResponse("{}", {"input_tokens": 7, "output_tokens": 3})

    monkeypatch.setattr(providers, "infer", infer)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:1")
    return seen


REQUEST = {"model_id": "m-1", "schema": {}, "system": "s", "user": "u"}


def test_the_model_door_opens_the_network_for_one_real_call_only(model_calls):
    from gluons.models import providers

    blocked: list[str] = []
    before = socket.getaddrinfo
    with loopback_only(blocked) as outside:
        door = ModelDoor(outside, live=True)
        close = door.install()
        providers.infer(provider="p", **REQUEST)
        assert model_calls[0]["lookup"] is before and model_calls[0]["proxy"] == "http://proxy.example:1"
        assert socket.getaddrinfo is not before and "HTTPS_PROXY" not in os.environ, "the guard is back after the call"
        close()
    assert os.environ["HTTPS_PROXY"] and socket.getaddrinfo is before and blocked == []
    assert door.summary() == {"read_by": REAL, "models": ["p:m-1"], "calls": 1, "unanswered": 0, "input_tokens": 7, "output_tokens": 3}


def test_a_week_that_is_not_live_blocks_and_reports_a_real_model_call(model_calls):
    from gluons.models import providers

    blocked: list[str] = []
    with loopback_only(blocked) as outside:
        door = ModelDoor(outside)
        close = door.install()
        with pytest.raises(OutsideCall):
            providers.infer(provider="reaches-out", **REQUEST)
        close()
    assert blocked == ["api.example.com"] and door.summary()["read_by"] == NOBODY and door.summary()["unanswered"] == 1


def test_a_planned_model_outage_and_a_stand_in_are_both_on_the_record(model_calls):
    from gluons.models import providers

    with loopback_only([]) as outside:
        door = ModelDoor(outside, live=True)
        close = door.install()
        door.available = False
        with pytest.raises(httpx.ConnectError):
            providers.infer(provider="p", **REQUEST)
        door.available = True
        providers.infer(provider="p", **REQUEST)
        providers.infer(provider="p", transport=httpx.MockTransport(lambda _: httpx.Response(200)), **REQUEST)
        close()
    summary = door.summary()
    assert (summary["calls"], summary["unanswered"]) == (3, 1) and summary["read_by"] == STAND_IN, "one stand-in answer makes it a rehearsal"


def test_a_rehearsal_can_never_be_read_as_a_score():
    result = json.loads((REPO_ROOT / "docs/evidence/simulated-pilot/week-2/results.json").read_text(encoding="utf-8"))
    story = scenario.load(REPO_ROOT / "docs/evidence/simulated-pilot/week-2/data")
    reader = {"read_by": STAND_IN, "models": ["p:m-1"], "calls": 9, "unanswered": 1, "input_tokens": 70, "output_tokens": 30}
    page = report.markdown({**result, "reader": reader}, story)
    assert "REHEARSAL, NOT A SCORE" in page.split("**Gate")[0] and "9 calls, 1 without an answer" in page
    real = report.markdown({**result, "reader": {**reader, "read_by": REAL}}, story)
    assert "REHEARSAL" not in real and "A real language model read the mail: p:m-1" in real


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


PLAN = model_plan.Plan(provider="google", model_id="stand-in-for-a-model", input_usd_per_mtok="0.25", output_usd_per_mtok="1.50",
                       price_source="an invented price for a rehearsal", limit_usd="1.00")


def _free_text(story):
    """Monday's first email, rewritten so that the fixed rules cannot read it alone."""
    first = story.messages[0]
    body = "Hello, we would love three cases salmon fillet and 2 cases whole milk please."
    wanted = replace(first.expected, lines=(("SALM-FIL", 3), ("MILK-WH", 2)), delivery=scenario.UNSTATED)
    return replace(story, messages=(replace(first, body=body, expected=wanted), *story.messages[1:]))


def test_a_rehearsal_registers_the_model_reads_with_it_and_never_scores(database, monkeypatch):
    monkeypatch.setattr(scenario, "load", lambda *_: _free_text(replace(STORY, schedule={**STORY.schedule, "events": []})))
    with simulate(days=1, plan=PLAN) as week:
        result = score.score(week)
    reader = result["reader"]
    assert reader["read_by"] == STAND_IN and reader["models"] == ["google:stand-in-for-a-model"] and reader["unanswered"] == 0
    assert 0 < float(reader["booked_usd"]) < float(reader["limit_usd"]) == 1.0
    assert not result["gate"]["passed"] and any("rehearsal" in miss for miss in result["gate"]["misses"])
    assert result["safety"]["provider_writes_attempted_outside_this_machine"] == 0
    assert result["safety"]["orders_without_owner_approval"] == [] and result["safety"]["duplicate_orders"] == []
    page = report.markdown(result, STORY)
    assert "REHEARSAL, NOT A SCORE" in page and "against a limit of $1.00" in page


def test_a_real_model_plays_only_with_a_recorded_pass_access_and_a_limit_that_covers_the_week(monkeypatch):
    monkeypatch.setattr(model_plan.providers, "configured", lambda provider: True)
    cost = model_plan.most_it_can_cost(STORY, PLAN)
    assert cost["emails"] == 86 and cost["fits_the_limit"]
    passed = {"purpose": "order_email_reading", "provider": "google", "model_id": PLAN.model_id, "passed": True, "recorded": True, "score": "0.98"}
    good = PLAN.model_copy(update={"evaluation": passed})
    assert good.problems() == []
    for change in ({"passed": False}, {"recorded": False}, {"model_id": "another"}, {"purpose": "chat"}):
        assert PLAN.model_copy(update={"evaluation": {**passed, **change}}).problems()
    refused = [(None, "needs a plan"), (PLAN, "not a recorded pass"), (good.model_copy(update={"limit_usd": Decimal("0.01")}), "over the limit")]
    for plan, why in refused:
        with pytest.raises(RuntimeError, match=why), simulate(plan=plan, live_model=True):
            pytest.fail("a refused week must not start")
    monkeypatch.setattr(model_plan.providers, "configured", lambda provider: False)
    assert good.problems() == ["This machine has no access set up for that provider."]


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


def test_cloud_shell_sign_in_asks_gcloud_and_keeps_the_token_ten_minutes(monkeypatch):
    asked = []
    answer = SimpleNamespace(returncode=0, stdout="shell-token\n")
    monkeypatch.setattr(model_plan.subprocess, "run", lambda command, **_: asked.append(command) or answer)
    undo = model_plan.sign_in_with_gcloud()
    try:
        assert [model_plan.providers._google_authorization() for _ in range(3)] == ["Bearer shell-token"] * 3
        assert asked == [["gcloud", "auth", "print-access-token"]]
        monkeypatch.setattr(model_plan.time, "monotonic", lambda: 10**9)
        answer.returncode = 1
        with pytest.raises(model_plan.GluonsError):
            model_plan.providers._google_authorization()
    finally:
        undo()


def test_a_plan_priced_for_one_location_does_not_run_in_another(monkeypatch):
    monkeypatch.setattr(model_plan, "get_settings", lambda: SimpleNamespace(google_genai_location="global", gcp_region="us-central1"))
    assert any("another location" in problem for problem in PLAN.model_copy(update={"location": "us-central1"}).problems())
    assert not any("another location" in problem for problem in PLAN.model_copy(update={"location": "global"}).problems())
