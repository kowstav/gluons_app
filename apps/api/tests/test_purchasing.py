"""Order, delivery and invoice must agree before anything may be paid, and Gluons pays nothing."""
from __future__ import annotations

import pytest

from gluons import approvals, launch
from gluons.commerce import purchasing, service
from gluons.core import GluonsError
from gluons.db.session import tenant_tx
from helpers import World


class Buying:
    def __init__(self, world):
        self.world, self.owner = world, world.owner
        self.plan_id = launch.create_plan(world.owner, goal="Sell mugs")["id"]
        self.supplier_id = service.add_supplier(world.owner, plan_id=self.plan_id, name="Clay Works", email="sales@clay.example.com",
                                                source_url="https://clay.example.com/quote")["id"]

    def order(self, *, approve: bool = True, ref: str = "Quote 7", **changes) -> str:
        fields = {"supplier_id": self.supplier_id, "document_ref": ref, "currency": "USD", "shipping_minor": 1_000,
                  "lines": [{"sku": "MUG", "quantity": 10, "unit_cost_minor": 400}, {"sku": "BOWL", "quantity": 5, "unit_cost_minor": 600}], **changes}
        drafted = purchasing.draft(self.owner, purchasing.Purchase(**fields))
        if approve:
            with tenant_tx(self.world.tenant_id, self.world.user_id) as db:
                approvals.decide(db, self.owner, drafted["approval_id"], "approve")
        return drafted["purchase_id"]

    def deliver(self, purchase: str, ref: str = "Note 1", **counts) -> dict:
        lines = [{"sku": sku, "quantity": count} for sku, count in counts.items()]
        return purchasing.record(self.owner, purchase, "delivery", purchasing.Delivery(document_ref=ref, lines=lines))

    def bill(self, purchase: str, number: str = "INV-1", *, prices=None, shipping: int = 1_000, tax: int = 0, off: int = 0, currency: str = "USD",
             ref: str | None = None, **counts) -> dict:
        prices = {"MUG": 400, "BOWL": 600, **(prices or {})}
        lines = [{"sku": sku, "quantity": count, "unit_cost_minor": prices[sku]} for sku, count in counts.items()]
        total = sum(line["quantity"] * line["unit_cost_minor"] for line in lines) + shipping + tax + off
        return purchasing.record(self.owner, purchase, "invoice", purchasing.Invoice(
            document_ref=ref or number, number=number, currency=currency, lines=lines, shipping_minor=shipping, tax_minor=tax, total_minor=total))


def _code(call) -> str:
    with pytest.raises(GluonsError) as error:
        call()
    return error.value.code


def test_goods_ordered_received_and_billed_as_agreed_may_be_paid_by_the_owner(world):
    buying = Buying(world)
    purchase = buying.order()
    assert purchasing.match(world.owner, purchase)["status"] == "waiting_for_delivery"
    assert buying.deliver(purchase, MUG=10, BOWL=2)["status"] == "waiting_for_invoice"
    part = buying.bill(purchase, MUG=10)
    assert part["status"] == "partly_matched" and part["payable_minor"] == 5_000
    buying.deliver(purchase, "Note 2", BOWL=3)
    done = buying.bill(purchase, "INV-2", shipping=0, BOWL=5)
    assert done["status"] == "matched" and done["payable_minor"] == done["ordered_total_minor"] == 8_000
    assert done["paid_by_gluons"] is False


@pytest.mark.parametrize(("bill", "words"), [
    ({"MUG": 11}, "billed for more than arrived"),
    ({"MUG": 10, "prices": {"MUG": 450}}, "different price"),
    ({"MUG": 10, "shipping": 1_500}, "shipping charge is higher"),
    ({"MUG": 10, "tax": 300}, "adds tax"),
    ({"MUG": 10, "off": 1}, "does not add up"),
    ({"MUG": 10, "currency": "EUR"}, "in EUR"),
    ({"MUG": 10, "PLATE": 1, "prices": {"PLATE": 100}}, "not ordered"),
])
def test_any_difference_stops_the_whole_payment(world, bill, words):
    buying = Buying(world)
    purchase = buying.order()
    buying.deliver(purchase, MUG=10, BOWL=5)
    result = buying.bill(purchase, **bill)
    assert result["status"] == "needs_review" and result["payable_minor"] == 0
    assert any(words in problem for problem in result["problems"])


def test_an_invoice_counts_once_even_on_another_order(world):
    buying = Buying(world)
    first, second = buying.order(), buying.order(ref="Quote 8")
    buying.deliver(first, MUG=10, BOWL=5)
    buying.bill(first, MUG=10, BOWL=5)
    assert _code(lambda: buying.bill(first, " inv-1 ", ref="Copy", MUG=10)) == "DUPLICATE_INVOICE"
    assert _code(lambda: buying.bill(second, "INV-1", ref="Other", MUG=10)) == "DUPLICATE_INVOICE"
    assert _code(lambda: buying.deliver(first, MUG=10)) == "CONFLICT"


def test_nothing_counts_before_the_owner_approves_and_others_cannot_look(world):
    buying = Buying(world)
    purchase = buying.order(approve=False)
    assert purchasing.match(world.owner, purchase)["status"] == "waiting_for_owner"
    assert _code(lambda: buying.deliver(purchase, MUG=1)) == "CONFLICT"
    assert _code(lambda: purchasing.match(World.create().owner, purchase)) == "NOT_FOUND"


def test_extra_and_surplus_goods_are_named(world):
    buying = Buying(world)
    purchase = buying.order()
    result = buying.deliver(purchase, MUG=12, PLATE=1)
    assert result["status"] == "needs_review" and len(result["problems"]) == 2
