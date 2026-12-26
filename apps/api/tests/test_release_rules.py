"""Rules a release depends on: unsafe settings, live only after a passing trial, a replaceable backend, notes, business switching."""
from __future__ import annotations

import base64
import re
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select

from gluons import backends, entry, knowledge
from gluons.actions import ProviderError, ProviderResult
from gluons.api.app import create_app
from gluons.authz import Role
from gluons.config import DEV_SIGNING_KEY_B64, DEV_VAULT_KEK_B64, Settings, validate_for_environment
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Approval, KnowledgeDocument, Trial
from gluons.db.session import tenant_tx
from gluons.providers import support_table
from gluons.runtime import lifecycle
from helpers import World, add_member, drain, order_event
from test_api_foundation import signed_in_org

KEY = base64.b64encode(bytes(32)).decode()  # a placeholder of the right shape
SAFE = {"env": "production", "vault_kek_b64": KEY, "signing_key_b64": KEY, "mail_transport": "smtp", "demo_mode": False, "gmail_proof_enabled": False,
        "public_api_url": "https://api.example.com", "public_web_url": "https://app.example.com"}


@pytest.mark.parametrize("env", ["staging", "production"])
def test_a_hosted_service_starts_with_safe_settings(env):
    validate_for_environment(Settings(**{**SAFE, "env": env}))


@pytest.mark.parametrize(("change", "named"), [
    ({"vault_kek_b64": DEV_VAULT_KEK_B64}, "GLUONS_KMS_KEY_NAME"), ({"signing_key_b64": DEV_SIGNING_KEY_B64}, "GLUONS_SIGNING_KEY_B64"),
    ({"mail_transport": "file"}, "GLUONS_MAIL_TRANSPORT"), ({"demo_mode": True}, "GLUONS_DEMO_MODE"), ({"gmail_proof_enabled": True}, "GLUONS_GMAIL_PROOF_ENABLED"),
    ({"public_api_url": "http://api.example.com"}, "GLUONS_PUBLIC_API_URL"), ({"public_web_url": "http://app.example.com"}, "GLUONS_PUBLIC_WEB_URL")])
@pytest.mark.parametrize("env", ["staging", "production"])
def test_a_hosted_service_refuses_each_unsafe_setting(env, change, named):
    with pytest.raises(RuntimeError, match=named) as refused:
        validate_for_environment(Settings(**{**SAFE, "env": env, **change}))
    assert not any(str(value) in str(refused.value) for value in change.values() if len(str(value)) > 20), "the message names the setting, never its value"


def test_a_cloud_key_makes_the_local_key_unnecessary():
    validate_for_environment(Settings(**{**SAFE, "vault_kek_b64": DEV_VAULT_KEK_B64, "kms_key_name": "projects/p/locations/l/keyRings/r/cryptoKeys/k"}))


def test_live_needs_a_passing_trial_of_the_same_automation(world, sandbox_erp):
    world.connect_erp(sandbox_erp)
    automation, other = world.order_automation()["id"], world.order_automation()["id"]
    world.grant(automation, "live")

    def missing():
        with tenant_tx(world.tenant_id) as session:
            return {item["kind"] for item in lifecycle.readiness(session, lifecycle._load(session, automation), "live")}

    def trial(owner_of, passed, status="completed"):
        with tenant_tx(world.tenant_id) as session:
            session.add(Trial(id=new_id("tri"), tenant_id=world.tenant_id, automation_id=owner_of, mode="shadow", status=status, results={"passed": passed}, created_by=world.user_id))

    assert "trial" in missing()
    trial(automation, False)
    trial(automation, True, "running")
    trial(other, True)
    assert "trial" in missing(), "failed, unfinished and borrowed trials don't count"
    with pytest.raises(GluonsError) as blocked:
        lifecycle.activate(world.owner, automation, "live", lifecycle.get(world.owner, automation)["version"])
    assert blocked.value.code == "ACTIVATION_BLOCKED"
    trial(automation, True)
    assert "trial" not in missing()


