"""The simulated week's expected results are complete, consistent and unchanged since they were written.

Nothing here runs Gluons on the mail. It checks the answer sheet, not the answers.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from gluons.pilot import scenario

DOC = Path(__file__).resolve().parents[3] / "docs" / "evidence" / "simulated-pilot" / "EXPECTED.md"


@pytest.fixture(scope="module")
def week():
    return scenario.load()


def test_the_answer_sheet_is_the_one_the_document_froze(week):
    assert week.digest in DOC.read_text(encoding="utf-8"), (
        "The expected results changed. Never edit them to fit a run: list the change under Amendments with its reason."
    )


def test_the_week_is_large_enough_and_covers_seven_days(week):
    events = [m for m in week.messages if m.expected.outcome != "nothing"]
    assert len(events) == 89
    assert Counter(m.expected.outcome for m in week.messages) == {"draft": 60, "review": 26, "held": 3, "nothing": 3}
    assert {m.arrives.date() for m in events} == {date(2027, 2, 1) + timedelta(days=n) for n in range(7)}


def test_every_message_has_one_complete_expected_result(week):
    assert len({m.id for m in week.messages}) == len(week.messages)
    for m in week.messages:
        expected = m.expected
        assert expected.outcome in scenario.OUTCOMES, m.id
        assert m.arrives >= m.sent, m.id
        if expected.outcome == "draft":
            assert m.customer and expected.lines and expected.delivery, m.id
        elif expected.outcome == "review":
            assert expected.owner in ("correct", "reject") and expected.problem and m.why, m.id
            assert bool(expected.lines) == (expected.owner == "correct"), m.id
        else:
            assert m.why and not expected.lines, m.id
        assert all(sku in week.prices for sku, _ in expected.lines), m.id
        if expected.delivery and expected.delivery != scenario.UNSTATED:
            wait = (date.fromisoformat(expected.delivery) - m.sent.date()).days
            assert 0 <= wait <= 7, m.id


def test_a_drafted_order_never_asks_for_more_than_the_stock(week):
    stock = {item["sku"]: item["stock"] for item in week.business["catalog"]}
    for m in week.messages:
        assert all(quantity <= stock[sku] for sku, quantity in m.expected.lines), m.id


def test_everything_is_labelled_and_no_address_can_reach_anyone(week):
    business = week.business
    people = [business["name"], business["owner"]["name"], business["operator"]["name"], *(c["name"] for c in business["customers"].values())]
    assert business["label"] == "simulated" and all(name.endswith("(simulated)") for name in people)
    addresses = [business["mailbox"], business["owner"]["email"], business["operator"]["email"], *(m.sender for m in week.messages)]
    assert all(address.endswith(".example") for address in addresses)


def test_incidents_fall_inside_the_week_in_order(week):
    times = [week.at(row["at"]) for row in week.schedule["events"]]
    assert times == sorted(times)
    assert week.at(week.schedule["week"]["starts"]) < times[0] and times[-1] < week.at(week.schedule["week"]["ends"])
