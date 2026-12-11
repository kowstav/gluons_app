"""What Gluons knows about each provider it can recommend.

A catalog entry is a recommendation and a label, never a capability claim. Whether Gluons can
act on a provider is computed from the action registry: a provider with no registered connector
is shown as recommendation-only, whatever an archetype or a model says about it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from gluons.setup_guidance import SETUP_AREAS

ProviderKind = Literal["native", "connector", "bridge", "simulator_only", "recommendation_only"]
AuthKind = Literal[
    "existing_flow", "oauth2", "oauth2_pkce", "api_key", "key_pair", "login_jwt", "admin_jwt", "app_signature",
    "bridge_secret", "none",
]

# Providers whose connection flows predate this catalog. Their flows live in `connections/`.
NATIVE_PROVIDERS = frozenset({"gmail", "whatsapp_business", "shopify", "elevenlabs", "erpnext"})


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    display_name: str
    areas: tuple[str, ...]
    kind: ProviderKind
    auth: AuthKind
    regions: tuple[str, ...] = ("global",)
    # Shown verbatim next to the provider wherever it is offered.
    notice: str | None = None
    webhooks: bool = True
    tags: tuple[str, ...] = field(default_factory=tuple)

    def view(self) -> dict:
        return {
            "id": self.id, "display_name": self.display_name, "areas": list(self.areas), "kind": self.kind,
            "auth": self.auth, "regions": list(self.regions), "notice": self.notice, "webhooks": self.webhooks,
            "connector_available": connector_available(self.id), "simulator_available": simulator_available(self.id),
            "live_connection": live_connection(self.id),
        }


_ENTRIES = (
    # Existing native flows.
    ProviderInfo("gmail", "Gmail", ("email_and_messages",), "native", "existing_flow"),
    ProviderInfo("whatsapp_business", "WhatsApp Business Platform", ("email_and_messages",), "native", "existing_flow"),
    ProviderInfo("shopify", "Shopify", ("web_and_storefront", "marketplaces"), "native", "existing_flow"),
    ProviderInfo("elevenlabs", "ElevenLabs voice", ("phone_calls",), "native", "existing_flow"),
    ProviderInfo("erpnext", "ERPNext", ("business_records",), "native", "existing_flow"),
    # Tier 1: money, intake, tax and messaging.
    ProviderInfo("stripe", "Stripe (Connect)", ("receive_payments",), "connector", "oauth2"),
    ProviderInfo("paddle", "Paddle (merchant of record)", ("receive_payments",), "connector", "api_key"),
    # Lemon Squeezy stopped new sign-ups in November 2026 and shuts down on March 31, 2027 (checked
    # 2026-12-11). Its signed events can still arrive for an existing seller; nothing is recommended to it.
    ProviderInfo("lemon_squeezy", "Lemon Squeezy (closing)", ("receive_payments",), "recommendation_only", "none",
                 notice="Lemon Squeezy: closed to new sign-ups; payments stop on March 31, 2027. Gluons will not connect to it. Existing sellers should plan a move before then."),
    ProviderInfo("razorpay", "Razorpay", ("receive_payments",), "connector", "key_pair", regions=("IN",)),
    ProviderInfo("calcom", "Cal.com", ("bookings_and_scheduling",), "connector", "oauth2"),
    ProviderInfo("klaviyo", "Klaviyo", ("email_and_messages",), "connector", "oauth2"),
    # Tier 2: print on demand, dropshipping, returns, logistics and courses.
    ProviderInfo("printful", "Printful", ("shipping_and_fulfillment",), "connector", "oauth2"),
    ProviderInfo("printify", "Printify", ("shipping_and_fulfillment",), "connector", "oauth2"),
    ProviderInfo("cjdropshipping", "CJdropshipping", ("shipping_and_fulfillment",), "connector", "api_key"),
    ProviderInfo("loop_returns", "Loop Returns", ("shipping_and_fulfillment",), "connector", "api_key"),
    ProviderInfo("shiprocket", "Shiprocket", ("shipping_and_fulfillment",), "connector", "login_jwt", regions=("IN",)),
    ProviderInfo("shippo", "Shippo", ("shipping_and_fulfillment",), "connector", "oauth2"),
    # Teachable's school API takes an API key; its OAuth API acts for a signed-in student (checked 2026-12-11).
    ProviderInfo("teachable", "Teachable", ("courses_and_community",), "connector", "api_key"),
    ProviderInfo("circle", "Circle", ("courses_and_community",), "connector", "api_key"),
    ProviderInfo("skool_manual_bridge", "Skool (Zapier bridge)", ("courses_and_community",), "bridge", "bridge_secret",
                 notice="Skool: Zapier Bridge Only — No REST API. Gluons records bridged events; it cannot enroll or revoke members."),
    # Tier 3: creator media and marketplaces.
    ProviderInfo("beehiiv", "beehiiv", ("email_and_messages",), "connector", "oauth2"),
    ProviderInfo("ghost", "Ghost", ("email_and_messages", "web_and_storefront"), "connector", "admin_jwt"),
    ProviderInfo("etsy", "Etsy", ("marketplaces",), "connector", "oauth2_pkce",
                 notice="Etsy: commercial app review is required before connecting more than the developer's own test shops."),
    ProviderInfo("tiktok_shop", "TikTok Shop", ("marketplaces",), "connector", "app_signature",
                 notice="TikTok Shop: Partner Center app review is required before production shops can authorize."),
    # Release 1 keeps AWS out of scope: Amazon is exercised only in the GitHub simulator (gpt_task.md A.5).
    ProviderInfo("amazon_sp_api", "Amazon (simulation only)", ("marketplaces",), "simulator_only", "none", webhooks=False,
                 notice="Amazon: simulation only in this release. Gluons does not connect to Amazon seller accounts or use AWS; Amazon stock and orders run in the offline simulator."),
    # Recommended tools Gluons cannot act on. They appear so a plan can name them honestly.
    ProviderInfo("resend", "Resend", ("email_and_messages",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("twilio_sms", "Twilio SMS", ("email_and_messages",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("slack", "Slack", ("alerts_and_escalations",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("telegram", "Telegram", ("alerts_and_escalations",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("notion", "Notion", ("business_records", "documents_and_data"), "recommendation_only", "none", webhooks=False),
    ProviderInfo("google_drive", "Google Drive", ("documents_and_data",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("recharge", "Recharge subscriptions", ("receive_payments",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("zendesk", "Zendesk", ("email_and_messages",), "recommendation_only", "none", webhooks=False),
    ProviderInfo("local_courier", "Local courier or self-delivery", ("shipping_and_fulfillment",), "recommendation_only", "none",
                 webhooks=False),
)
PROVIDERS: dict[str, ProviderInfo] = {entry.id: entry for entry in _ENTRIES}


def get(provider_id: str) -> ProviderInfo | None:
    return PROVIDERS.get(provider_id)


def connector_available(provider_id: str) -> bool:
    """True only when code can act on this provider through the gateway."""
    if provider_id in NATIVE_PROVIDERS:
        return True
    from gluons.actions import _CONNECTORS
    from gluons.connectors import load_all

    load_all()
    return any(provider == provider_id for provider, _ in _CONNECTORS)


def live_connection(provider_id: str) -> bool:
    """True only when an owner can connect a real account: a native provider, or a key connection this
    deployment has switched on. Having actions never implies a real account can be used."""
    from gluons.connections import keyed

    return provider_id in NATIVE_PROVIDERS or keyed.enabled(provider_id)


def simulator_available(provider_id: str) -> bool:
    from gluons.providers import simulator

    return simulator.supports(provider_id)


def by_area() -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {area: [] for area in SETUP_AREAS}
    for entry in _ENTRIES:
        for area in entry.areas:
            grouped[area].append(entry.id)
    return grouped


def check_consistency() -> list[str]:
    problems = []
    for entry in _ENTRIES:
        for area in entry.areas:
            if area not in SETUP_AREAS:
                problems.append(f"{entry.id} names unknown setup area {area}")
    return problems
