"""The shared failure pack: every provider write Gluons can make, and every way a provider can let it down.

A `Scenario` says how to reach one write on its offline simulator. The pack then plays the same failures
against all of them through the real gateway. The simulated pilot imports this list too.

Simulator evidence only. The failures are built from each provider's documentation, not observed at the
provider, so this shows how Gluons behaves when a provider fails, not how a provider fails.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from gluons import gateway
from gluons.commerce import shopify_simulator as store
from gluons.commerce.shipping import record as shipping_record
from gluons.connectors import (
    amazon_sp_api,
    beehiiv,
    calcom,
    circle,
    etsy,
    ghost,
    klaviyo,
    load_all,
    loop_returns,
    paddle,
    printful,
    printify,
    razorpay,
    shipping,
    shippo,
    shiprocket,
    stripe_connect,
    teachable,
    tiktok_shop,
)
from gluons.connectors import cjdropshipping as cj
from gluons.core import utcnow
from gluons.db.session import tenant_tx
from gluons.providers import simulator
from provider_flow import approve_and_run, automation, connect, request

load_all()


@dataclass
class Kit:
    """One business with one simulator account and a signed policy for the scenario's actions."""

    world: Any
    scenario: Scenario
    connection_id: str = ""
    automation_id: str = ""
    notes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.connection_id = connect(self.world, self.scenario.provider)
        self.automation_id = self.policy(1_000_000)

    @property
    def tenant(self) -> str:
        return self.world.tenant_id

    @property
    def state(self) -> simulator.SimState:
        return simulator.state(self.scenario.provider, self.tenant)

    def policy(self, limit_minor: int, currency: str | None = None) -> str:
        return automation(self.world, [self.scenario.action, *self.scenario.also], [self.connection_id],
                          currency=currency or self.scenario.currency, limit_minor=limit_minor)

    def request(self, payload: dict[str, Any], key: str = "main", *, action: str | None = None,
                automation_id: str | None = None) -> gateway.ActionRequest:
        return request(self.world, automation_id or self.automation_id, self.connection_id, action or self.scenario.action, payload, key)

    def first(self, action: str, payload: dict[str, Any]) -> gateway.ActionResult:
        """An earlier step the scenario needs, such as the payment a refund returns."""
        result = approve_and_run(self.world, self.request(payload, f"first-{action}", action=action))
        assert result.verified, (result.status, result.reasons, result.warnings)
        return result

    def fail(self, name: str, *, times: int = 1) -> None:
        simulator.inject_failure(self.scenario.provider, self.tenant, name, self.scenario.method, self.scenario.path, times=times)

    def writes(self) -> int:
        """How many times the provider really did it, from the simulator's side."""
        return sum(1 for method, path in self.state.applied
                   if method == self.scenario.method and re.fullmatch(self.scenario.path, path)) - self.notes.get("before", 0)


@dataclass(frozen=True)
class Scenario:
    provider: str
    action: str
    method: str
    path: str
    prepare: Callable[[Kit], dict[str, Any]]
    also: tuple[str, ...] = ()
    currency: str = "USD"
    # Plays the provider finishing slow work it accepted.
    settle: Callable[[str], Any] | None = None
    # Setting a quantity twice leaves the same quantity, so a second send does no harm.
    repeat_is_harmless: bool = False
    # When an answer is lost, the provider cannot say for certain that it never took the request. Gluons must
    # then stop, not send again.
    stops_when_unsure: bool = False

    def __str__(self) -> str:
        return self.action


def _stripe_refund(kit: Kit) -> dict[str, Any]:
    page = kit.first(stripe_connect.CHECKOUT, _STRIPE_PAGE)
    paid = stripe_connect.simulate_customer_payment(kit.tenant, page.provider_object_id)
    return {"payment_intent": paid["payment_intent"], "amount_minor": 5_000, "currency": "USD"}


def _paddle_page(kit: Kit) -> dict[str, Any]:
    price = paddle.seed_price(kit.tenant, 2_900, "USD")
    return {"price_id": price, "quantity": 2, "unit_amount_minor": 2_900, "currency": "USD", "reference": "order-1"}


