"""Offline Shopify store for rehearsals. It answers only the operations Gluons sends.

Shopify connects through its own flow, so it has a simulator here rather than beside the key-based
connectors, on the same registry and with the same rules. The access token decides where a request
goes: a `sim_` token always reaches this simulator and can never reach a real store, and a real token
never reaches the simulator. Every record is fictional and labelled `simulator`.

The play functions at the end stand in for people and Shopify itself: the owner finishing payment
setup or activating a product, a customer paying for a test order, the merchant changing access.
"""
from __future__ import annotations

import html
import re
from typing import Any

import httpx

from gluons.core import new_secret_token, sha256_hex, utcnow
from gluons.providers import simulator

PROVIDER = "shopify"
PUBLICATION = "gid://shopify/Publication/1"
DEFAULT_SCOPES = (
    "read_merchant_managed_fulfillment_orders", "read_orders", "read_products", "read_publications",
    "read_shopify_payments_accounts", "write_merchant_managed_fulfillment_orders", "write_products", "write_publications",
)
_SHOP = re.compile(r"gluons-sim-([0-9a-z]{1,40})\.myshopify\.com")


def shop_for(tenant_id: str) -> str:
    return f"gluons-sim-{tenant_id.removeprefix('org_')}.myshopify.com"


def is_simulator_token(token: str | None) -> bool:
    return bool(token) and str(token).startswith(simulator.SIM_PREFIX)


def transport_for(shop: str) -> httpx.BaseTransport:
    match = _SHOP.fullmatch(shop)
    if match is None:
        from gluons.actions import ProviderError

        raise ProviderError("auth", "A simulator credential works only with its own simulated store.")
    return simulator.transport(PROVIDER, f"org_{match.group(1)}")


def connection_fields(tenant_id: str) -> dict[str, Any]:
    """What a simulated store's connection holds. Same shape as a real one, with a useless token."""
    return {"external_account_id": _shop_id(tenant_id), "metadata": {"shop": shop_for(tenant_id), "currency": "USD", "simulator": True},
            "credential": {"access_token": f"{simulator.SIM_PREFIX}{PROVIDER}_{new_secret_token(nbytes=12)}", "simulator": True}}


def _shop_id(tenant_id: str) -> str:
    return f"gid://shopify/Shop/{int(sha256_hex(tenant_id)[:12], 16)}"


def _defaults(state: simulator.SimState) -> dict[str, Any]:
    return state.objects.setdefault("store", {
        "scopes": list(DEFAULT_SCOPES), "payments_activated": False, "currency": "USD", "country": "US", "ships_to": ["US"],
        "taxes_included": False, "tax_shipping": False, "setup_required": True})


class ShopifySimulator:
    provider = PROVIDER

    def route(self, request: httpx.Request) -> tuple[str, str]:
        """Shopify has one address, so a request is known by its operation: a query reads, a mutation writes."""
        operation = _operation(request)
        return ("POST" if operation[0] == "mutation" else "GET", f"/{operation[1]}")

    def handle(self, request: httpx.Request, state: simulator.SimState) -> httpx.Response:
        if not re.fullmatch(r"/admin/api/20\d\d-(01|04|07|10)/graphql\.json", request.url.path):
            return simulator.json_response(404, {"errors": "Not Found"})
        store = _defaults(state)
        handler = _OPERATIONS.get(_operation(request)[1])
        if handler is None:
            return simulator.json_response(200, {"errors": [{"message": "The simulator does not know this operation."}]})
        scope, answer = handler
        if scope and scope not in store["scopes"]:
            return simulator.json_response(200, {"errors": [{"message": "Access denied for this operation."}]})
        tenant = f"org_{_SHOP.fullmatch(request.url.host).group(1)}"  # type: ignore[union-attr]
        return simulator.json_response(200, {"data": answer(simulator.body(request).get("variables") or {}, state, store, tenant)})


def _operation(request: httpx.Request) -> tuple[str, str]:
    found = re.match(r"(query|mutation) (\w+)", str(simulator.body(request).get("query", "")))
    return (found.group(1), found.group(2)) if found else ("", "")


def _gid(state: simulator.SimState, kind: str) -> str:
    state.counters[kind] = state.counters.get(kind, 0) + 1
    return f"gid://shopify/{kind}/{state.counters[kind]}"


def _identity(_: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"shop": {"id": _shop_id(tenant), "name": "Simulated store", "myshopifyDomain": shop_for(tenant),
                     "currencyCode": store["currency"], "plan": {"partnerDevelopment": True}},
            "currentAppInstallation": {"accessScopes": [{"handle": scope} for scope in store["scopes"]]}}


