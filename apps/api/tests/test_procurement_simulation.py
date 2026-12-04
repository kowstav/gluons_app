"""Fictional supplier search and replies feeding the normal Gluons draft worker."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from sqlalchemy import select

from gluons.db.models import ActionReceipt, Run
from gluons.db.session import tenant_tx
from gluons.runtime import lifecycle, worker
from gluons.skills.domain.drafts import compare_quotes
from test_mcp_tools_contract import error_code, payload, session
from test_mcp_tools_contract import mcp_url as mcp_url


class SupplierDirectory:
    """The example provider exposes public discovery and a private purchasing inbox."""

    origin = "https://suppliers.example.test"

    def __init__(self, scene: dict):
        self.scene = scene
        self.asked_for_destination: set[str] = set()

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "suppliers.example.test"
        if request.method == "GET" and request.url.path == "/directory":
            if request.url.params.get("query", "").casefold() != self.scene["requested_part_number"].casefold():
                return httpx.Response(200, json={"items": [], "next_page": None})
            index = int(request.url.params.get("page", "0"))
            page = self.scene["suppliers"][index:index + 2]
            next_page = index + 2 if index + 2 < len(self.scene["suppliers"]) else None
            return httpx.Response(200, json={"items": [{"id": s["id"], "name": s["name"]} for s in page], "next_page": next_page})
        if request.method != "POST" or not request.url.path.startswith("/inquiries/"):
            return httpx.Response(404)
        if request.headers.get("Authorization") != "Fixture purchasing":
            return httpx.Response(403)
        supplier_id = request.url.path.removeprefix("/inquiries/")
        supplier = next((row for row in self.scene["suppliers"] if row["id"] == supplier_id), None)
        if supplier is None:
            return httpx.Response(404)
        terms = json.loads(request.content)
        if terms.get("part_number") != self.scene["requested_part_number"] or type(terms.get("quantity")) is not int:
            return httpx.Response(422)
        if supplier.get("requires_destination") and not terms.get("destination"):
            self.asked_for_destination.add(supplier_id)
            return httpx.Response(202, json={"status": "needs_destination", "reply": "Which region should the freight quote cover?"})
        if supplier.get("requires_destination") and supplier_id not in self.asked_for_destination:
            return httpx.Response(409, json={"status": "reply_to_open_question"})
        quote = {
            "supplier": supplier["name"], "part_number": supplier.get("part_number", terms["part_number"]),
            "quantity": terms["quantity"], "currency": supplier.get("currency", "INR"),
            "unit_cost_minor": supplier["unit_cost_minor"], "shipping_minor": supplier.get("shipping_minor", 0),
            "minimum_quantity": supplier.get("minimum_quantity", 1), "lead_time_days": supplier["lead_time_days"],
            "source_ref": f"{self.origin}/quotes/{supplier_id}?version=1",
        }
        if supplier.get("expires_at"):
            quote["expires_at"] = supplier["expires_at"]
        return httpx.Response(200, json={"status": "quote_ready", "quote": quote})


def test_northline_discovers_suppliers_and_reviews_quotes_through_worker(mcp_url, world, record_property):
    fixture = Path(__file__).with_name("fixtures") / "northline-suppliers.json"
    scene = json.loads(fixture.read_text(encoding="utf-8"))
    directory = SupplierDirectory(scene)
    part = scene["requested_part_number"]
    with httpx.Client(base_url=directory.origin, transport=httpx.MockTransport(directory.handle)) as provider:
        offers = []
        page = 0
        while page is not None:
            results = provider.get("/directory", params={"query": part, "page": page}).raise_for_status().json()
            offers.extend(results["items"])
            page = results["next_page"]
        assert len(offers) == 6
        assert offers[0]["name"] != scene["expected_candidate"] and offers[-1]["name"] == scene["expected_candidate"]
        terms = {"quantity": scene["rules"]["quantity"], "part_number": part}
        assert provider.post(f"/inquiries/{offers[0]['id']}", json=terms).status_code == 403
        quotes = []
        for item in offers:
            inquiry = f"/inquiries/{item['id']}"
            headers = {"Authorization": "Fixture purchasing"}
            response = provider.post(inquiry, headers=headers, json=terms).raise_for_status()
            if response.status_code == 202:
                assert response.json()["status"] == "needs_destination"
                assert item["name"] == scene["expected_candidate"]
                response = provider.post(inquiry, headers=headers, json=terms | {"destination": "fixture-west"}).raise_for_status()
            quotes.append(response.json()["quote"])
        assert directory.asked_for_destination == {"clarify"}

    automation = lifecycle.create(world.owner, skill_id="hardware_procurement")
    review = ("submit_procurement_trial_case", {
        "automation_id": automation["id"], "requested_part_number": part, "rules": scene["rules"],
        "quotes": quotes, "idempotency_key": "northline-quotes-v1",
    })
    _, [before_trial] = session(mcp_url, world, review)
    assert error_code(before_trial) == "CONFLICT"
    lifecycle.start_trial(world.owner, automation["id"], "shadow", automation["version"])
    _, [received, repeated] = session(mcp_url, world, review, review)
    event = payload(received)
    assert payload(repeated) == {"run_id": event["run_id"], "duplicate": True}
    worker.drain()
    with tenant_tx(world.tenant_id) as db:
        run = db.get(Run, event["run_id"])
        assert run.status == "completed", (run.error, run.state)
        results = run.outcome["draft"]["calculations"]["quote_comparison"]
        matching = [quote for quote in results if quote["eligible_for_review"]]
        assert [(quote["supplier"], quote["landed_cost_minor"]) for quote in matching] == [
            (scene["expected_candidate"], scene["expected_landed_cost_minor"]),
        ]
        assert {issue for quote in results for issue in quote["review_issues"]} == {
            "minimum_order", "part_substitution", "quote_expired", "above_budget", "lead_time_exceeded",
        }
        assert all(not quote["purchase_authorized"] and quote["supplier_reliability"] == "unverified" for quote in results)
        assert set(run.outcome["draft"]["source_evidence"]) == {quote["source_ref"] for quote in quotes}
        assert not db.scalars(select(ActionReceipt).where(ActionReceipt.run_id == run.id)).all()
    record_property("scenario_version", scene["version"])
    record_property("evidence_environment", "simulator")


def test_quote_budget_cannot_compare_unmatched_currencies():
    example = {"supplier": "Fictional quote", "part_number": "KIT-30", "quantity": 30, "unit_cost_minor": 1,
               "currency": "USD", "lead_time_days": 1, "source_ref": "fixture:quote"}
    rules = {"max_landed_cost_minor": 320000}
    result, issues = compare_quotes({"quotes": [example], "quote_review_rules": rules})
    assert not result and issues
    result, _ = compare_quotes({"quotes": [example], "quote_review_rules": rules | {"currency": "INR"}})
    assert result["quote_comparison"][0]["review_issues"] == ["currency_mismatch"]
    assert result["currency_conversion_performed"] is False
