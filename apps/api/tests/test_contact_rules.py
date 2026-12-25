"""Nobody who asked to be left alone gets a message, whatever was approved. Simulators and doubles only."""
from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from gluons import contact_rules
from gluons.actions import ConnectorContext, ProviderError
from gluons.api.app import create_app
from gluons.connectors import beehiiv, ghost
from gluons.connectors.gmail import GmailSendConnector, SendEmail
from gluons.connectors.shopify import SupplierInquiry, SupplierInquiryConnector
from gluons.core import GluonsError
from gluons.db.models import AuditEvent, Customer
from gluons.db.session import tenant_tx
from helpers import World
from provider_failures import BY_ACTION, ready
from provider_flow import approve_and_run


def _no_network() -> None:
    raise AssertionError("an opted-out person must be stopped before any request")


def _context(world) -> ConnectorContext:
    return ConnectorContext(tenant_id=world.tenant_id, connection_id="con_x", provider="gmail", environment="sandbox", external_account_id="x",
                            metadata={"account_email": "owner@studio.example.com"}, credentials=_no_network)


@pytest.mark.parametrize("address", ["orders@harbor-bistro.com", "New.Person@Example.com"])
def test_an_opted_out_address_gets_no_email_of_any_kind(world, address):
    contact_rules.opt_out(world.owner, address, reason="Asked by reply")
    for connector, message in ((GmailSendConnector(), SendEmail(to=address, subject="Hi", body="Hi")),
                               (SupplierInquiryConnector(), SupplierInquiry(to=address, subject="Hi", body="Hi", represented_entity="Studio"))):
        with pytest.raises(ProviderError, match="asked not to be contacted") as stop:
            connector.execute(_context(world), message, "key")
        assert stop.value.kind == "permanent"
    contact_rules.assert_may_contact(World.create().tenant_id, address)  # Another business keeps its own list.


def test_opting_out_is_easy_and_undoing_it_needs_the_owner(world):
    contact_rules.opt_out(world.owner, "+1 (555) 010-0100", reason="Said stop on the phone")
    with pytest.raises(ProviderError):
        contact_rules.assert_may_contact(world.tenant_id, "+15550100100")
    with pytest.raises(GluonsError):
        contact_rules.lift_opt_out(replace(world.owner, kind="assistant"), "+15550100100", permission_note="They called back")
    assert contact_rules.lift_opt_out(world.owner, "+15550100100", permission_note="They called back on Monday")["records"] == 1
    contact_rules.assert_may_contact(world.tenant_id, "+15550100100")
    with tenant_tx(world.tenant_id) as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.event_type.like("contact.%")).order_by(AuditEvent.seq)).all()
        assert [event.event_type for event in events] == ["contact.opted_out", "contact.opt_out_lifted"]
        assert "555" not in str([event.data for event in events])
        assert db.scalar(select(Customer).where(Customer.source == "opt_out")).opted_in_channels == []


def test_a_newsletter_waits_until_the_audience_matches_the_opt_outs(world):
    kit, payload = ready(world, BY_ACTION[beehiiv.PUBLISH])
    contact_rules.opt_out(world.owner, "asha@example.test", reason="Asked by reply")
    beehiiv.seed_subscriber(world.tenant_id, payload["publication_id"], "asha@example.test")
    stopped = approve_and_run(world, kit.request(payload, "first"))
    assert stopped.status == "failed" and "still in this audience" in stopped.warnings[0] and kit.writes() == 0
    beehiiv.seed_subscriber(world.tenant_id, payload["publication_id"], "asha@example.test", status="inactive")
    # The refusal is final for that attempt. The owner decides again after fixing the list.
    sent = approve_and_run(world, kit.request({**payload, "scheduled_at": "2030-01-01T09:00:00Z"}, "second"))
    assert sent.verified and kit.writes() == 1


@pytest.mark.parametrize("emailed", [True, False])
def test_ghost_checks_its_members_only_when_it_sends_email(world, emailed):
    kit, payload = ready(world, BY_ACTION[ghost.PUBLISH])
    ghost.seed_newsletter(world.tenant_id)
    for number in range(130):
        ghost.seed_member(world.tenant_id, f"reader{number}@example.test")
    ghost.seed_member(world.tenant_id, "asha@example.test")
    contact_rules.opt_out(world.owner, "asha@example.test", reason="Asked by reply")
    extra = {"send_email": True, "newsletter_slug": "default-newsletter"} if emailed else {}
    result = approve_and_run(world, kit.request({**payload, **extra}))
    assert result.verified is not emailed and kit.writes() == (0 if emailed else 1)


def test_an_address_must_be_one_address(world):
    for wrong in ("a@b.example, c@d.example", "555-0100", ""):
        with pytest.raises(GluonsError):
            contact_rules.opt_out(world.owner, wrong, reason="x")
    assert TestClient(create_app()).post("/v1/contacts/opt-outs", json={"address": "a@b.example", "reason": "stop"}).status_code in (401, 403)
