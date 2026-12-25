"""The local demo opens a labelled fictional business with one click, and never runs hosted."""
from __future__ import annotations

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
