"""The local demo opens a labelled fictional business with one click, and never runs hosted."""
from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from gluons.api.app import create_app
from gluons.config import Settings, get_settings, validate_for_environment


@pytest.fixture
def demo_on(monkeypatch, database):
    monkeypatch.setenv("GLUONS_DEMO_MODE", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_demo_is_off_unless_the_runner_turns_it_on(database):
    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/v1/demo").json()["enabled"] is False
    assert client.post("/v1/demo/sign-in").status_code == 404


def test_hosted_environments_refuse_demo_mode():
    with pytest.raises(RuntimeError, match="GLUONS_DEMO_MODE"):
        validate_for_environment(Settings(env="production", demo_mode=True))


def test_public_demo_still_needs_its_own_keys_and_https():
    with pytest.raises(RuntimeError) as refused:
        validate_for_environment(Settings(env="demo", demo_mode=True))
    assert "GLUONS_SIGNING_KEY_B64" in str(refused.value) and "must be https" in str(refused.value)
    assert "GLUONS_DEMO_MODE" not in str(refused.value) and "GLUONS_MAIL_TRANSPORT" not in str(refused.value)
    key = base64.b64encode(bytes(range(32))).decode()
    validate_for_environment(Settings(env="demo", demo_mode=True, signing_key_b64=key, vault_kek_b64=key,
                                      public_api_url="https://api.example.test", public_web_url="https://web.example.test"))


def test_public_demo_gives_each_visitor_a_separate_business(demo_on, monkeypatch):
    from gluons import demo
    monkeypatch.setattr(demo, "isolated", lambda: True)
    first, second = TestClient(create_app()), TestClient(create_app())
    one = first.post("/v1/demo/sign-in").json()["csrf_token"]
    two = second.post("/v1/demo/sign-in").json()["csrf_token"]
    org_one = first.get("/v1/organizations/current", headers={"X-CSRF-Token": one}).json()["id"]
    org_two = second.get("/v1/organizations/current", headers={"X-CSRF-Token": two}).json()["id"]
    assert org_one != org_two


def test_one_click_demo_builds_the_tshirt_business_from_real_paths(demo_on):
    client = TestClient(create_app())
    signed = client.post("/v1/demo/sign-in")
    assert signed.status_code == 200 and signed.json()["label"] == "Demo data"
    headers = {"X-CSRF-Token": signed.json()["csrf_token"]}
    org = client.get("/v1/organizations/current", headers=headers).json()
    assert org["name"] == "Northline Tees" and org["role"] == "owner"
    connections = client.get("/v1/connections", headers=headers).json()["connections"]
    assert connections and all(item["environment"] == "simulator" for item in connections)
    automations = client.get("/v1/automations", headers=headers).json()["automations"]
    assert automations and all(item["mode"] == "shadow" for item in automations)
    posts = client.get("/v1/notifications?limit=50", headers=headers).json()["notifications"]
    assert len(posts) >= 7 and all(post["body"].endswith("(Demo data)") for post in posts if post["kind"] == "order_received")
    plans = client.get("/v1/business-launch/plans", headers=headers).json()["plans"]
    assert plans[0]["product_category"] == "Print-on-Demand Merch & Apparel"
    again = TestClient(create_app()).post("/v1/demo/sign-in")
    assert again.status_code == 200
    rerun = client.get("/v1/notifications?limit=50", headers=headers).json()["notifications"]
    assert len(rerun) == len(posts)


def test_owner_adds_labelled_samples_to_their_own_workspace_outside_production(world):
    from test_api_foundation import signed_in_org
    client = TestClient(create_app())
    headers = signed_in_org(client, world)
    added = client.post("/v1/demo/sample-data", headers=headers)
    assert added.status_code == 200 and added.json()["added_updates"] is True
    posts = client.get("/v1/notifications?limit=50", headers=headers).json()["notifications"]
    assert posts and all(post["body"].endswith("(Demo data)") for post in posts)
    assert client.post("/v1/demo/sample-data", headers=headers).json()["added_updates"] is False


def test_production_refuses_sample_data(world, monkeypatch):
    from gluons import demo

    class Production:
        env = "production"
    monkeypatch.setattr(demo, "get_settings", lambda: Production())
    from gluons.core import GluonsError
    with pytest.raises(GluonsError):
        demo.add_samples(object())
