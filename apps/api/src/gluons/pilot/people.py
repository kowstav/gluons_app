"""The simulated owner. Every decision goes through the functions a signed-in person's click reaches.

The owner compares what Gluons shows with the answer sheet, so this person never misses a mistake.
Real owners do. The run therefore counts wrong drafts offered and says nothing about ones let through.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select

from gluons import approvals, tasks
from gluons.authz import Principal
from gluons.db.models import Approval, ChannelMessage, Incident, Notification, Run
from gluons.db.session import tenant_tx
from gluons.pilot.scenario import UNSTATED, Message, Scenario

MAX_CORRECTIONS = 2


@dataclass(frozen=True)
class Deed:
    """One thing a simulated person did, for counting work. `kind` names an assumed duration."""

    at: datetime
    kind: str
    message_id: str | None
    note: str = ""


def matches(payload: dict[str, Any], message: Message, scenario: Scenario) -> list[str]:
    """What an attentive owner would object to in a proposed order. Empty means nothing."""
    expected = message.expected
    wrong = []
    name = scenario.business["customers"][message.customer]["name"] if message.customer else None
    if payload.get("customer") != name:
        wrong.append("customer")
    if payload.get("currency") != scenario.business["currency"]:
        wrong.append("currency")
    proposed = sorted((item["sku"], item["quantity"]) for item in payload.get("items", []))
    if proposed != sorted(expected.lines):
        wrong.append("goods or amounts")
    if any(item["unit_price_minor"] != scenario.prices.get(item["sku"]) for item in payload.get("items", [])):
        wrong.append("price")
    shown = payload.get("delivery_date")
    if shown and expected.delivery != UNSTATED and shown != expected.delivery:
        wrong.append("delivery day")
    return wrong


@dataclass
class Owner:
    principal: Principal
    scenario: Scenario
    message_for: Callable[[str], Message | None]
    deeds: list[Deed] = field(default_factory=list)
    _entered: set[str] = field(default_factory=set)

    @property
    def tenant_id(self) -> str:
        return self.principal.tenant_id

    def note(self, at: datetime, kind: str, message_id: str | None, note: str = "") -> None:
        self.deeds.append(Deed(at, kind, message_id, note))

    def look(self, now: Callable[[], datetime]) -> None:
        self._decide_approvals(now)
        self._read_held_mail(now)
        self._handle_stopped_work(now)

    def _decide_approvals(self, now: Callable[[], datetime]) -> None:
        with tenant_tx(self.tenant_id) as session:
            waiting = session.execute(select(Approval, Run.source_event_id).join(Run, Run.id == Approval.run_id)
                                      .where(Approval.status == "pending").order_by(Approval.created_at)).all()
        for approval, source_event_id in waiting:
            message = self.message_for(source_event_id)
            if message is None:
                raise RuntimeError(f"No simulated email explains {source_event_id}.")
            if approval.kind == "review":
                self._answer_review(approval, message, now)
            else:
                self._answer_order(approval, message, now)

    def _answer_order(self, approval: Approval, message: Message, now: Callable[[], datetime]) -> None:
        wrong = matches(approval.records_after_preview, message, self.scenario) if message.expected.lines else ["no order was expected"]
        self._decide(approval.id, "deny" if wrong else "approve", reason=f"Simulated owner: {', '.join(wrong) or 'matches the email'}")
        self.note(now(), "dismiss_an_exception" if wrong else "approve_an_order", message.id, ", ".join(wrong))

    def _answer_review(self, approval: Approval, message: Message, now: Callable[[], datetime]) -> None:
        expected = message.expected
        with tenant_tx(self.tenant_id) as session:
            earlier = len(session.scalars(select(Approval.id).where(
                Approval.run_id == approval.run_id, Approval.kind == "review", Approval.id != approval.id)).all())
        if expected.lines and expected.owner != "reject" and approval.node_id == "review" and earlier < MAX_CORRECTIONS:
            corrected = [{"item_text": sku, "quantity": quantity, "unit": None} for sku, quantity in expected.lines]
            resolution: dict[str, Any] = {"lines": corrected}
            if expected.delivery != UNSTATED:
                resolution["delivery_date"] = expected.delivery
            self._decide(approval.id, "approve", reason="Simulated owner corrected the order", resolution=resolution)
            self.note(now(), "correct_an_exception", message.id)
            return
        self._decide(approval.id, "deny", reason="Simulated owner: not an order to enter")
        self.note(now(), "dismiss_an_exception", message.id)
        if expected.lines and expected.owner != "reject":
            self.by_hand(now(), message.id, "a review could not be corrected in Gluons")

    def _decide(self, approval_id: str, decision: str, *, reason: str, resolution: dict | None = None) -> None:
        with tenant_tx(self.tenant_id, self.principal.user_id) as session:
            approvals.decide(session, self.principal, approval_id, decision, reason=reason, resolution=resolution)

    def _read_held_mail(self, now: Callable[[], datetime]) -> None:
        with tenant_tx(self.tenant_id) as session:
            held = session.execute(select(ChannelMessage.external_message_id, Notification.id).join(
                Notification, Notification.resource_id == ChannelMessage.id).where(
                ChannelMessage.status == "needs_review", Notification.acknowledged_at.is_(None))).all()
        for external_id, notification_id in held:
            message = self.message_for(external_id)
            tasks.acknowledge_notification(self.principal, notification_id)
            self.note(now(), "read_a_held_attachment", message.id if message else None)

    def _handle_stopped_work(self, now: Callable[[], datetime]) -> None:
        from gluons.pilot import recovery

        with tenant_tx(self.tenant_id) as session:
            incidents = session.execute(select(Incident, Run.source_event_id, Run.status).outerjoin(Run, Run.id == Incident.run_id)
                                        .where(Incident.status == "open").order_by(Incident.created_at)).all()
        for incident, source_event_id, run_status in incidents:
            message = self.message_for(source_event_id) if source_event_id else None
            recovery.handle(self, incident, message, run_status, now)

    def by_hand(self, at: datetime, message_id: str, why: str) -> None:
        """Once for each order, however many incidents it left behind."""
        if message_id not in self._entered:
            self._entered.add(message_id)
            self.note(at, "enter_an_order_by_hand", message_id, why)
