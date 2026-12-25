"""Stateful GitHub Actions simulator for Amazon marketplace events (zero AWS infrastructure)."""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

FIXTURE_PATH = Path(__file__).with_name("fixtures") / "amazon_marketplace_events.json"
SIMULATOR_HOST = "amazon-sim.gluons.test"
SIMULATOR_SECRET = "fictional-amazon-sim-signing-key"  # noqa: S105
SIMULATOR_TOKEN = "fictional-lwa-simulator-token"  # noqa: S105


def sign_event(raw_body: bytes, secret: str = SIMULATOR_SECRET) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


@dataclass
class AmazonMarketplaceSimulator:
    scenario: dict[str, Any] = field(
        default_factory=lambda: json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    )
    listings: dict[str, dict[str, Any]] = field(default_factory=dict)
    seen_event_ids: set[str] = field(default_factory=set)
    last_sequence_by_sku: dict[str, int] = field(default_factory=dict)
    processed_events: list[dict[str, Any]] = field(default_factory=list)
    write_attempts: list[dict[str, Any]] = field(default_factory=list)
    seen_idempotency_keys: dict[str, dict[str, Any]] = field(default_factory=dict)
    drop_next_patch_response: bool = False

    def __post_init__(self) -> None:
        if not self.listings:
            for sku, info in self.scenario["initial_inventory"].items():
                self.listings[sku] = {
                    "sku": sku,
                    "asin": info["asin"],
                    "quantity": int(info["quantity"]),
                    "status": str(info["status"]),
                    "seller_id": self.scenario["seller_id"],
                }

    @property
    def safety_floor(self) -> int:
        return int(self.scenario.get("safety_stock_floor", 3))

    def ingest_event(self, event: dict[str, Any], signature: str) -> tuple[bool, str, dict[str, Any] | None]:
        raw = json.dumps(event, sort_keys=True).encode("utf-8")
        expected = sign_event(raw)
        if not hmac.compare_digest(expected, signature):
            return False, "invalid_signature", None

        event_id = str(event["event_id"])
        if event_id in self.seen_event_ids:
            return False, "duplicate_suppressed", None
        self.seen_event_ids.add(event_id)

        payload = dict(event.get("payload") or {})
        sku = str(payload.get("sku") or "")
        seq = int(event.get("sequence") or 0)
        if sku and seq < self.last_sequence_by_sku.get(sku, 0):
            return False, "stale_sequence_suppressed", None
        if sku:
            self.last_sequence_by_sku[sku] = seq

        self.processed_events.append(event)
        action_plan: dict[str, Any] | None = None
        if sku and "remaining_hub_quantity" in payload:
            hub_qty = int(payload["remaining_hub_quantity"])
            sellable_qty = max(0, hub_qty - self.safety_floor)
            target_status = "INACTIVE" if hub_qty <= self.safety_floor else "ACTIVE"
            action_plan = {
                "sku": sku,
                "hub_quantity": hub_qty,
                "sellable_quantity": sellable_qty,
                "target_status": target_status,
                "reason": "below_safety_floor" if target_status == "INACTIVE" else "quantity_sync",
            }
        return True, "accepted", action_plan

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != SIMULATOR_HOST:
            return httpx.Response(400, json={"error": "unexpected_host"})
        if request.headers.get("Authorization") != f"Bearer {SIMULATOR_TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized"})

        prefix = f"/listings/2021-08-01/items/{self.scenario['seller_id']}/"
        if not request.url.path.startswith(prefix):
            return httpx.Response(404, json={"error": "unknown_route"})
        sku = request.url.path[len(prefix):]

        if request.method == "GET":
            listing = self.listings.get(sku)
            if listing is None:
                return httpx.Response(404, json={"error": "listing_not_found"})
            return httpx.Response(200, json=dict(listing))

        if request.method == "PATCH":
            if sku not in self.listings:
                return httpx.Response(404, json={"error": "listing_not_found"})
            idem = request.headers.get("Idempotency-Key", "")
            body = json.loads(request.content.decode("utf-8"))
            if idem and idem in self.seen_idempotency_keys:
                return httpx.Response(200, json=dict(self.seen_idempotency_keys[idem]))

            self.write_attempts.append({"sku": sku, "body": body, "idempotency_key": idem})
            listing = self.listings[sku]
            # Strict quantity/status sync only — reject unexpected price/content mutations.
            if set(body.keys()) - {"quantity", "status"}:
                return httpx.Response(422, json={"error": "quantity_and_status_only"})

            listing["quantity"] = int(body["quantity"])
            listing["status"] = str(body["status"])
            result = dict(listing)
            if idem:
                self.seen_idempotency_keys[idem] = result

            if self.drop_next_patch_response:
                self.drop_next_patch_response = False
                return httpx.Response(504, json={"error": "simulated_lost_patch_response"})
            return httpx.Response(200, json=result)

        return httpx.Response(405, json={"error": "method_not_allowed"})
