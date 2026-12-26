"""Owner key connections for providers whose connectors authenticate with an API key.

The owner pastes the key in Gluons Web, never in a chat. Gluons makes one read-only request to the
provider's own identity or listing endpoint, using the connector's `ProviderAPI`, so the same host,
headers and guarded client apply. It then stores the key in the vault and asks the owner to confirm
the account. Connecting grants nothing: acting still needs a signed owner policy.

Some providers offer no identity endpoint for an API key: Printify, Shippo, Shiprocket, Teachable,
Razorpay and Loop Returns. For these the account id is either the key's own public part or a hash of
the credential, and the display says so. For Razorpay and Loop the connection cannot vouch for the
account id that webhooks name, so it records `webhook_account_id: None` and the ingress relies on the
per-account webhook secret instead.

Etsy is the one two-stage provider: the key is the owner's own Etsy app, and the shop is then
authorized through Etsy's OAuth consent page (see `etsy_oauth`).

A provider is offered only when the deployment lists it in `GLUONS_KEYED_PROVIDERS`, after its first
sandbox or test-account proof. Facts are recorded in docs/research/provider_connectors_current.md.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from gluons.actions import ConnectorContext, ProviderError
from gluons.config import get_settings
from gluons.core import GluonsError, count, fingerprint, validation_failed
from gluons.providers import simulator
from gluons.providers.http import ProviderAPI


@dataclass(frozen=True)
class KeyField:
    name: str
    label: str
    pattern: str
    secret: bool = True
    optional: bool = False
    hint: str = ""

    def view(self) -> dict[str, Any]:
        return {"name": self.name, "label": self.label, "secret": self.secret, "optional": self.optional, "hint": self.hint}


@dataclass(frozen=True)
class Identity:
    account_id: str
    display: str
    environment: str
    credentials: dict[str, str]
    metadata: dict[str, Any] = field(default_factory=dict)
    # None means the provider does not report the key's permissions; the connector's declared scopes apply.
    scopes: list[str] | None = None
    detail: str = ""


Identify = Callable[[dict[str, str], ConnectorContext], Identity]


@dataclass(frozen=True)
class KeyedProvider:
    provider: str
    title: str
    fields: tuple[KeyField, ...]
    # None for an OAuth provider, whose identity is read after the owner approves on the provider's page.
    identify: Identify | None
    instructions: str
    revoke_where: str
    oauth: bool = False

    def view(self) -> dict[str, Any]:
        view = {"title": self.title, "fields": [f.view() for f in self.fields], "instructions": self.instructions, "oauth": self.oauth}
        if self.oauth:
            from gluons.connections import etsy_oauth

            view["redirect_uri"] = etsy_oauth.callback_url()
        return view


KEYED: dict[str, KeyedProvider] = {}


def _register(provider: KeyedProvider) -> None:
    KEYED[provider.provider] = provider


def enabled(provider: str) -> bool:
    """Built and switched on for this deployment."""
    listed = {name.strip() for name in get_settings().keyed_providers.split(",") if name.strip()}
    return provider in KEYED and provider in listed


def get(provider: str) -> KeyedProvider | None:
    return KEYED.get(provider)


def clean(provider: KeyedProvider, raw: dict[str, Any]) -> dict[str, str]:
    """Only the declared fields, each matching its pattern. Simulator credentials are refused."""
    unknown = set(raw) - {f.name for f in provider.fields}
    if unknown:
        raise validation_failed("Unexpected credential fields.", field=sorted(unknown)[0])
    values: dict[str, str] = {}
    for spec in provider.fields:
        value = raw.get(spec.name)
        value = value.strip() if isinstance(value, str) else value
        if value in (None, ""):
            if spec.optional:
                continue
            raise validation_failed(f"Enter the {spec.label}.", field=spec.name)
        if not isinstance(value, str) or not re.fullmatch(spec.pattern, value):
            raise validation_failed(f"The {spec.label} is not in the form {provider.title} issues.", field=spec.name)
        if value.startswith(simulator.SIM_PREFIX):
            raise validation_failed("Simulator credentials connect from the providers page, not here.", field=spec.name)
        values[spec.name] = value
    return values


def failure(title: str, exc: ProviderError) -> GluonsError:
    """What the owner sees when a provider refuses or cannot be reached. Provider text is never echoed for refusals."""
    if exc.kind == "auth":
        return GluonsError("PROVIDER_CREDENTIALS_INVALID",
                           f"{title} refused this key. Check the key and the permissions it was given.", status=409)
    if exc.kind == "permanent":
        return GluonsError("PROVIDER_IDENTITY_UNVERIFIED", f"{title} did not confirm the account: {exc}", status=409)
    return GluonsError("EXTERNAL_UNAVAILABLE", f"{title} could not be reached. Try again shortly.", status=502)


def checked(provider: KeyedProvider, found: Identity) -> Identity:
    if found.environment not in ("production", "sandbox") or not found.account_id or len(found.account_id) > 200:
        raise GluonsError("PROVIDER_IDENTITY_UNVERIFIED", f"{provider.title} did not confirm the account.", status=409)
    return found


def identify(provider: KeyedProvider, values: dict[str, str], *, tenant_id: str, transport: Any = None) -> Identity:
    if provider.identify is None:
        raise GluonsError("PROVIDER_IDENTITY_UNVERIFIED", f"{provider.title} is connected through its consent page.", status=409)
    environment = "production"
    ctx = ConnectorContext(tenant_id=tenant_id, connection_id=None, provider=provider.provider, environment=environment,
                           external_account_id=None, metadata={}, credentials=lambda: dict(values), transport=transport)
    try:
        found = provider.identify(values, ctx)
    except ProviderError as exc:
        raise failure(provider.title, exc) from exc
    return checked(provider, found)


def _with_env(ctx: ConnectorContext, environment: str, **changes: Any) -> ConnectorContext:
    from dataclasses import replace

    return replace(ctx, environment=environment, **changes)


def _read(api: ProviderAPI, ctx: ConnectorContext, path: str, **kwargs: Any) -> Any:
    return api.call(ctx, "GET", path, read_only=True, **kwargs)


def _unverified(message: str) -> ProviderError:
    return ProviderError("permanent", message)


def _key_hash(provider: str, secret: str) -> str:
    """An account id for providers with no identity endpoint: a hash of the credential, never the credential."""
    return f"key:{fingerprint({'provider': provider, 'credential': secret})[:32]}"


def _short(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split())
    return value[:limit]


# --- Paddle ------------------------------------------------------------------------------------

def _paddle(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.paddle import PADDLE

    key = values["api_key"]
    environment = "production" if key.startswith("pdl_live_") else "sandbox"
    root = _read(PADDLE, _with_env(ctx, environment), "/") or {}
    data = root.get("data") if isinstance(root, dict) else None
    caller = data.get("caller") if isinstance(data, dict) else None
    account = caller.get("account") if isinstance(caller, dict) else None
    api = data.get("api") if isinstance(data, dict) else None
    if not isinstance(account, dict) or not re.fullmatch(r"slr_[a-z0-9]{26}", str(account.get("id", ""))):
        raise ProviderError("auth", "Paddle did not recognise this key.")
    if not isinstance(api, dict) or api.get("environment") != environment:
        raise _unverified("the key's environment does not match Paddle's answer.")
    permissions = caller.get("permissions") if isinstance(caller, dict) else None
    scopes = sorted({p for p in permissions if isinstance(p, str)}) if isinstance(permissions, list) else []
    return Identity(account["id"], _short(account.get("name")) or account["id"], environment, {"api_key": key}, scopes=scopes,
                    detail="Paddle confirmed the seller account and the key's permissions.")


_register(KeyedProvider(
    "paddle", "Paddle",
    (KeyField("api_key", "API key", r"pdl_(live|sdbx)_apikey_[a-z0-9]{26}_[A-Za-z0-9]{22}_[A-Za-z0-9]{3}",
              hint="Paddle > Developer tools > Authentication. Sandbox keys connect as sandbox."),),
    _paddle, "Create an API key with only the permissions your automations need. Gluons reads the key's permissions "
             "from Paddle and never asks for more.",
    "Paddle > Developer tools > Authentication",
))


# --- Razorpay ----------------------------------------------------------------------------------

def _razorpay(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.razorpay import RAZORPAY

    key_id = values["key_id"]
    environment = "production" if key_id.startswith("rzp_live_") else "sandbox"
    listing = _read(RAZORPAY, _with_env(ctx, environment), "/v1/payments", params={"count": 1})
    if not isinstance(listing, dict) or listing.get("entity") != "collection":
        raise _unverified("Razorpay did not return its payment list.")
    mode = "live" if environment == "production" else "test"
    return Identity(key_id, f"Razorpay {mode} key ending {key_id[-4:]}", environment, dict(values),
                    metadata={"webhook_account_id": None},
                    detail="Razorpay accepted the key. Its API does not name the merchant account, so the key id identifies it.")


_register(KeyedProvider(
    "razorpay", "Razorpay",
    (KeyField("key_id", "Key id", r"rzp_(live|test)_[A-Za-z0-9]{10,32}", secret=False,
              hint="Razorpay Dashboard > Account & Settings > API keys. Test keys connect as sandbox."),
     KeyField("key_secret", "Key secret", r"[A-Za-z0-9]{16,64}")),
    _razorpay, "Use the key pair for the mode you want Gluons to work in.",
    "Razorpay Dashboard > Account & Settings > API keys",
))


# --- Cal.com -----------------------------------------------------------------------------------

def _calcom(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.calcom import CALCOM

    key = values["api_key"]
    environment = "production" if key.startswith("cal_live_") else "sandbox"
    me = _read(CALCOM, _with_env(ctx, environment), "/v2/me") or {}
    data = me.get("data") if isinstance(me, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("id"), int):
        raise _unverified("Cal.com did not return the profile.")
    return Identity(str(data["id"]), _short(data.get("name") or data.get("username")) or f"Cal.com user {data['id']}", environment,
                    {"api_key": key}, detail="Cal.com confirmed the user behind the key.")


_register(KeyedProvider(
    "calcom", "Cal.com",
    (KeyField("api_key", "API key", r"cal_(live_)?[A-Za-z0-9]{16,128}",
              hint="Cal.com > Settings > Developer > API keys. Test-mode keys connect as sandbox."),),
    _calcom, "Use a key from the Cal.com user whose bookings Gluons will manage.",
    "Cal.com > Settings > Developer > API keys",
))


# --- Klaviyo -----------------------------------------------------------------------------------

def _klaviyo(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.klaviyo import KLAVIYO

    found = _read(KLAVIYO, ctx, "/api/accounts") or {}
    rows = found.get("data") if isinstance(found, dict) else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or not rows[0].get("id"):
        raise _unverified("Klaviyo did not return exactly one account for this key.")
    attributes = rows[0].get("attributes") if isinstance(rows[0].get("attributes"), dict) else {}
    contact = attributes.get("contact_information") if isinstance(attributes.get("contact_information"), dict) else {}
    test_account = attributes.get("test_account") is True
    name = _short(contact.get("organization_name")) or str(rows[0]["id"])
    return Identity(str(rows[0]["id"]), name + (" (Klaviyo test account)" if test_account else ""), "production",
                    dict(values), metadata={"test_account": test_account},
                    detail="Klaviyo confirmed the account behind the key.")


_register(KeyedProvider(
    "klaviyo", "Klaviyo",
    (KeyField("api_key", "Private API key", r"pk_[A-Za-z0-9]{20,64}",
              hint="Klaviyo > Settings > API keys. Give it accounts:read plus what your automations need."),),
    _klaviyo, "Create a private key with the accounts:read scope and only the scopes your automations use.",
    "Klaviyo > Settings > API keys",
))


# --- Ghost -------------------------------------------------------------------------------------

def _ghost(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors import ghost

    origin = ghost._origin(_with_env(ctx, "production", metadata={"admin_url": values["admin_url"]}))
    site_ctx = _with_env(ctx, "production", metadata={"admin_url": origin},
                         credentials=lambda: {"admin_api_key": values["admin_api_key"]})
    api = ghost._api(site_ctx)
    site = (_read(api, site_ctx, "/site/") or {}).get("site")
    # /site/ answers without a key, so an authenticated read proves the key itself.
    posts = _read(api, site_ctx, "/posts/", params={"limit": 1, "fields": "id"})
    if not isinstance(site, dict) or not isinstance(posts, dict) or not isinstance(posts.get("posts"), list):
        raise _unverified("Ghost did not return the site and a post list.")
    return Identity(origin, _short(site.get("title")) or urlsplit(origin).hostname or origin, "production",
                    {"admin_api_key": values["admin_api_key"]}, metadata={"admin_url": origin},
                    detail="Ghost confirmed the site and accepted the Admin API key.")


_register(KeyedProvider(
    "ghost", "Ghost",
    (KeyField("admin_url", "Admin URL", r"https://[A-Za-z0-9.\-]{3,253}(/[A-Za-z0-9._~\-/]{0,200})?", secret=False,
              hint="The https address of your Ghost site, for example https://example.ghost.io"),
     KeyField("admin_api_key", "Admin API key", r"[a-f0-9]{8,64}:(?:[a-f0-9]{2}){16,64}",
              hint="Ghost Admin > Settings > Integrations > Add custom integration.")),
    _ghost, "Add a custom integration for Gluons so its key can be revoked on its own.",
    "Ghost Admin > Settings > Integrations",
))


# --- CJdropshipping ----------------------------------------------------------------------------

def _cj(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors import cjdropshipping as cj

    issued = cj._data(cj._EXCHANGE.call(ctx, "POST", "/authentication/getAccessToken", json={"apiKey": values["api_key"]},
                                        read_only=True))
    token = issued.get("accessToken") if isinstance(issued, dict) else None
    open_id = issued.get("openId") if isinstance(issued, dict) else None
    if not isinstance(token, str) or not token or not isinstance(open_id, int | str) or not str(open_id):
        raise ProviderError("auth", "CJ did not issue an access token for this key.")
    setting = cj._data(_read(cj.CJ, _with_env(ctx, "production", credentials=lambda: {"access_token": token}), "/setting/get"))
    if not isinstance(setting, dict) or str(setting.get("openId")) != str(open_id):
        raise _unverified("CJ's account settings name a different account.")
    if setting.get("isSandbox") is True:
        raise _unverified("this is a CJ sandbox account; Gluons connects production CJ accounts only.")
    return Identity(str(open_id), _short(setting.get("openName")) or f"CJ account {open_id}", "production",
                    {"api_key": values["api_key"], "open_id": str(open_id)},
                    detail="CJ issued a token and confirmed the account. Its openId also verifies CJ webhooks.")


_register(KeyedProvider(
    "cjdropshipping", "CJdropshipping",
    (KeyField("api_key", "API key", r"[\x21-\x7e]{16,200}", hint="CJdropshipping > My CJ > Authorization > API."),),
    _cj, "Use the API key of the CJ account that will place supplier orders.",
    "CJdropshipping > My CJ > Authorization > API",
))


# --- Printify ----------------------------------------------------------------------------------

def _printify(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.printify import PRINTIFY

    shops = _read(PRINTIFY, ctx, "/v1/shops.json")
    if not isinstance(shops, list) or not all(isinstance(s, dict) and isinstance(s.get("id"), int) for s in shops):
        raise _unverified("Printify did not return the shop list.")
    titles = ", ".join(_short(s.get("title"), 40) for s in shops[:3])
    return Identity(_key_hash("printify", values["api_key"]), f"Printify account with {count(len(shops), 'shop')}"
                    + (f": {titles}" if titles else ""), "production", dict(values),
                    metadata={"shops": [s["id"] for s in shops[:50]]},
                    detail="Printify accepted the token. It has no account id, so a hash of the token identifies it.")


_register(KeyedProvider(
    "printify", "Printify",
    (KeyField("api_key", "Personal access token", r"[A-Za-z0-9._\-]{20,4096}",
              hint="Printify > My account > Connections > Personal access tokens. Tokens last a year."),),
    _printify, "Create a token with only the scopes your automations need.",
    "Printify > My account > Connections",
))


# --- Printful ----------------------------------------------------------------------------------

def _printful(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.printful import PRINTFUL

    listing = _read(PRINTFUL, _with_env(ctx, "production", credentials=lambda: {"api_key": values["api_key"]}), "/stores") or {}
    stores = listing.get("result") if isinstance(listing, dict) else None
    if not isinstance(stores, list) or not stores or not all(isinstance(s, dict) and isinstance(s.get("id"), int) for s in stores):
        raise _unverified("Printful did not return any store for this token.")
    chosen = values.get("store_id")
    if chosen is None and len(stores) > 1:
        choices = ", ".join(f"{s['id']} ({_short(s.get('name')) or 'unnamed'})" for s in stores[:20])
        raise validation_failed(f"This token reaches several Printful stores. Enter the id of the one to connect: {choices}.", field="store_id")
    store = next((s for s in stores if chosen is None or str(s["id"]) == chosen), None)
    if store is None:
        raise validation_failed("This token cannot reach that Printful store.", field="store_id")
    credentials = {"api_key": values["api_key"], "store_id": str(store["id"])}
    return Identity(str(store["id"]), _short(store.get("name")) or f"Printful store {store['id']}", "production", credentials,
                    detail="Printful confirmed the store this token reaches.")


_register(KeyedProvider(
    "printful", "Printful",
    (KeyField("api_key", "Private token", r"[A-Za-z0-9._\-]{20,4096}", hint="Printful Developers > Your tokens."),
     KeyField("store_id", "Store id", r"\d{1,20}", secret=False, optional=True,
              hint="Needed only when the token is account-level and reaches several stores.")),
    _printful, "Prefer a store-level private token with only the scopes your automations need.",
    "Printful Developers > Your tokens",
))


# --- Shippo ------------------------------------------------------------------------------------

def _shippo(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.shippo import SHIPPO

    key = values["api_key"]
    environment = "production" if key.startswith("shippo_live_") else "sandbox"
    listing = _read(SHIPPO, _with_env(ctx, environment), "/carrier_accounts", params={"results": 1})
    rows = listing.get("results") if isinstance(listing, dict) else None
    if not isinstance(rows, list):
        raise _unverified("Shippo did not return the carrier accounts list.")
    if any(isinstance(row, dict) and row.get("test") is (environment == "production") for row in rows):
        raise _unverified("Shippo's answer is for the other mode than this key.")
    mode = "live" if environment == "production" else "test"
    return Identity(_key_hash("shippo", key), f"Shippo {mode} account", environment, {"api_key": key},
                    detail="Shippo accepted the token. It has no account id, so a hash of the token identifies it.")


_register(KeyedProvider(
    "shippo", "Shippo",
    (KeyField("api_key", "API token", r"shippo_(live|test)_[A-Za-z0-9]{20,64}",
              hint="Shippo > Settings > API. Test tokens connect as sandbox; test labels are free."),),
    _shippo, "Use the token for the mode Gluons should work in.",
    "Shippo > Settings > API",
))


# --- Shiprocket --------------------------------------------------------------------------------

def _shiprocket(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.shiprocket import _LOGIN, PREFIX

    login = _LOGIN.call(ctx, "POST", f"{PREFIX}/auth/login", json={"email": values["email"], "password": values["password"]},
                        read_only=True)
    if not isinstance(login, dict) or not isinstance(login.get("token"), str) or not login["token"]:
        raise ProviderError("auth", "Shiprocket did not issue a token for this API user.")
    email = values["email"].lower()
    return Identity(f"user:{fingerprint({'email': email})[:32]}", f"Shiprocket API user {email}", "production",
                    {"email": email, "password": values["password"]},
                    detail="Shiprocket signed in the API user. The token is not kept; each step signs in again.")


_register(KeyedProvider(
    "shiprocket", "Shiprocket",
    (KeyField("email", "API user email", r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}", secret=False,
              hint="Shiprocket > Settings > API > Configure. Create a separate API user."),
     KeyField("password", "API user password", r"[\x20-\x7e]{6,128}")),
    _shiprocket, "Create an API user just for Gluons. Shiprocket has no sandbox, so this is the live account.",
    "Shiprocket > Settings > API",
))


# --- Teachable ---------------------------------------------------------------------------------

def _teachable(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.teachable import TEACHABLE

    listing = _read(TEACHABLE, ctx, "/v1/courses")
    if not isinstance(listing, dict) or not isinstance(listing.get("courses"), list):
        raise _unverified("Teachable did not return the course list.")
    return Identity(_key_hash("teachable", values["api_key"]), f"Teachable school with {len(listing['courses'])}+ course(s)",
                    "production", dict(values),
                    detail="Teachable accepted the key. It has no school id for API keys, so a hash of the key identifies it.")


_register(KeyedProvider(
    "teachable", "Teachable",
    (KeyField("api_key", "API key", r"[A-Za-z0-9_\-]{16,128}",
              hint="Teachable admin > Settings > API. The API needs the Growth plan or higher."),),
    _teachable, "Create a key named for Gluons so it can be revoked on its own.",
    "Teachable admin > Settings > API",
))


# --- Circle ------------------------------------------------------------------------------------

def _circle(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.circle import API, CIRCLE

    community = _read(CIRCLE, ctx, f"{API}/community")
    if not isinstance(community, dict) or not isinstance(community.get("id"), int):
        raise _unverified("Circle did not return the community for this token.")
    return Identity(str(community["id"]), _short(community.get("name")) or f"Circle community {community['id']}", "production",
                    dict(values), detail="Circle confirmed the community the token belongs to.")


_register(KeyedProvider(
    "circle", "Circle",
    (KeyField("api_key", "Admin API token", r"[A-Za-z0-9_\-]{16,256}", hint="Circle > Settings > Developers > API tokens."),),
    _circle, "Create an Admin API v2 token for Gluons.",
    "Circle > Settings > Developers > API tokens",
))


# --- Loop Returns ------------------------------------------------------------------------------

def _loop(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.loop_returns import LOOP

    page = _read(LOOP, ctx, "/warehouse/return/list", params={"paginate": "true", "pageSize": 1})
    if not isinstance(page, dict) or not isinstance(page.get("returns"), list):
        raise _unverified("Loop did not return the returns list.")
    return Identity(_key_hash("loop_returns", values["api_key"]), "Loop Returns shop", "production", dict(values),
                    metadata={"webhook_account_id": None},
                    detail="Loop accepted the key with the returns scope. An API key cannot read its shop id, so a hash of "
                           "the key identifies it.")


_register(KeyedProvider(
    "loop_returns", "Loop Returns",
    (KeyField("api_key", "API key", r"[A-Za-z0-9_\-]{16,128}",
              hint="Loop Admin > Settings > Developers. Give it the Returns scope."),),
    _loop, "Create a key with the Returns scope only.",
    "Loop Admin > Settings > Developers",
))


# --- beehiiv -----------------------------------------------------------------------------------

def _beehiiv(values: dict[str, str], ctx: ConnectorContext) -> Identity:
    from gluons.connectors.beehiiv import BEEHIIV

    listing = _read(BEEHIIV, ctx, "/publications", params={"limit": 100})
    rows = listing.get("data") if isinstance(listing, dict) else None
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in rows):
        raise _unverified("beehiiv did not return any publication for this key.")
    ids = sorted(r["id"] for r in rows)
    account = ids[0] if len(ids) == 1 else _key_hash("beehiiv", values["api_key"])
    names = ", ".join(_short(r.get("name"), 40) for r in rows[:3])
    return Identity(account, _short(rows[0].get("organization_name")) or names or "beehiiv", "production", dict(values),
                    metadata={"publications": ids[:50]}, detail=f"beehiiv listed {count(len(ids), 'publication')} for this key.")


_register(KeyedProvider(
    "beehiiv", "beehiiv",
    (KeyField("api_key", "API key", r"[A-Za-z0-9_\-]{20,256}", hint="beehiiv > Settings > Integrations > API."),),
    _beehiiv, "Create an API key for Gluons so it can be revoked on its own.",
    "beehiiv > Settings > Integrations > API",
))


# --- Etsy (owner's own app, then OAuth) --------------------------------------------------------

_register(KeyedProvider(
    "etsy", "Etsy",
    (KeyField("keystring", "App keystring", r"[A-Za-z0-9]{12,64}", secret=False,
              hint="Etsy developer portal > Your apps. Register the callback URL shown below on the app first."),
     KeyField("shared_secret", "Shared secret", r"[A-Za-z0-9]{6,64}")),
    None, "Create an Etsy app for your own shop, then continue to Etsy to approve inventory access for Gluons.",
    "the Etsy developer portal, on the app you created for Gluons",
    oauth=True,
))