class Payload(BaseModel):
    sku: str = "FISH-1"


class Connector:
    def execute(self, ctx, payload, key):
        return ProviderResult(provider_object_id="SO-1", receipt={"sku": payload.sku, "key": key}, request_id="r-1")


@pytest.fixture
def flow(monkeypatch):
    """An Activepieces flow, replaced here by a function. No real flow has run a Gluons action."""
    answer = {"status": 200, "json": {"object_id": "SO-1", "run_id": "r-1"}, "raise": None, "seen": []}

    def post(url, json, timeout):
        answer["seen"].append(json)
        if answer["raise"]:
            raise answer["raise"]
        return httpx.Response(answer["status"], json=answer["json"])

    monkeypatch.setattr(backends.httpx, "post", post)
    return answer


@pytest.mark.parametrize("backend", [backends.PythonActionsAdapter(), backends.ActivepiecesAdapter("https://flows.example/hook")], ids=lambda item: item.name)
def test_every_backend_keeps_the_same_contract(flow, backend):
    result = backend.submit(Connector(), None, "erp.order.create", Payload(), "key-1")
    assert (result.provider_object_id, result.request_id) == ("SO-1", "r-1")
    assert backend.cancel("r-1")["cancelled"] is False, "nothing claims a cancel it can't prove"
    assert backend.status("r-1")["status"] in ("synchronous", "unknown") and backend.receipts("r-1") == []


def test_the_outside_backend_passes_the_key_and_sorts_failures(flow):
    outside = backends.ActivepiecesAdapter("https://flows.example/hook")
    outside.submit(Connector(), None, "erp.order.create", Payload(), "key-1")
    assert flow["seen"] == [{"action": "erp.order.create", "idempotency_key": "key-1", "input": {"sku": "FISH-1"}}]
    for status, kind in ((401, "auth"), (429, "retryable"), (422, "permanent")):
        flow["status"] = status
        with pytest.raises(ProviderError) as error:
            outside.submit(Connector(), None, "erp.order.create", Payload(), "key-1")
        assert error.value.kind == kind
    flow["raise"] = httpx.ReadTimeout("slow")
    with pytest.raises(ProviderError) as unsure:
        outside.submit(Connector(), None, "erp.order.create", Payload(), "key-1")
    assert unsure.value.kind == "ambiguous", "a timeout may have written, so it is looked up and never sent again blindly"
    for refused in (lambda: backends.ActivepiecesAdapter(None).submit(Connector(), None, "a", Payload(), "k"), lambda: backends.get_backend("other")):
        with pytest.raises(GluonsError):
            refused()


def test_notes_can_be_corrected_and_removed_with_their_history(world):
    note = knowledge.add_document(world.owner, title="Delivery days", body="Monday to Friday", source="Owner")
    with pytest.raises(GluonsError):
        knowledge.change_document(world.owner, note["id"], title="Delivery days", body="x", source=None, expected_version=9)
    changed = knowledge.change_document(world.owner, note["id"], title="Delivery days", body="Monday to Saturday", source="Owner", expected_version=1)
    assert changed["version"] == 2 and knowledge.search(world.tenant_id, "Saturday") and not knowledge.search(world.tenant_id, "Friday")
    with pytest.raises(GluonsError):
        knowledge.remove_document(World.create("Other").owner, note["id"], expected_version=2)
    knowledge.remove_document(world.owner, note["id"], expected_version=2)
    assert knowledge.list_documents(world.owner) == [] == knowledge.search(world.tenant_id, "Saturday")
    assert [item["what"] for item in knowledge.history(world.owner, note["id"])] == ["created", "changed", "removed"]
    with tenant_tx(world.tenant_id) as session:
        assert session.get(KnowledgeDocument, note["id"]).body == ""


