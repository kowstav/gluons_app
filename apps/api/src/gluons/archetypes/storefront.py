"""The shop a plan would open with, shown before anything is connected or published.

Prices follow the plan's own margin floor from planning estimates of what one shirt costs. Nothing here
contacts a provider: a published listing still needs a connected store, a sample and the owner's approval.
"""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from gluons.db.models import LaunchPlan

# Only businesses whose first products are printed shirts have an honest picture to show.
PRINTED_SHIRTS = frozenset({"print_on_demand_merch", "clothing_streetwear_brand"})
SHIRT_COST = Decimal("12.80")   # Planning estimate for a printed Bella+Canvas 3001.
SHIPPING = Decimal("5.50")      # Planning estimate for one domestic parcel.
CARD_RATE, CARD_FIXED = Decimal("0.029"), Decimal("0.30")
DEFAULT_FLOOR = Decimal("30")
PRICE_ENDINGS = (2, 5, 9)
DESIGNS = (("night_owl", "Night Owl tee", "Black"), ("slow_tide", "Slow Tide tee", "Natural"), ("day_one", "Day One tee", "Forest"))
CENT = Decimal("0.01")


def margin(price: Decimal, shirt_cost: Decimal = SHIRT_COST) -> Decimal:
    """Percent of the price left after the shirt, the parcel and the card fee."""
    left = price - shirt_cost - SHIPPING - (price * CARD_RATE + CARD_FIXED)
    return (left / price * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)


def price_for(floor_pct: Decimal, shirt_cost: Decimal = SHIRT_COST) -> Decimal:
    """The lowest familiar whole-dollar price that keeps the margin at or above the floor."""
    share = 1 - CARD_RATE - floor_pct / 100
    if share <= 0:
        raise ValueError("No price can keep that margin after card fees.")
    price = math.ceil((shirt_cost + SHIPPING + CARD_FIXED) / share)
    while price % 10 not in PRICE_ENDINGS:
        price += 1
    return Decimal(price).quantize(CENT)


def preview(plan: LaunchPlan, business: str) -> dict[str, Any] | None:
    if plan.archetype_id not in PRINTED_SHIRTS:
        return None
    floor = Decimal(str(plan.state.get("guardrails", {}).get("min_gross_margin_pct") or DEFAULT_FLOOR))
    suggested, chosen = price_for(floor), plan.state.get("storefront_prices", {})
    products = []
    for design, name, colour in DESIGNS:
        price = Decimal(chosen.get(design, suggested))
        products.append({"id": design, "name": name, "colour": colour, "price": str(price), "margin_pct": str(margin(price)),
                         "price_source": "owner" if design in chosen else "margin_floor"})
    return {"launch_plan_id": plan.id, "name": business, "status": "preview", "published": False, "currency": "USD",
            "products": products, "estimated_costs": {"shirt": str(SHIRT_COST), "shipping": str(SHIPPING)}, "margin_floor_pct": str(floor), "basis": "planning_estimate",
            "note": "Sample designs and estimated costs. Nothing is published until you connect your store and approve it."}


def set_price(plan: LaunchPlan, design: str, price: str) -> None:
    """Keep the owner's price for one shirt. It changes this preview, never a live listing."""
    if design not in {item[0] for item in DESIGNS}:
        raise ValueError(f"Unknown design {design}")
    amount = Decimal(price).quantize(CENT)
    if not 1 <= amount <= 1000:
        raise ValueError("A shirt price must be between 1 and 1000.")
    plan.state = {**plan.state, "storefront_prices": {**plan.state.get("storefront_prices", {}), design: str(amount)}}
