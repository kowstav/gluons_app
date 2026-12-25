"""Klaviyo profile updates and email unsubscribes through the real gateway and the offline simulator.

Simulator evidence only: no Klaviyo account, key or network call is involved. The simulator answers
Klaviyo's documented profile import, get profile and bulk unsubscribe paths for revision 2026-10-15,
so these tests prove connector, gateway and readback behaviour, not that Klaviyo changed anything.
"""
from __future__ import annotations

from dataclasses import replace

import pytest
from pydantic import ValidationError

from gluons import gateway
from gluons.connectors import klaviyo
from gluons.providers import simulator
from provider_flow import approve_and_run, automation, connect, posted, receipt_environment, request

ACTIONS = [klaviyo.UPSERT_PROFILE, klaviyo.UNSUBSCRIBE]


def _setup(world) -> tuple[str, str]:
    connection_id = connect(world, "klaviyo")
    return connection_id, automation(world, ACTIONS, [connection_id])


def _profile(world, profile_id: str) -> dict:
    return simulator.state("klaviyo", world.tenant_id).objects[f"prf:{profile_id}"]["attributes"]


def _marketing(world, profile_id: str) -> dict:
    return _profile(world, profile_id)["subscriptions"]["email"]["marketing"]


def test_a_profile_is_created_then_updated_by_email_without_touching_consent(world):
    connection_id, automation_id = _setup(world)
    created = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UPSERT_PROFILE, {
        "email": "Asha@Example.test", "first_name": "Asha", "properties": {"Favourite blend": "Monsoon", "Orders": 2}}, "create"))
    assert created.verified and created.status == "success", created.reasons
    assert receipt_environment(world, created.receipt_id) == "simulator"
    assert "example.test" not in str(created.receipt).lower() and created.receipt["changes_consent"] is False
    updated = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UPSERT_PROFILE, {
        "email": "asha@example.test", "last_name": "Rao", "external_id": "cust-42"}, "update"))
    assert updated.verified and updated.provider_object_id == created.provider_object_id
    profile = _profile(world, created.provider_object_id)
    assert (profile["first_name"], profile["last_name"], profile["external_id"]) == ("Asha", "Rao", "cust-42")
    assert profile["properties"] == {"Favourite blend": "Monsoon", "Orders": 2}
    assert _marketing(world, created.provider_object_id)["consent"] == "NEVER_SUBSCRIBED"


def test_consent_shaped_fields_are_refused_before_anything_is_sent():
    with pytest.raises(ValidationError):
        klaviyo.ProfileUpsert(email="a@example.test", properties={"Accepts Marketing": True})
    with pytest.raises(ValidationError):
        klaviyo.ProfileUpsert(email="a@example.test", properties={"newsletter_opt_in": "yes"})
    with pytest.raises(ValidationError):
        klaviyo.ProfileUpsert(email="a@example.test", subscriptions={"email": {"marketing": {"consent": "SUBSCRIBED"}}})


def test_an_external_id_owned_by_another_profile_fails_without_merging(world):
    connection_id, automation_id = _setup(world)
    first = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UPSERT_PROFILE,
                                           {"email": "one@example.test", "external_id": "cust-1"}, "one"))
    assert first.verified
    klaviyo.seed_profile(world.tenant_id, "two@example.test")
    clash = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UPSERT_PROFILE,
                                           {"email": "two@example.test", "external_id": "cust-1"}, "two"))
    assert clash.status == "failed" and not clash.verified


def test_a_lost_profile_response_is_sent_again_and_lands_on_the_same_profile(world):
    connection_id, automation_id = _setup(world)
    action = request(world, automation_id, connection_id, klaviyo.UPSERT_PROFILE,
                     {"email": "asha@example.test", "first_name": "Asha"}, "lost")
    simulator.inject_fault("klaviyo", world.tenant_id, "POST", r"/api/profile-import", 0)
    assert approve_and_run(world, action).status == "retry"
    again = gateway.execute(action)
    assert again.verified, again.reasons
    profiles = [key for key in simulator.state("klaviyo", world.tenant_id).objects if key.startswith("prf:")]
    assert len(profiles) == 1 and len(posted("klaviyo", world.tenant_id, "/api/profile-import")) == 2


def test_an_unsubscribe_waits_for_klaviyo_then_reads_back_unsubscribed(world):
    connection_id, automation_id = _setup(world)
    profile_id = klaviyo.seed_profile(world.tenant_id, "asha@example.test")
    action = request(world, automation_id, connection_id, klaviyo.UNSUBSCRIBE,
                     {"profile_id": profile_id, "email": "asha@example.test"}, "unsubscribe")
    pending = approve_and_run(world, action)
    assert pending.status == "retry" and "VERIFICATION_PENDING" in pending.reasons
    assert _marketing(world, profile_id)["consent"] == "SUBSCRIBED"
    assert klaviyo.process_jobs(world.tenant_id) == 1
    done = gateway.execute(action)
    assert done.verified and done.status == "success", done.reasons
    assert done.receipt["sent"] is True and _marketing(world, profile_id)["can_receive_email_marketing"] is False
    [job] = posted("klaviyo", world.tenant_id, "/api/profile-subscription-bulk-delete-jobs")
    assert "example.test" not in str(simulator.state("klaviyo", world.tenant_id).requests)


def test_an_already_unsubscribed_profile_needs_no_request(world):
    connection_id, automation_id = _setup(world)
    profile_id = klaviyo.seed_profile(world.tenant_id, "gone@example.test", consent="UNSUBSCRIBED")
    result = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UNSUBSCRIBE,
                                            {"profile_id": profile_id, "email": "gone@example.test"}, "noop"))
    assert result.verified and result.receipt == {"sent": False, "already_unsubscribed": True}
    assert posted("klaviyo", world.tenant_id, "/api/profile-subscription-bulk-delete-jobs") == []


def test_an_email_that_does_not_belong_to_the_profile_is_refused(world):
    connection_id, automation_id = _setup(world)
    profile_id = klaviyo.seed_profile(world.tenant_id, "asha@example.test")
    wrong = approve_and_run(world, request(world, automation_id, connection_id, klaviyo.UNSUBSCRIBE,
                                           {"profile_id": profile_id, "email": "ravi@example.test"}, "wrong"))
    assert wrong.status == "failed" and "email_does_not_match_profile" in wrong.warnings[0]
    assert posted("klaviyo", world.tenant_id, "/api/profile-subscription-bulk-delete-jobs") == []


def test_shadow_previews_the_unsubscribe_and_sends_nothing(world):
    connection_id, automation_id = _setup(world)
    profile_id = klaviyo.seed_profile(world.tenant_id, "asha@example.test")
    preview = gateway.execute(replace(request(world, automation_id, connection_id, klaviyo.UNSUBSCRIBE,
                                              {"profile_id": profile_id, "email": "asha@example.test"}, "shadow"), mode="shadow"))
    assert preview.status == "preview" and preview.preview["profile"]["consent"] == "SUBSCRIBED"
    assert posted("klaviyo", world.tenant_id, "/") == []