def _paddle_refund(kit: Kit) -> dict[str, Any]:
    page = kit.first(paddle.CHECKOUT, _paddle_page(kit))
    paddle.simulate_customer_payment(kit.tenant, page.provider_object_id)
    return {"transaction_id": page.provider_object_id, "amount_minor": 2_000, "currency": "USD", "reason": "Customer asked"}


def _subscription(**extra: Any) -> Callable[[Kit], dict[str, Any]]:
    return lambda kit: {"subscription_id": paddle.seed_subscription(kit.tenant), "reason": "Owner asked", **extra}


def _paddle_undo(kit: Kit) -> dict[str, Any]:
    subscription = paddle.seed_subscription(kit.tenant)
    kit.first(paddle.PAUSE, {"subscription_id": subscription, "reason": "Owner asked"})
    return {"subscription_id": subscription, "action": "pause"}


def _razorpay_refund(kit: Kit) -> dict[str, Any]:
    link = kit.first(razorpay.LINK, _RAZORPAY_LINK)
    payment = razorpay.simulate_customer_payment(kit.tenant, link.provider_object_id)
    return {"payment_id": payment["id"], "amount_minor": 10_000, "currency": "INR", "reference": "order-1"}


def _slot(days: int) -> str:
    return (utcnow() + timedelta(days=days)).replace(hour=4, minute=30, second=0, microsecond=0).isoformat()


def _booking(kit: Kit) -> dict[str, Any]:
    return {"event_type_id": calcom.seed_event_type(kit.tenant), "start": _slot(30), "attendee_name": "Asha Rao",
            "attendee_email": "asha@example.test", "attendee_time_zone": "Asia/Kolkata", "reference": "consult-1"}


def _cancel_booking(kit: Kit) -> dict[str, Any]:
    return {"booking_uid": kit.first(calcom.BOOK, _booking(kit)).provider_object_id, "reason": "Customer asked"}


def _move_booking(kit: Kit) -> dict[str, Any]:
    booked = kit.first(calcom.BOOK, _booking(kit))
    return {"booking_uid": booked.provider_object_id, "current_start": _slot(30), "new_start": _slot(32), "reason": "Host is away"}


def _campaign(kit: Kit) -> dict[str, Any]:
    return {"name": "Spring drop", "included": [klaviyo.seed_list(kit.tenant)], "excluded": [], "reference": "spring"}


def _unsubscribe(kit: Kit) -> dict[str, Any]:
    return {"profile_id": klaviyo.seed_profile(kit.tenant, "asha@example.test"), "email": "asha@example.test"}


def _printful_draft(kit: Kit) -> dict[str, Any]:
    printful.seed_variant(kit.tenant, sync_variant_id=4001, external_variant_id="tee-m", price="12.50")
    return {"recipient": {"name": "Asha Rao", "address1": "19 Lake Road", "city": "Portland", "state_code": "OR", "country_code": "US",
                          "zip": "97205"}, "reference": "order-1", "items": [{"sync_variant_id": 4001, "quantity": 2}]}


def _printful_submit(kit: Kit) -> dict[str, Any]:
    draft = kit.first(printful.DRAFT, _printful_draft(kit))
    return {"order_id": int(draft.provider_object_id), "max_total_minor": 5_000, "currency": "USD", "reference": "order-1"}


_SHOP, _PRODUCT = 8_101, "6611aa22bb33cc44dd55ee66"


def _printify_order(kit: Kit) -> dict[str, Any]:
    printify.seed_product(kit.tenant, shop_id=_SHOP, product_id=_PRODUCT, variants={17_001: 650})
    return {"shop_id": _SHOP, "line_items": [{"product_id": _PRODUCT, "variant_id": 17_001, "quantity": 2}],
            "address_to": {"first_name": "Lena", "last_name": "Kim", "country": "DE", "address1": "Hauptstr. 5", "city": "Berlin",
                           "zip": "10115"}, "max_cost_minor": 2_000, "currency": "USD", "reference": "order-1"}


def _printify_send(kit: Kit) -> dict[str, Any]:
    placed = kit.first(printify.CREATE, _printify_order(kit))
    return {"shop_id": _SHOP, "order_id": placed.provider_object_id, "max_cost_minor": 2_000, "currency": "USD"}