def _payments(_: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"shopifyPaymentsAccount": {"id": "gid://shopify/ShopifyPaymentsAccount/1", "activated": store["payments_activated"],
                                       "onboardable": True, "country": store["country"], "defaultCurrency": store["currency"]}}


def _selling(_: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"shop": {"id": _shop_id(tenant), "currencyCode": store["currency"], "setupRequired": store["setup_required"],
                     "taxesIncluded": store["taxes_included"], "taxShipping": store["tax_shipping"], "shipsToCountries": store["ships_to"]}}


def _create_product(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    given = variables["product"]
    if any(row.get("handle") == given["handle"] for key, row in state.objects.items() if key.startswith("gid://shopify/Product/")):
        return {"productCreate": {"product": None, "userErrors": [{"field": ["handle"], "message": "Handle is taken."}]}}
    product = {"id": _gid(state, "Product"), "title": given["title"], "vendor": given["vendor"], "handle": given["handle"],
               "description": html.unescape(given["descriptionHtml"].replace("<br>", "\n")), "status": given["status"], "published": False}
    state.objects[product["id"]] = product
    return {"productCreate": {"product": {k: product[k] for k in ("id", "handle", "status")}, "userErrors": []}}


def _find_product(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    handle = variables["query"].removeprefix("handle:")
    return {"products": {"nodes": [{"id": row["id"], "handle": row["handle"]} for key, row in state.objects.items()
                                   if key.startswith("gid://shopify/Product/") and row["handle"] == handle][:2]}}


def _product(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    product = state.objects.get(variables["id"])
    known = variables.get("publication") in (None, PUBLICATION)
    return {"product": {**product, "publishedOnPublication": product["published"]} if product else None,
            "publication": {"id": PUBLICATION, "name": "Online Store"} if known else None}


def _products(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"nodes": [_product({"id": identifier}, state, store, tenant)["product"] for identifier in variables["ids"]]}


def _publish(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    product = state.objects.get(variables["id"])
    if product is None or variables["input"] != [{"publicationId": PUBLICATION}]:
        return {"publishablePublish": {"userErrors": [{"field": ["id"], "message": "Not found."}]}}
    product["published"] = True
    return {"publishablePublish": {"userErrors": []}}


def _targets(_: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    products = [{k: row[k] for k in ("id", "title", "handle", "status")} for key, row in state.objects.items()
                if key.startswith("gid://shopify/Product/")]
    return {"products": {"nodes": products[:50], "pageInfo": {"hasNextPage": len(products) > 50}},
            "publications": {"nodes": [{"id": PUBLICATION, "name": "Online Store"}], "pageInfo": {"hasNextPage": False}}}


def _order(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"order": state.objects.get(variables["id"])}


def _fulfillment_gate(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"fulfillmentOrder": next((row["fulfillmentOrder"] for key, row in state.objects.items()
                                      if key.startswith("gid://shopify/Order/") and row["fulfillmentOrder"]["id"] == variables["id"]), None)}


def _record_fulfillment(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    given = variables["fulfillment"]
    wanted = given["lineItemsByFulfillmentOrder"][0]
    order = next(row for key, row in state.objects.items() if key.startswith("gid://shopify/Order/")
                 and row["fulfillmentOrder"]["id"] == wanted["fulfillmentOrderId"])
    lines = {line["id"]: line for line in order["fulfillmentOrder"]["lineItems"]["nodes"]}
    if any(item["quantity"] > lines[item["id"]]["remainingQuantity"] for item in wanted["fulfillmentOrderLineItems"]):
        return {"fulfillmentCreate": {"fulfillment": None, "userErrors": [{"field": ["quantity"], "message": "Invalid quantity."}]}}
    shipped = []
    for item in wanted["fulfillmentOrderLineItems"]:
        lines[item["id"]]["remainingQuantity"] -= item["quantity"]
        shipped.append({"quantity": item["quantity"], "lineItem": lines[item["id"]]["lineItem"]})
    open_lines = any(line["remainingQuantity"] for line in lines.values())
    order["fulfillmentOrder"]["status"] = "IN_PROGRESS" if open_lines else "CLOSED"
    order["displayFulfillmentStatus"] = "PARTIALLY_FULFILLED" if open_lines else "FULFILLED"
    fulfillment = {"id": _gid(state, "Fulfillment"), "status": "SUCCESS", "order": {"id": order["id"]},
                   "trackingInfo": [{**given["trackingInfo"], "url": None}],
                   "fulfillmentLineItems": {"nodes": shipped, "pageInfo": {"hasNextPage": False}}}
    state.objects[fulfillment["id"]] = fulfillment
    order["fulfillments"].append(fulfillment)
    return {"fulfillmentCreate": {"fulfillment": {"id": fulfillment["id"]}, "userErrors": []}}


def _fulfillment(variables: dict, state: simulator.SimState, store: dict, tenant: str) -> dict:
    return {"fulfillment": state.objects.get(variables["id"])}


_OPERATIONS = {
    "GluonsShopIdentity": (None, _identity),
    "GluonsPaymentStatus": ("read_shopify_payments_accounts", _payments),
    "GluonsSellingSetup": (None, _selling),
    "GluonsStageProduct": ("write_products", _create_product),
    "GluonsFindProduct": ("read_products", _find_product),
    "GluonsVerifyProduct": ("read_products", _product),
    "GluonsLaunchProducts": ("read_products", _products),
    "GluonsPublicationState": ("read_publications", _product),
    "GluonsPublishProduct": ("write_publications", _publish),
    "GluonsCatalogTargets": ("read_publications", _targets),
    "GluonsOrderEvidence": ("read_orders", _order),
    "GluonsCheckoutEvidence": ("read_orders", _order),
    "GluonsFulfillmentGate": ("read_merchant_managed_fulfillment_orders", _fulfillment_gate),
    "GluonsRecordFulfillment": ("write_merchant_managed_fulfillment_orders", _record_fulfillment),
    "GluonsFindFulfillment": ("read_orders", _order),
    "GluonsVerifyFulfillment": ("read_orders", _fulfillment),
}

simulator.register(PROVIDER, ShopifySimulator)


# --- Playing the people. Tests, demos and the simulated pilot only; no API path. ----------------

def store(tenant_id: str) -> dict[str, Any]:
    """The simulated store's settings, to read or change as its owner would in Shopify."""
    with simulator._LOCK:
        return _defaults(simulator.state(PROVIDER, tenant_id))


def finish_store_setup(tenant_id: str, *, ships_to: tuple[str, ...] = ("US",)) -> None:
    store(tenant_id).update(payments_activated=True, setup_required=False, ships_to=list(ships_to))


def activate_product(tenant_id: str, product_id: str) -> None:
    simulator.state(PROVIDER, tenant_id).objects[product_id]["status"] = "ACTIVE"


def _money(minor: int, currency: str) -> dict[str, Any]:
    return {"shopMoney": {"amount": f"{minor / 100:.2f}", "currencyCode": currency}}


def place_order(tenant_id: str, products: dict[str, int], *, test: bool = True, paid: bool = True, unit_minor: int = 2_500,
                shipping_minor: int | None = 500, tax_minor: int = 200) -> dict[str, Any]:
    """A customer checks out. Returns the order as Shopify would show it."""
    with simulator._LOCK:
        state = simulator.state(PROVIDER, tenant_id)
        currency = _defaults(state)["currency"]
        lines = [{"id": _gid(state, "LineItem"), "quantity": quantity, "product": {"id": product_id}}
                 for product_id, quantity in products.items()]
        order_id = _gid(state, "Order")
        header = {"id": order_id, "cancelledAt": None, "displayFinancialStatus": "PAID" if paid else "PENDING", "risk": {"recommendation": "ACCEPT"}}
        total = unit_minor * sum(products.values()) + (shipping_minor or 0) + tax_minor
        order = {**header, "name": f"#{1000 + state.counters['Order']}", "test": test, "createdAt": utcnow().isoformat(),
                 "displayFulfillmentStatus": "UNFULFILLED", "fulfillments": [],
                 "totalPriceSet": _money(total, currency), "totalTaxSet": _money(tax_minor, currency),
                 "shippingLine": {"title": "Standard"} if shipping_minor is not None else None,
                 "lineItems": {"nodes": lines, "pageInfo": {"hasNextPage": False}},
                 "fulfillmentOrder": {"id": _gid(state, "FulfillmentOrder"), "status": "OPEN", "order": header, "lineItems": {
                     "nodes": [{"id": _gid(state, "FulfillmentOrderLineItem"), "remainingQuantity": line["quantity"],
                                "lineItem": {"id": line["id"]}} for line in lines], "pageInfo": {"hasNextPage": False}}}}
        state.objects[order_id] = order
        return order


def refund_order(tenant_id: str, order_id: str, *, cancel: bool = False) -> None:
    order = simulator.state(PROVIDER, tenant_id).objects[order_id]
    for view in (order, order["fulfillmentOrder"]["order"]):
        view["displayFinancialStatus"] = "REFUNDED"
        view["cancelledAt"] = utcnow().isoformat() if cancel else None
