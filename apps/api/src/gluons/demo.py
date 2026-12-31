"""Local demo workspace: a fictional t-shirt brand built through the real discovery, plan and simulator paths.

Everything here is labelled. Connections are offline simulators, updates are marked as demo data,
and no provider, model or payment is contacted. The demo refuses to run outside local and test.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from gluons import discovery_sessions, events, identity
from gluons.archetypes import materializer, storefront
from gluons.config import get_settings
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import Automation, LaunchPlan, Notification, Organization, User
from gluons.db.session import public_tx, tenant_tx
from gluons.providers import accounts
from gluons.question_chains import get_chains
from gluons.runtime import lifecycle

log = logging.getLogger(__name__)

DEMO_EMAIL = "demo@northline.example"
DEMO_NAME = "Maya Chen"
DEMO_BUSINESS = "Northline Tees"
ARCHETYPE = "print_on_demand_merch"
SIMULATED_PROVIDERS = ("printful", "stripe", "shippo", "klaviyo")
LABEL = "Demo data"

# The owner's discovery answers, by question field. Anything unlisted takes the first offered choice.
ANSWERS: dict[str, Any] = {
    "primary_intent": "known_idea", "known_archetype": ARCHETYPE, "country": "US", "target_market": "domestic",
    "pod_partner": "printful", "primary_channel": "shopify", "payment_processor": "stripe",
}

# One sample week of the shop, oldest first. Minutes are how long ago each happened; `orders` and `shirts` price themselves.
WEEK: tuple[dict[str, Any], ...] = (
    {"minutes": 8700, "kind": "plan_ready", "title": "Your launch plan is ready",
     "body": "12 steps over 30 days. Gluons handles 5, you decide 5, and 2 are yours to do.", "link": "/blueprint"},
    {"minutes": 8500, "kind": "connection_ready", "title": "Printful connected",
     "body": "Gluons read your catalog: 14 blanks available. Nothing was changed.", "link": "/profile"},
    {"minutes": 7200, "kind": "draft_ready", "title": "Returns policy drafted",
     "body": "Custom-goods wording that keeps fault replacement rights. Ready for your review.", "link": "/blueprint"},
    {"minutes": 6100, "kind": "order_received", "title": "First order: 2 Night Owl tees", "designs": ("night_owl",), "orders": 1, "shirts": 2,
     "body": "{total} paid through Stripe. Printful prints and ships it.", "link": "/live"},
    {"minutes": 4500, "kind": "order_received", "title": "2 more orders", "orders": 2, "shirts": 2,
     "body": "{total} today. Both are at the printer.", "link": "/live"},
    {"minutes": 3000, "kind": "order_received", "title": "3 orders today", "orders": 3, "shirts": 3,
     "body": "{total}. Night Owl is still the favourite.", "link": "/live"},
    {"minutes": 1560, "kind": "order_received", "title": "Best day yet: 6 orders", "orders": 6, "shirts": 7,
     "body": "{total}, most of it from the Night Owl post.", "link": "/live"},
    {"minutes": 180, "kind": "social_drafts", "title": "3 posts ready for the Night Owl drop", "designs": ("night_owl", "slow_tide", "day_one"),
     "body": "Captions for Instagram and TikTok. Nothing goes out until you approve.", "link": "/live"},
    {"minutes": 95, "kind": "order_received", "title": "4 orders this morning", "orders": 4, "shirts": 5,
     "body": "{total}. Gluons is tracking every label.", "link": "/live"},
    {"minutes": 35, "kind": "shipping_exception", "severity": "warning", "title": "One package is running late",
     "body": "Order #1042 hasn't moved for 3 days. Gluons drafted a note to the customer for you to send.", "link": "/live"},
    {"minutes": 12, "kind": "cost_drift", "severity": "action", "title": "Night Owl costs more to print now", "designs": ("night_owl",),
     "body": "The blank went from ${old_cost} to ${new_cost}. At ${price} your margin is {margin}%, under your {floor}% floor.", "link": "/live"},
)
NEW_SHIRT_COST = Decimal("13.95")


def _post(event: dict[str, Any], plan_id: str | None) -> tuple[str, events.Facts]:
    """Fill a sample post's figures from the same price and margin rules the store preview uses."""
    floor = storefront.DEFAULT_FLOOR
    price, raised = storefront.price_for(floor), storefront.price_for(floor, NEW_SHIRT_COST)
    designs = list(event.get("designs", ()))
    if "shirts" in event:
        total = price * event["shirts"]
        return event["body"].format(total=f"${total:.0f}"), events.Facts(sample=True, amount=str(total), currency="USD", orders=event["orders"], designs=designs)
    if event["kind"] != "cost_drift":
        return event["body"], events.Facts(sample=True, designs=designs)
    choices = [] if plan_id is None else [
        events.Choice(id="raise_price", label=f"Raise to ${raised:.0f}",
                      done=f"Night Owl is ${raised:.0f} in your store preview. You keep {storefront.margin(raised, NEW_SHIRT_COST):.0f}%.",
                      sets_price=events.SetPrice(launch_plan_id=plan_id, product="night_owl", amount=str(raised))),
        events.Choice(id="keep_price", label=f"Keep ${price:.0f}", done=f"Night Owl stays at ${price:.0f}. You keep {storefront.margin(price, NEW_SHIRT_COST):.0f}%.")]
    body = event["body"].format(old_cost=storefront.SHIRT_COST, new_cost=NEW_SHIRT_COST, price=f"{price:.0f}",
                                margin=f"{storefront.margin(price, NEW_SHIRT_COST):.0f}", floor=f"{floor:.0f}")
    return body, events.Facts(sample=True, choices=choices, designs=designs)