def _cj_order(kit: Kit) -> dict[str, Any]:
    cj.seed_variant(kit.tenant, "VID-SIM-1", price="12.50", stock=10)
    cj.seed_balance(kit.tenant, "100.00")
    return {"products": [{"vid": "VID-SIM-1", "quantity": 2}], "logistic_name": "Simulated Economy", "shipping": {
        "customer_name": "Ada Buyer", "country_code": "US", "country": "United States", "province": "CA", "city": "Oakland",
        "address": "1 Test Way", "zip": "94607"}}


def _cj_pay(kit: Kit) -> dict[str, Any]:
    kit.first(cj.CREATE, _cj_order(kit))
    order = next(row for key, row in kit.state.objects.items() if key.startswith("order:"))
    return {"order_id": order["orderId"], "max_total_minor": 3_000}


def _shipment(kit: Kit) -> dict[str, Any]:
    party = {"name": "Studio North", "street1": "1 Mill St", "city": "Austin", "state": "TX", "zip": "78701", "country": "US"}
    return {"address_from": party, "address_to": {**party, "name": "Sam Lee"}, "reference": "order-1", "parcels": [
        {"length": "10", "width": "8", "height": "4", "distance_unit": "in", "weight": "2", "mass_unit": "lb"}]}


def _label(kit: Kit) -> dict[str, Any]:
    rate = kit.first(shippo.SHIPMENT, _shipment(kit)).receipt["rates"][0]
    return {"rate_id": rate["rate_id"], "max_amount_minor": 700, "currency": "USD", "reference": "order-1", "order_id": "order-1"}


def _label_refund(kit: Kit) -> dict[str, Any]:
    label = kit.first(shippo.LABEL, _label(kit))
    return {"transaction_id": label.provider_object_id, "tracking_number": label.receipt["tracking_number"], "reason": "order_cancelled"}


def _shiprocket_order(kit: Kit) -> dict[str, Any]:
    shiprocket.seed_pickup_location(kit.tenant, "Studio")
    return {"pickup_location": "Studio", "order_date": "2026-12-11", "payment_method": "Prepaid", "reference": "order-1",
            "customer": {"first_name": "Meera", "last_name": "Iyer", "address": "12 MG Road", "city": "Bengaluru", "pincode": "560001",
                         "state": "Karnataka", "email": "buyer@example.test", "phone": "9876543210"},
            "items": [{"name": "Kurta", "sku": "KURTA-M", "units": 2, "selling_price_minor": 149_900}],
            "length_cm": "30", "breadth_cm": "25", "height_cm": "5", "weight_kg": "0.8"}


def _shiprocket_courier(kit: Kit) -> dict[str, Any]:
    order = kit.first(shiprocket.ORDER, _shiprocket_order(kit))
    return {"order_id": int(order.provider_object_id), "shipment_id": order.receipt["shipment_id"], "courier_id": 901,
            "pickup_postcode": "110001", "delivery_postcode": "560001", "weight_kg": "0.8", "max_freight_minor": 8_000}


def _return(**seed: Any) -> Callable[[Kit], dict[str, Any]]:
    return lambda kit: {"return_id": loop_returns.seed_return(kit.tenant, total="63.30", **seed), "total_minor": 6_330, "currency": "USD"}


def _return_refund(kit: Kit) -> dict[str, Any]:
    return {**_return(outcome="refund", refund="63.30")(kit), "refund_minor": 6_330}


def _return_close(kit: Kit) -> dict[str, Any]:
    return {"return_id": loop_returns.seed_return(kit.tenant, total="12.00"), "reason": "Never sent back"}


def _return_items(kit: Kit) -> dict[str, Any]:
    return_id = loop_returns.seed_return(kit.tenant, total="63.30")
    line = kit.state.objects[f"return:{return_id}"]["line_items"][0]["line_item_id"]
    return {"return_id": return_id, "items": [{"line_item_id": line, "disposition_outcome": "back_to_stock"}]}


