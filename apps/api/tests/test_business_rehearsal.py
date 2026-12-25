"""One seven-business-day release rehearsal through Gluons and its private test providers."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

import pytest
from sqlalchemy import select

from gluons import approvals, events, tasks
from gluons.authz import Role
from gluons.config import get_settings
from gluons.core import GluonsError
from gluons.db.models import ActionReceipt, Approval, Notification, OutboxEvent, RunEvent
from gluons.db.session import tenant_tx
from gluons.runtime import engine, lifecycle, worker
from helpers import World, add_member, make_user, order_event
from test_order_vertical import pending_approval, run_row
from test_security_hardening import mail_for


def _shadow(skill, world):
    automation = lifecycle.create(world.owner, skill_id=skill)
    lifecycle.start_trial(world.owner, automation["id"], "shadow", automation["version"])
    return automation["id"]


def _submit(world, task, skill, event_id, facts):
    return lifecycle.submit_event(
        world.tenant_id, task, source="manual", source_event_id=event_id,
        actor=world.owner, trial_skill_id=skill,
        payload={"facts": facts, "source_evidence": [f"fixture:{event_id}"]},
    )["run_id"]


def _dispatch_facts(day, event_id, required_skill):
    problem = {
        "service_date": day.date().isoformat(),
        "travel_minutes": [[0, 20], [25, 0]],
        "technicians": [
            {"id": "fixture-dispatcher-a", "skills": ["ventilation"], "service_areas": ["north"],
             "shift_start": 540, "shift_end": 1020, "start_location": 0, "end_location": 0},
        ],
        "jobs": [
            {"id": event_id, "location": 1, "duration_minutes": 45, "window_start": 600, "window_end": 700,
             "required_skills": [required_skill], "service_area": "north"},
        ],
    }
    return {"dispatch_problem": problem}


def _settlement_facts(event_id, captured, fee, variance):
    invoice = {"id": f"{event_id}-invoice", "entity": "Indigo Lesson Studio", "currency": "INR",
               "amount_minor": captured - fee}
    ledger_entry = {"id": f"{event_id}-credit", "invoice_id": invoice["id"], "entity": invoice["entity"],
                    "currency": invoice["currency"], "amount_minor": invoice["amount_minor"] + variance}
    return {"transactions": [ledger_entry], "invoices": [invoice]}


def _quote_facts(day, event_id, valid):
    return {
        "requested_part_number": "KIT-30",
        "quote_review_rules": {"quantity": 30, "currency": "INR", "review_at": day.isoformat(),
                               "max_landed_cost_minor": 320000, "max_lead_time_days": 7},
        "quotes": [
            {"supplier": "Fictional Northline Workshop Supplier", "part_number": "KIT-30", "quantity": 30,
             "unit_cost_minor": 9200, "shipping_minor": 24000, "currency": "INR", "lead_time_days": 5,
             "source_ref": f"fixture:{event_id}", "expires_at": (day + timedelta(days=1 if valid else -1)).isoformat()},
        ],
    }


def _draft(world, run_id):
    run = run_row(world, run_id)
    assert run.status == "completed", (run.status, run.error)
    draft = run.outcome["draft"]
    assert draft["external_actions_performed"] == 0 and not draft["verified_external_outcome"]
    return draft


def test_four_fictional_businesses_rehearse_a_week(erp, sandbox_erp, monkeypatch, record_property):
    started = monotonic()
    scene_path = Path(__file__).with_name("fixtures") / "business-week.json"
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    harbor, fieldstone, indigo, northline = (World.create(name) for name in scene["businesses"])
    harbor.connect_erp(sandbox_erp)
    order_task = harbor.supervised_automation()["id"]
    dispatch_task = _shadow("home_service_dispatch", fieldstone)
    settlement_task = _shadow("bookkeeping_reconciliation", indigo)
    sourcing_task = _shadow("hardware_procurement", northline)
    dispatcher_id, dispatcher_email = make_user(name="Fictional Fieldstone Dispatcher")
    add_member(fieldstone.tenant_id, dispatcher_id, "operator")
    monkeypatch.setattr(get_settings(), "mail_allowed_recipients", f"{dispatcher_email},{fieldstone.email}")
    monkeypatch.setattr(get_settings(), "pubsub_events_topic", None)

    counters = Counter()
    expected_erp = set()
    all_run_ids = set()
    for day_row in scene["days"]:
        day = datetime.fromisoformat(day_row["opens_at"])
        clock = day + timedelta(hours=10)
        monkeypatch.setattr(events, "utcnow", lambda stamp=clock: stamp)
        label = day.date().isoformat()
        running = {}
        for quantity in day_row["approved_case_quantities"]:
            event_id = f"{label}-order-{quantity}"
            order = order_event(harbor, order_task, event_id, f"{quantity} cases FISH-1")
            assert not order["duplicate"]
            repeated = order_event(harbor, order_task, event_id, f"{quantity} cases FISH-1")
            assert repeated == {"duplicate": True, "run_id": order["run_id"]}
            running[order["run_id"]] = quantity
            counters["duplicate_deliveries"] += 1
        unknown = order_event(harbor, order_task, f"{label}-unknown", f"1 bag X-{label}")["run_id"]
        staffed = f"{label}-staffed"
        unstaffed = f"{label}-unstaffed"
        slot = _submit(fieldstone, dispatch_task, "home_service_dispatch", staffed, _dispatch_facts(day, staffed, "ventilation"))
        exception = _submit(fieldstone, dispatch_task, "home_service_dispatch", unstaffed,
                            _dispatch_facts(day, unstaffed, "electrical"))
        settlement_ref = f"{label}-settlement"
        variance = day_row["settlement_variance_minor"]
        settlement = _submit(indigo, settlement_task, "bookkeeping_reconciliation", settlement_ref,
                             _settlement_facts(settlement_ref, 143000, 4300, variance))
        quote = _submit(northline, sourcing_task, "hardware_procurement", f"{label}-quote",
                        _quote_facts(day, f"{label}-quote", day_row["quote_valid"]))

        day_run_ids = {*running, unknown, slot, exception, settlement, quote}
        assert len(day_run_ids) == len(running) + 5 and all_run_ids.isdisjoint(day_run_ids)
        all_run_ids.update(day_run_ids)
        worker.drain()
        assert len(erp.orders()) == len(expected_erp), "nothing writes before owner approval"
        with pytest.raises(GluonsError) as cross_business:
            tasks.get_run(northline.owner, next(iter(running)))
        assert cross_business.value.code == "NOT_FOUND"
        counters["unauthorized_attempts_blocked"] += 1

        unknown_review = pending_approval(harbor, unknown)
        assert unknown_review.kind == "review"
        with tenant_tx(harbor.tenant_id, harbor.user_id) as db:
            approvals.decide(db, harbor.owner, unknown_review.id, "deny")
            for run_id in running:
                approval = db.scalar(select(Approval).where(Approval.run_id == run_id, Approval.status == "pending"))
                assert approval.action == "erp.order.create"
                approvals.decide(db, harbor.owner, approval.id, "approve")
        if day_row.get("lose_write_response"):
            erp.fault(drop_response_next=True)
        worker.drain()
        if day_row.get("lose_write_response"):
            # The retry is due 2.5 s later, so a slow drain may already have recovered it by lookup.
            # Find the affected run by its recorded retry instead of by its current status.
            with tenant_tx(harbor.tenant_id) as db:
                retried = set(db.scalars(select(RunEvent.run_id).where(
                    RunEvent.run_id.in_(list(running)), RunEvent.event_type == "step.retry_scheduled")))
            assert len(retried) == 1
            lost = next(iter(retried))
            if run_row(harbor, lost).status == "retrying":
                engine.advance(harbor.tenant_id, lost, "rehearsal-replacement-worker")
            counters["provider_retries"] += 1
        assert run_row(harbor, unknown).outcome["outcome"] == "escalated_to_human"
        observed = {row["name"]: row for row in erp.orders()}
        with tenant_tx(harbor.tenant_id) as db:
            for run_id, quantity in running.items():
                receipt = db.scalar(select(ActionReceipt).where(ActionReceipt.run_id == run_id, ActionReceipt.action == "erp.order.create"))
                assert receipt.verified and receipt.environment == "simulator" and receipt.approval_id
                provider_id = receipt.provider_object_id
                document = observed[provider_id]
                assert document["docstatus"] == 0 and document["currency"] == "USD"
                assert [(item["item_code"], item["qty"], item["rate"]) for item in document["items"]] == [("FISH-1", quantity, 89)]
                assert provider_id not in expected_erp
                expected_erp.add(provider_id)
        assert set(observed) == expected_erp
        assert len(erp.orders()) == len(expected_erp)
        counters["verified_provider_drafts"] += len(running)
        counters["routed_exceptions"] += 1

        assignment = _draft(fieldstone, slot)["calculations"]
        unavailable = _draft(fieldstone, exception)
        assert assignment["constraint_verified"] and not assignment["provider_verified"]
        assert [row["job_id"] for row in assignment["assignments"]] == [staffed]
        assert unavailable["calculations"]["unassigned_job_ids"] == [unstaffed] and unavailable["status"] == "needs_review"
        counters["validated_internal_results"] += 1

        # The fictional dispatch system emits a single case from its own run reference.
        # The inbox, clock-based delivery, fallback and acknowledgements use Gluons.
        next_shift = datetime.fromisoformat(day_row["next_opens_at"])
        title = f"Fieldstone has no qualified technician for {unstaffed}"
        with tenant_tx(fieldstone.tenant_id) as db:
            events.notify(db, fieldstone.tenant_id, severity="action", kind="unassigned_job", title=title,
                          resource_type="run", resource_id=exception, link=f"/runs/{exception}",
                          recipient_role=Role.OPERATOR, deliver_after=next_shift,
                          escalate_after=next_shift + timedelta(minutes=30))
            db.flush()
            notification_id = db.scalar(select(Notification.id).where(Notification.resource_id == exception))
        events.deliver_urgent()
        assert not any(message["subject"] == f"Gluons: {title}" for message in mail_for(dispatcher_email))
        monkeypatch.setattr(events, "utcnow", lambda stamp=next_shift: stamp)
        events.deliver_urgent()
        assert sum(message["subject"] == f"Gluons: {title}" for message in mail_for(dispatcher_email)) == 1
        tasks.acknowledge_notification(fieldstone.owner, notification_id)
        counters["routed_exceptions"] += 1

        ledger = _draft(indigo, settlement)["calculations"]
        assert ledger["posted_entries"] == 0
        assert ledger["unresolved_transaction_ids"] == ([f"{settlement_ref}-credit"] if variance else [])
        assert len(ledger["proposed_matches"]) == (0 if variance else 1)
        source = _draft(northline, quote)["calculations"]["quote_comparison"][0]
        assert source["eligible_for_review"] is day_row["quote_valid"]
        assert source["landed_cost_minor"] == 300000 and not source["purchase_authorized"]
        counters["routed_exceptions"] += int(bool(variance)) + int(not day_row["quote_valid"])
        counters["validated_internal_results"] += int(not variance) + int(day_row["quote_valid"])
        worker.HANDLERS["outbox.publish"](None, "rehearsal-outbox-worker")

    expected = len(all_run_ids)
    scored = counters["verified_provider_drafts"] + counters["validated_internal_results"] + counters["routed_exceptions"]
    assert len(scene["days"]) == 7 and expected >= 50 and scored == expected
    assert counters["provider_retries"] == 1
    for business in (harbor, fieldstone, indigo, northline):
        with tenant_tx(business.tenant_id) as db:
            assert not db.scalars(select(OutboxEvent.id).where(OutboxEvent.published_at.is_(None))).all()
    for business in (fieldstone, indigo, northline):
        with tenant_tx(business.tenant_id) as db:
            assert not db.scalars(select(ActionReceipt.id)).all()
    record_property("rehearsal_version", scene["version"])
    record_property("rehearsal_business_days", len(scene["days"]))
    record_property("rehearsal_unique_events", expected)
    record_property("rehearsal_scenario_seconds", round(monotonic() - started, 2))
    record_property("rehearsal_cloud_spend_inr", 0)
    for metric, value in sorted(counters.items()):
        record_property(f"rehearsal_{metric}", value)