def _allowed() -> None:
    if get_settings().env not in {"local", "test", "demo"}:
        raise GluonsError("DEMO_UNAVAILABLE", "The demo workspace only runs locally or in the public demo.", status=404)


def isolated() -> bool:
    """The public demo gives every visitor a separate owner and business, so nobody sees anyone else's."""
    return get_settings().env == "demo"


def _ensure_owner(email: str = DEMO_EMAIL) -> tuple[str, str, bool]:
    """Return the demo user id, its business id and whether either was just created."""
    with public_tx() as session:
        user = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if user is None:
            user = User(id=new_id("usr"), email=email, password_hash=None, display_name=DEMO_NAME,
                        email_verified_at=utcnow())
            session.add(user)
            session.flush()
        user_id = user.id
    for org in identity.list_organizations(user_id):
        if org["name"] == DEMO_BUSINESS:
            return user_id, org["id"], False
    return user_id, identity.create_organization(user_id, DEMO_BUSINESS, industry="apparel", country="US"), True


def _value(question: dict[str, Any], field: str | None) -> Any:
    choices = [choice["id"] for choice in question.get("choices") or []]
    wanted = ANSWERS.get(field or "")
    if question["input_type"] == "multi_choice":
        return choices[: max(1, question.get("min_selected") or 1)]
    if question["input_type"] == "text":
        return wanted or question.get("suggested_value") or "US"
    if question["input_type"] == "number":
        return wanted if wanted is not None else (question.get("min") or 1)
    if question["input_type"] == "boolean":
        return True if wanted is None else wanted
    return wanted if wanted in choices else choices[0]


def _run_discovery(principal) -> dict[str, Any]:
    state = discovery_sessions.start(principal, archetype_id=None)
    chains = get_chains()
    for _ in range(60):
        question = state.get("question")
        if state["status"] != "in_progress" or question is None:
            break
        chain = chains.get(state["chain"]["id"])
        field = chain.question(question["id"]).field
        value = _value(question, field)
        state = discovery_sessions.answer(principal, state["discovery_session_id"], question_id=question["id"],
                                          value=value, expected_version=state["version"])
        if state["status"] == "acknowledgement_required":
            state = discovery_sessions.answer(principal, state["discovery_session_id"], question_id=question["id"],
                                              value=value, expected_version=state["version"],
                                              acknowledge=state["pending_acknowledgement"])
    if state["status"] != "ready_to_materialize":
        raise GluonsError("DEMO_DISCOVERY_INCOMPLETE", f"Discovery stopped at {state['status']}.", status=500)
    return materializer.materialize(principal, state["discovery_session_id"])