def _student(kit: Kit) -> dict[str, Any]:
    teachable.seed_course(kit.tenant, 2_024_001, "Natural dyeing")
    return {"email": "student@example.test", "name": "Ravi Shah", "course_id": 2_024_001, "reference": "sale-1"}


def _student_removal(kit: Kit) -> dict[str, Any]:
    kit.first(teachable.GRANT, _student(kit))
    return {"email": "student@example.test", "course_id": 2_024_001, "reason": "Refunded"}


def _member(kit: Kit) -> dict[str, Any]:
    circle.seed_space(kit.tenant, 4_401)
    circle.seed_person(kit.tenant, "ana@example.test", "Ana")
    return {"email": "ana@example.test", "space_id": 4_401, "reference": "sale-1"}


def _member_removal(kit: Kit) -> dict[str, Any]:
    member = _member(kit)
    kit.first(circle.ADD, member)
    return member


def _newsletter(kit: Kit) -> dict[str, Any]:
    return {"publication_id": beehiiv.seed_publication(kit.tenant), "title": "Weekly drop", "subtitle": "What is new",
            "body_html": "<p>Hello</p>", "content_tags": ["drops"]}


def _newsletter_send(kit: Kit) -> dict[str, Any]:
    draft = _newsletter(kit)
    kit.first(beehiiv.DRAFT, draft)
    post = next(row for key, row in kit.state.objects.items() if key.startswith("post:"))
    return {"publication_id": draft["publication_id"], "post_id": post["id"], "title": "Weekly drop"}


def _article(kit: Kit) -> dict[str, Any]:
    return {"title": "Spring launch", "html": "<p>Hello</p>", "tags": ["News"]}


def _article_publish(kit: Kit) -> dict[str, Any]:
    kit.first(ghost.DRAFT, _article(kit))
    post = next(row for key, row in kit.state.objects.items() if key.startswith("post:"))
    return {"post_id": post["id"], "title": post["title"]}


def _etsy_stock(kit: Kit) -> dict[str, Any]:
    listing = etsy.seed_listing(kit.tenant, [{"sku": "TEE-M", "price": "19.99", "quantity": 5, "size": "M"}])
    return {"listing_id": listing, "sku": "TEE-M", "quantity": 2, "expected_quantity": 5}


def _tiktok_stock(kit: Kit) -> dict[str, Any]:
    product = tiktok_shop.seed_product(kit.tenant, [{"seller_sku": "CAP-RED", "price": "15.00", "stock": {"7001": 12}}])
    return {"product_id": product, "sku_id": kit.state.objects[f"product:{product}"]["skus"][0]["id"], "quantity": 7, "expected_quantity": 12}


def _amazon_stock(kit: Kit) -> dict[str, Any]:
    amazon_sp_api.seed_listing(kit.tenant, "MUG-1", quantity=10)
    return {"sku": "MUG-1", "marketplace_id": "ATVPDKIKX0DER", "quantity": 4, "expected_quantity": 10}


def _product(kit: Kit) -> dict[str, Any]:
    return {"title": "Mug", "vendor": "Studio North", "description_text": "Plain clay mug", "source_evidence": ["https://studio.example.test/mug"]}


def _publication(kit: Kit) -> dict[str, Any]:
    draft = kit.first("shopify.product.create_draft", _product(kit))
    store.activate_product(kit.tenant, draft.provider_object_id)
    return {"product_id": draft.provider_object_id, "publication_id": store.PUBLICATION, "expected_title": "Mug"}


def _fulfilment(kit: Kit) -> dict[str, Any]:
    """A paid order whose parcel the carrier already has."""
    order = store.place_order(kit.tenant, {"gid://shopify/Product/1": 2})
    carrier = Kit(kit.world, replace(BY_ACTION[shippo.LABEL], also=(shippo.SHIPMENT, shipping.DISPATCH)))
    label = carrier.first(shippo.LABEL, {**_label(carrier), "order_id": order["id"]})
    number = label.receipt["tracking_number"]
    shippo.simulate_scan(kit.tenant, number, "TRANSIT")
    sent = shipping_record(kit.world.owner, label_receipt_id=label.receipt_id, fact="dispatch")
    assert sent.verified, (sent.status, sent.reasons)
    with tenant_tx(kit.tenant) as db:
        carrier_name = db.get(gateway.ActionReceipt, sent.receipt_id).readback["carrier"]
    lines = order["fulfillmentOrder"]["lineItems"]["nodes"]
    return {"order_id": order["id"], "fulfillment_order_id": order["fulfillmentOrder"]["id"], "carrier": carrier_name,
            "line_items": [{"id": line["id"], "quantity": line["remainingQuantity"]} for line in lines],
            "tracking_number": number, "shipment_receipt_id": sent.receipt_id}


