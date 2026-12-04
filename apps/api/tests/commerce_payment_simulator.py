"""Stateful fictional payment and store transport. Only collected by test code."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import parse_qs

import httpx

STORE_TOKEN = "fixture-store-reader"  # noqa: S105
CLIENT_ID = "fixture-store-app"
CLIENT_SECRET = "fixture-commerce-secret"  # noqa: S105
AUTHORIZATION_CODE = "fixture-consent-code"
PAYMENTS_SCOPE = "read_shopify_payments_accounts"
ORDERS_SCOPE = "read_orders"


@dataclass
class PaymentSimulator:
    namespace: str
    scenario: dict[str, Any] = field(
        default_factory=lambda: json.loads(Path(__file__).with_name("fixtures").joinpath("northline-checkout.json").read_text(encoding="utf-8"))
    )
    merchant: str = "missing_details"
    checkout: str = "requires_payment_method"
    refunds: int = 0
    settlement: int | None = None
    scopes: set[str] = field(default_factory=lambda: {PAYMENTS_SCOPE, ORDERS_SCOPE})
    queries: list[str] = field(default_factory=list)
    drop_response_for: str | None = None
    _code_used: bool = False
    _lock: Any = field(default_factory=Lock)
    _mutations: dict[tuple[str, str], tuple[str, dict, dict]] = field(default_factory=dict)

    @property
    def shop(self) -> str:
        return f"{self.scenario['shop_prefix']}-{self.namespace}.myshopify.com"

    @property
    def origin(self) -> str:
        return f"https://{self.shop}"

    @property
    def order_total(self) -> int:
        order = self.scenario["order"]
        return order["product_minor"] + order["shipping_minor"] + order["tax_minor"]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle_request)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https" and request.url.host == self.shop
        path = request.url.path
        with self._lock:
            if request.method == "POST" and path == "/admin/oauth/access_token":
                return self._exchange(request)
            if request.method == "POST" and re.fullmatch(r"/admin/api/20\d\d-(01|04|07|10)/graphql.json", path):
                return self._graphql(request)
            if request.method == "GET" and path == "/simulation/statement":
                if request.headers.get("Authorization") != "Fixture finance":
                    return httpx.Response(403)
                return httpx.Response(200, json=self._statement())
            if request.method == "GET" and path.startswith("/simulation/refunds/"):
                if request.headers.get("Authorization") != "Fixture refund verifier":
                    return httpx.Response(403)
                key = path.removeprefix("/simulation/refunds/")
                record = self._mutations.get(("finance", key))
                if not record or record[0] != "refund":
                    return httpx.Response(404)
                return httpx.Response(200, json={**record[1], "status": "refunded", "refund_id": key})
            if request.method == "POST" and path.startswith("/simulation/"):
                return self._apply(request)
            return httpx.Response(404)

    def _exchange(self, request: httpx.Request) -> httpx.Response:
        expected = {"client_id": [CLIENT_ID], "client_secret": [CLIENT_SECRET], "code": [AUTHORIZATION_CODE], "expiring": ["1"]}
        if self._code_used or parse_qs(request.content.decode()) != expected:
            return httpx.Response(401)
        self._code_used = True
        return httpx.Response(200, json={"access_token": STORE_TOKEN, "refresh_token": "fixture-refresh", "expires_in": 3600})

    def _graphql(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Shopify-Access-Token") != STORE_TOKEN:
            return httpx.Response(401)
        body = json.loads(request.content)
        operation = body["query"].split()[1].split("(")[0]
        self.queries.append(operation)
        if operation == "GluonsShopIdentity":
            data = {
                "shop": {"id": f"gid://shopify/Shop/{int(self.namespace, 16)}", "name": self.scenario["business"],
                         "myshopifyDomain": self.shop, "currencyCode": self.scenario["currency"],
                         "plan": {"partnerDevelopment": True}},
                "currentAppInstallation": {"accessScopes": [{"handle": scope} for scope in sorted(self.scopes)]},
            }
        elif operation == "GluonsPaymentStatus" and PAYMENTS_SCOPE in self.scopes:
            data = {"shopifyPaymentsAccount": {
                "id": "gid://shopify/ShopifyPaymentsAccount/4300", "activated": self.merchant == "active",
                "onboardable": self.merchant != "restricted", "country": self.scenario["country"],
                "defaultCurrency": self.scenario["currency"],
            }}
        elif operation == "GluonsOrderEvidence" and ORDERS_SCOPE in self.scopes:
            order_id = self.scenario["order"]["id"]
            financial_status = {"captured": "PAID", "authorized": "AUTHORIZED"}.get(self.checkout, "PENDING")
            if self.refunds:
                financial_status = "REFUNDED" if self.refunds == self.order_total else "PARTIALLY_REFUNDED"
            data = {"order": None if body["variables"]["id"] != order_id else {
                "id": order_id, "name": "#4301", "test": True, "cancelledAt": None,
                "displayFinancialStatus": financial_status, "displayFulfillmentStatus": "UNFULFILLED", "fulfillments": [],
            }}
        else:
            return httpx.Response(200, json={"errors": [{"message": "Operation unavailable to this test account."}]})
        return httpx.Response(200, json={"data": data})

    def _apply(self, request: httpx.Request) -> httpx.Response:
        command = request.url.path.removeprefix("/simulation/")
        behaviors = {
            "apply": ("merchant", self._apply_merchant),
            "review": ("reviewer", self._review_merchant),
            "checkout": ("buyer", self._start_checkout),
            "challenge": ("buyer", self._challenge),
            "capture": ("processor", self._capture),
            "refund": ("finance", self._refund),
            "settle": ("processor", self._settle),
        }
        if command not in behaviors:
            return httpx.Response(404)
        actor, apply = behaviors[command]
        if request.headers.get("Authorization") != f"Fixture {actor}":
            return httpx.Response(403)
        body = json.loads(request.content)
        if not isinstance(body, dict):
            return httpx.Response(422)
        key = request.headers.get("Idempotency-Key")
        if not key:
            return httpx.Response(400)
        receipt_key = (actor, key)
        if receipt_key in self._mutations:
            previous_command, previous_body, receipt = self._mutations[receipt_key]
            if (command, body) != (previous_command, previous_body):
                return httpx.Response(409, json={"error": "idempotency_payload_changed"})
            return httpx.Response(200, json=receipt)
        try:
            result = apply(body)
        except ValueError as error:
            return httpx.Response(409, json={"error": str(error)})
        receipt = {"environment": "simulator", **result}
        self._mutations[receipt_key] = (command, body, receipt)
        if self.drop_response_for == command:
            self.drop_response_for = None
            raise httpx.ReadTimeout("Fixture dropped a committed response.", request=request)
        return httpx.Response(200, json=receipt)

    def _apply_merchant(self, body: dict) -> dict:
        if self.merchant not in {"missing_details", "requires_correction", "restricted"}:
            raise ValueError("application_unavailable")
        if body != {"business_record": "fixture_registration", "representative_record": "fixture_person",
                    "destination": "fixture_payout_account"}:
            raise ValueError("missing_fixture_requirements")
        self.merchant = "pending_review"
        return {"status": self.merchant}

    def _review_merchant(self, body: dict) -> dict:
        decision = body.get("decision")
        if self.merchant == "active" and decision == "restrict":
            self.merchant = "restricted"
        elif self.merchant == "pending_review" and decision in ("approve", "correct"):
            self.merchant = "active" if decision == "approve" else "requires_correction"
        else:
            raise ValueError("invalid_review_transition")
        return {"status": self.merchant}

    def _start_checkout(self, body: dict) -> dict:
        if self.merchant != "active" or self.checkout not in {"requires_payment_method", "declined"}:
            raise ValueError("checkout_unavailable")
        self._validate_amount(body)
        if body.get("method") not in ("fixture_challenge", "fixture_declined"):
            raise ValueError("fixture_payment_method_required")
        self.checkout = "requires_action" if body["method"] == "fixture_challenge" else "declined"
        return {"status": self.checkout, "order_id": self.scenario["order"]["id"]}

    def _challenge(self, body: dict) -> dict:
        if self.checkout != "requires_action" or body.get("decision") not in ("confirm", "expire"):
            raise ValueError("challenge_unavailable")
        if self.merchant != "active":
            raise ValueError("merchant_restricted")
        self.checkout = "authorized" if body["decision"] == "confirm" else "requires_payment_method"
        return {"status": self.checkout}

    def _validate_amount(self, body: dict) -> None:
        if (type(body.get("amount_minor")) is not int or body["amount_minor"] != self.order_total
                or body.get("currency") != self.scenario["currency"]):
            raise ValueError("order_amount_or_currency_mismatch")

    def _capture(self, body: dict) -> dict:
        self._validate_amount(body)
        if self.merchant != "active" or self.checkout != "authorized":
            raise ValueError("capture_unavailable")
        self.checkout = "captured"
        return {"status": self.checkout, "capture_id": "fixture_capture_4301"}

    def _refund(self, body: dict) -> dict:
        amount = body.get("amount_minor")
        if (self.checkout != "captured" or self.settlement is not None or type(amount) is not int
                or not 0 < amount <= self.order_total - self.refunds or body.get("currency") != self.scenario["currency"]
                or body.get("order", self.scenario["order"]["id"]) != self.scenario["order"]["id"]):
            raise ValueError("refund_unavailable")
        self.refunds += amount
        return {"status": "refunded", "refunded_minor": self.refunds}

    def _settle(self, body: dict) -> dict:
        if body or self.merchant != "active" or self.checkout != "captured" or self.settlement is not None:
            raise ValueError("settlement_unavailable")
        net = self.order_total - self.refunds - self.scenario["processor_fee_minor"]
        if net < 0:
            raise ValueError("insufficient_available_balance")
        self.settlement = net
        return {"status": "settled", "settlement_id": "fixture_settlement_4301"}

    def _statement(self) -> dict:
        captured = self.order_total if self.checkout == "captured" else 0
        fee = self.scenario["processor_fee_minor"] if captured else 0
        return {"environment": "simulator", "currency": self.scenario["currency"], "captured_minor": captured,
                "refunds_minor": self.refunds, "fees_minor": fee,
                "available_minor": captured - self.refunds - fee - (self.settlement or 0), "settled_minor": self.settlement}
