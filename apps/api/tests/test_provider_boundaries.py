"""Gluons names some tools it cannot act on. None of them may ever look connectable."""
from __future__ import annotations

from dataclasses import replace

import pytest

from gluons import provider_webhooks
from gluons.actions import _CONNECTORS
from gluons.config import get_settings
from gluons.connections import keyed, service
from gluons.core import GluonsError
from gluons.providers import accounts, catalog
from gluons.setup_guidance import SETUP_AREA_PROVIDERS

NAMED_ONLY = [info.id for info in catalog.PROVIDERS.values() if info.kind in ("recommendation_only", "bridge")]


def test_the_named_only_tools_are_the_ones_the_plan_lists():
    assert set(NAMED_ONLY) == {"lemon_squeezy", "skool_manual_bridge", "resend", "twilio_sms", "slack", "telegram", "notion",
                               "google_drive", "recharge", "zendesk", "local_courier"}


@pytest.mark.parametrize("provider", NAMED_ONLY)
def test_a_tool_gluons_cannot_act_on_is_never_connectable(world, provider, monkeypatch):
    # Even a deployment that lists it by mistake must not open it.
    monkeypatch.setattr(get_settings(), "keyed_providers", provider)
    view = catalog.get(provider).view()
    assert not view["connector_available"] and not view["simulator_available"] and not view["live_connection"]
    assert keyed.get(provider) is None and not any(name == provider for name, _ in _CONNECTORS)
    if catalog.get(provider).kind == "recommendation_only":
        assert all(provider not in offered for offered in SETUP_AREA_PROVIDERS.values())
    owner = replace(world.owner, session_id="owner-browser")
    with pytest.raises(GluonsError) as no_simulator:
        accounts.connect_simulator(owner, provider)
    assert no_simulator.value.code == "PROVIDER_UNSUPPORTED"
    with pytest.raises(GluonsError) as no_account:
        service.begin_session(owner, provider, capabilities=[])
    assert no_account.value.code == "PROVIDER_UNSUPPORTED"
    with pytest.raises(GluonsError):
        provider_webhooks.create_endpoint(owner, provider, connection_id="con_none")
    assert service.list_connections(owner) == []


def test_no_provider_with_a_key_is_switched_on_by_default():
    assert get_settings().__class__.model_fields["keyed_providers"].default == ""
    assert all(not keyed.enabled(name) for name in keyed.KEYED)


def test_every_connector_can_be_rehearsed_on_a_simulator():
    for info in catalog.PROVIDERS.values():
        if info.kind in ("connector", "simulator_only"):
            assert info.view()["simulator_available"], info.id