def test_what_callers_hear_changes_only_by_the_owner(world):
    note = knowledge.add_document(world.owner, title="Hours", body="9 to 5", audience=["voice"])
    helper = replace(world.owner, role=Role.OPERATOR)
    for attempt in (lambda: knowledge.change_document(helper, note["id"], title="Hours", body="24 hours", source=None, expected_version=1),
                    lambda: knowledge.remove_document(helper, note["id"], expected_version=1)):
        with pytest.raises(GluonsError):
            attempt()
    assert knowledge.search(world.tenant_id, "Hours", audience="voice")[0]["body"] == "9 to 5"


def test_switching_business_never_carries_a_waiting_approval_along(world, erp, sandbox_erp):
    """The owner of two businesses has an order waiting in one of them."""
    from gluons import approvals
    from test_order_vertical import pending_approval

    world.connect_erp(sandbox_erp)
    run = order_event(world, world.supervised_automation()["id"], "switch-1", "2 cases FISH-1")["run_id"]
    drain()
    waiting = pending_approval(world, run)
    world.owner = replace(world.owner, session_id="browser")
    second = World.create("Harbor Prints")
    add_member(second.tenant_id, world.user_id, "owner")
    there = replace(world.owner, tenant_id=second.tenant_id)
    assert entry.begin(there, "what needs my approval")["work"]["waiting_for_approval"] == 0
    with pytest.raises(GluonsError) as unseen, tenant_tx(second.tenant_id, world.user_id) as session:
        approvals.decide(session, there, waiting.id, "approve")
    assert unseen.value.status == 404 and erp.orders() == []
    assert entry.begin(world.owner, "what needs my approval")["work"]["waiting_for_approval"] == 1
    assert waiting.expires_at > utcnow()


def test_the_supported_page_promises_only_what_the_code_does():
    page = (Path(__file__).resolve().parents[3] / "docs/SUPPORTED.md").read_text(encoding="utf-8")
    assert page.split("<!-- supported:start -->\n")[1].split("\n<!-- supported:end -->")[0] == support_table.table()
    assert support_table.named_only() in page


def _places(value, path="", environment=None):
    """Every record in an answer that says it belongs to a connected account or a write."""
    if isinstance(value, dict):
        environment = value.get("environment") or environment
        if any(value.get(key) for key in ("connection_id", "receipt_id", "provider_record_id")) or {"provider", "status"} <= value.keys():
            yield path, value, environment
        for key, inner in value.items():
            yield from _places(inner, f"{path}.{key}", environment)
    elif isinstance(value, list):
        for inner in value:
            yield from _places(inner, f"{path}[]", environment)


def test_every_page_says_which_records_are_practice(world, sandbox_erp):
    """A practice account or record without its label could pass for a real one."""
    from gluons import approvals

    world.connect_erp(sandbox_erp)
    automation = world.supervised_automation()["id"]
    done, waiting = (order_event(world, automation, event)["run_id"] for event in ("mail-1", "mail-2"))
    drain()
    with tenant_tx(world.tenant_id, world.user_id) as session:
        approval = session.scalar(select(Approval.id).where(Approval.run_id == done))
        approvals.decide(session, world.owner, approval, "approve")
    drain()
    with tenant_tx(world.tenant_id) as session:
        left = session.scalar(select(Approval.id).where(Approval.run_id == waiting))
    ids = {"automation_id": automation, "run_id": done, "approval_id": left, "connection_id": world.connections["erp"], "skill_id": "multichannel_order_entry"}
    app = create_app()
    client = TestClient(app)
    signed_in_org(client, world)
    seen, bare = [], set()
    for path, methods in app.openapi()["paths"].items():
        names = set(re.findall(r"{(\w+)}", path))
        if "get" not in methods or not names <= ids.keys() or path.startswith(("/oauth", "/v1/oauth", "/v1/webhooks", "/.well-known")):
            continue
        answer = client.get(path.format(**ids), follow_redirects=False)
        if answer.status_code != 200 or "json" not in answer.headers.get("content-type", ""):
            continue
        for where, record, environment in _places(answer.json()):
            if environment == "simulator":
                seen.append((path, where))
            else:
                bare.add((path, where, tuple(sorted(record))[:12]))
    assert not bare, "\n".join(map(str, sorted(bare)))
    assert len(seen) >= 5, seen