def _start_shadow_trials(principal) -> None:
    """Shadow trials run each paused automation against live events with zero external writes."""
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        ready = [(row.id, row.version) for row in session.scalars(select(Automation).where(Automation.status == "ready"))]
    for automation_id, version in ready:
        try:
            lifecycle.start_trial(principal, automation_id, "shadow", version)
        except GluonsError as exc:
            log.info("demo trial not started for %s: %s", automation_id, exc.code)


def _post_updates(tenant_id: str) -> None:
    now = utcnow()
    with tenant_tx(tenant_id) as session:
        plan_id = session.scalar(select(LaunchPlan.id).where(LaunchPlan.archetype_id.in_(storefront.PRINTED_SHIRTS))
                                 .order_by(LaunchPlan.created_at.desc()).limit(1))
        for event in WEEK:
            body, facts = _post(event, plan_id)
            before = set(session.scalars(select(Notification.id).where(Notification.tenant_id == tenant_id)))
            events.notify(session, tenant_id, kind=event["kind"], title=event["title"], body=f"{body} ({LABEL})",
                          severity=event.get("severity", "info"), link=event["link"], facts=facts)
            session.flush()
            row = session.scalar(select(Notification).where(Notification.tenant_id == tenant_id, Notification.id.not_in(before),
                                                            Notification.kind == event["kind"]))
            row.created_at = now - timedelta(minutes=event["minutes"])
            if event["minutes"] > 1440:
                row.read_at = row.created_at  # Only the last day is new to the owner.
        org = session.get(Organization, tenant_id)
        if org is not None:
            org.timezone = "America/Los_Angeles"


def _seed(user_id: str, tenant_id: str, session_id: str) -> None:
    """Fill the demo business. Every step is skipped when already done, so reruns change nothing."""
    principal = identity.principal_for_user(user_id, tenant_id, session_id)
    for provider in SIMULATED_PROVIDERS:
        accounts.connect_simulator(principal, provider)
    if not any(item["status"] == "materialized" for item in discovery_sessions.list_sessions(principal)):
        _run_discovery(principal)
    _start_shadow_trials(principal)
    with tenant_tx(tenant_id) as session:
        posted = session.scalar(select(Notification.id).where(Notification.body.like(f"%({LABEL})")).limit(1))
    if posted is None:
        _post_updates(tenant_id)


def add_samples(principal) -> dict[str, Any]:
    """Fill the owner's own workspace with labelled sample updates, simulator connections and shadow trials.

    For rehearsals in staging and local: an owner who just built a plan in chat can show Live and
    Feed with something in them. Production refuses, so real workspaces never hold made-up activity.
    """
    if get_settings().env == "production":
        raise GluonsError("SAMPLES_UNAVAILABLE", "Sample data is not available in production.", status=404)
    if principal.role.value != "owner":
        raise GluonsError("FORBIDDEN", "Only the business owner can add sample data.", status=403)
    for provider in SIMULATED_PROVIDERS:
        accounts.connect_simulator(principal, provider)
    _start_shadow_trials(principal)
    with tenant_tx(principal.tenant_id) as session:
        posted = session.scalar(select(Notification.id).where(Notification.body.like(f"%({LABEL})")).limit(1))
    if posted is None:
        _post_updates(principal.tenant_id)
    return {"label": LABEL, "providers": list(SIMULATED_PROVIDERS), "added_updates": posted is None}


def sign_in(*, ip: str | None = None, user_agent: str | None = None) -> identity.IssuedSession:
    """Issue a session for the demo owner, local only, so the demo opens with one click."""
    _allowed()
    if not get_settings().demo_mode:
        raise GluonsError("DEMO_UNAVAILABLE", "Start Gluons with the demo runner to use the demo account.", status=404)
    email = f"visitor-{new_id('v')[2:]}@demo.gluons.example" if isolated() else DEMO_EMAIL
    user_id, tenant_id, _ = _ensure_owner(email)
    with public_tx() as session:
        user = session.get(User, user_id)
        assert user is not None
        issued = identity._create_session(session, user, ip, user_agent, authentication_method="demo")
    identity.select_organization(issued.session_id, user_id, tenant_id)
    _seed(user_id, tenant_id, issued.session_id)
    return issued