_STRIPE_PAGE = {"product_name": "Hoodie pre-order", "unit_amount_minor": 6_500, "quantity": 2, "currency": "USD",
                "reference": "order-1", "success_url": "https://shop.example.test/thanks"}
_RAZORPAY_LINK = {"amount_minor": 149_900, "currency": "INR", "description": "Kurta set", "reference": "order-1",
                  "callback_url": "https://shop.example.test/paid"}

SCENARIOS = (
    Scenario("stripe", stripe_connect.CHECKOUT, "POST", r"/v1/checkout/sessions", lambda kit: dict(_STRIPE_PAGE)),
    Scenario("stripe", stripe_connect.REFUND, "POST", r"/v1/refunds", _stripe_refund, also=(stripe_connect.CHECKOUT,)),
    Scenario("paddle", paddle.CHECKOUT, "POST", r"/transactions", _paddle_page),
    Scenario("paddle", paddle.REFUND, "POST", r"/adjustments", _paddle_refund, also=(paddle.CHECKOUT,)),
    Scenario("paddle", paddle.PAUSE, "POST", r"/subscriptions/.+/pause", _subscription()),
    Scenario("paddle", paddle.CANCEL, "POST", r"/subscriptions/.+/cancel", _subscription()),
    Scenario("paddle", paddle.UNDO_CHANGE, "PATCH", r"/subscriptions/.+", _paddle_undo, also=(paddle.PAUSE,)),
    Scenario("razorpay", razorpay.LINK, "POST", r"/v1/payment_links", lambda kit: dict(_RAZORPAY_LINK), currency="INR"),
    Scenario("razorpay", razorpay.REFUND, "POST", r"/v1/payments/.+/refund", _razorpay_refund, also=(razorpay.LINK,), currency="INR"),
    Scenario("calcom", calcom.BOOK, "POST", r"/v2/bookings", _booking),
    Scenario("calcom", calcom.CANCEL, "POST", r"/v2/bookings/.+/cancel", _cancel_booking, also=(calcom.BOOK,)),
    Scenario("calcom", calcom.RESCHEDULE, "POST", r"/v2/bookings/.+/reschedule", _move_booking, also=(calcom.BOOK,)),
    Scenario("klaviyo", klaviyo.DRAFT, "POST", r"/api/campaigns", _campaign),
    Scenario("klaviyo", klaviyo.UPSERT_PROFILE, "POST", r"/api/profile-import", lambda kit: {
        "email": "asha@example.test", "first_name": "Asha", "properties": {"Orders": 2}}, repeat_is_harmless=True),
    Scenario("klaviyo", klaviyo.UNSUBSCRIBE, "POST", r"/api/profile-subscription-bulk-delete-jobs", _unsubscribe, repeat_is_harmless=True,
             settle=klaviyo.process_jobs),
    Scenario("printful", printful.DRAFT, "POST", r"/orders", _printful_draft),
    Scenario("printful", printful.SUBMIT, "POST", r"/orders/.+/confirm", _printful_submit, also=(printful.DRAFT,)),
    Scenario("printify", printify.CREATE, "POST", r"/v1/shops/\d+/orders\.json", _printify_order),
    Scenario("printify", printify.SEND, "POST", r".+/send_to_production\.json", _printify_send, also=(printify.CREATE,)),
    Scenario("cjdropshipping", cj.CREATE, "POST", r".+/order/createOrderV2", _cj_order),
    Scenario("cjdropshipping", cj.PAY, "POST", r".+/pay/payBalance", _cj_pay, also=(cj.CREATE,)),
    Scenario("shippo", shippo.SHIPMENT, "POST", r"/shipments/", _shipment),
    Scenario("shippo", shippo.LABEL, "POST", r"/transactions/", _label, also=(shippo.SHIPMENT,)),
    Scenario("shippo", shippo.LABEL_REFUND, "POST", r"/refunds/", _label_refund, also=(shippo.SHIPMENT, shippo.LABEL)),
    Scenario("shiprocket", shiprocket.ORDER, "POST", r"/v1/external/orders/create/adhoc", _shiprocket_order, currency="INR"),
    Scenario("shiprocket", shiprocket.AWB, "POST", r"/v1/external/courier/assign/awb", _shiprocket_courier, also=(shiprocket.ORDER,),
             currency="INR"),
    Scenario("loop_returns", loop_returns.PROCESS, "POST", r".+/process", _return(), settle=loop_returns.finish_processing,
             stops_when_unsure=True),
    Scenario("loop_returns", loop_returns.PROCESS_WITH_REFUND, "POST", r".+/process", _return_refund, settle=loop_returns.finish_processing,
             stops_when_unsure=True),
    Scenario("loop_returns", loop_returns.CLOSE, "POST", r".+/close", _return_close),
    Scenario("loop_returns", loop_returns.ASSESS, "POST", r".+/dispositioning/assess", _return_items),
    Scenario("teachable", teachable.GRANT, "POST", r"/v1/enroll", _student),
    Scenario("teachable", teachable.REVOKE, "POST", r"/v1/unenroll", _student_removal, also=(teachable.GRANT,)),
    Scenario("circle", circle.ADD, "POST", r"/api/admin/v2/space_members", _member),
    Scenario("circle", circle.REMOVE, "DELETE", r"/api/admin/v2/space_members", _member_removal, also=(circle.ADD,)),
    Scenario("beehiiv", beehiiv.DRAFT, "POST", r"/v2/publications/.+/posts", _newsletter),
    Scenario("beehiiv", beehiiv.PUBLISH, "PATCH", r"/v2/publications/.+/posts/.+", _newsletter_send, also=(beehiiv.DRAFT,)),
    Scenario("ghost", ghost.DRAFT, "POST", r"/ghost/api/admin/posts/", _article),
    Scenario("ghost", ghost.PUBLISH, "PUT", r"/ghost/api/admin/posts/.+", _article_publish, also=(ghost.DRAFT,)),
    Scenario("etsy", etsy.SET_QUANTITY, "PUT", r"/v3/application/listings/\d+/inventory", _etsy_stock, repeat_is_harmless=True),
    Scenario("tiktok_shop", tiktok_shop.SET_INVENTORY, "POST", r".+/inventory/update", _tiktok_stock, repeat_is_harmless=True),
    Scenario("amazon_sp_api", amazon_sp_api.SET_QUANTITY, "PATCH", r"/listings/.+", _amazon_stock, repeat_is_harmless=True),
    # A Shopify request is named by its operation. A missing product or fulfilment may only be slow to appear, so Gluons stops.
    Scenario("shopify", "shopify.product.create_draft", "POST", "/GluonsStageProduct", _product, stops_when_unsure=True),
    Scenario("shopify", "shopify.product.publish", "POST", "/GluonsPublishProduct", _publication, also=("shopify.product.create_draft",)),
    Scenario("shopify", "shopify.fulfillment.create", "POST", "/GluonsRecordFulfillment", _fulfilment, stops_when_unsure=True),
)
BY_ACTION = {scenario.action: scenario for scenario in SCENARIOS}


def ready(world: Any, scenario: Scenario) -> tuple[Kit, dict[str, Any]]:
    kit = Kit(world, scenario)
    payload = scenario.prepare(kit)
    kit.notes["before"] = kit.writes()
    return kit, payload


def settle(kit: Kit, action: gateway.ActionRequest, result: gateway.ActionResult, *, rounds: int = 6) -> gateway.ActionResult:
    """What the worker does: ask again while the answer is `retry`."""
    for _ in range(rounds):
        if result.status != "retry":
            break
        if kit.scenario.settle:
            kit.scenario.settle(kit.tenant)
        result = gateway.execute(action)
    return result
