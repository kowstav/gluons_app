"""Etsy seller connections through the owner's own Etsy app: OAuth 2.0 with PKCE.

Etsy issues app keys per developer, and an app reaches shops beyond its developer's own only after
Etsy's manual commercial access review. So the owner creates an Etsy app, registers Gluons' exact
callback URL on it, and pastes its keystring and shared secret in Gluons Web. Gluons then sends the
owner to Etsy's consent page, exchanges the returned code with the PKCE verifier, and reads the user
and shop behind the token before anything is stored.

Facts checked 2026-12-12 against developers.etsy.com (authentication, request standards) and Etsy's
published OpenAPI document (getMe, getShopByOwnerUserId and the Shop schema):
- Consent: `https://www.etsy.com/oauth/connect` with `response_type=code`, `client_id` (keystring),
  an exact https `redirect_uri`, space-separated `scope`, `state`, and an S256 `code_challenge`.
- Token: `POST https://api.etsy.com/v3/public/oauth/token`, form encoded, for `authorization_code`
  (with `code_verifier`) and `refresh_token`. The access token is `<user id>.<token>` and lasts one
  hour; the refresh token lasts 90 days. The granted `scope` may be a subset of the request.
- Every v3 request carries `x-api-key: <keystring>:<shared secret>`. The token examples omit it, and
  Gluons sends it anyway because Etsy says every v3 request must include it.
- `GET /users/me` (scope `shops_r`) returns the user, and `GET /users/{user_id}/shops` one Shop with
  `shop_id`, `user_id`, `shop_name`, `url` and `is_vacation`.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlencode

from gluons.actions import ConnectorContext, ProviderError
from gluons.config import get_settings
from gluons.providers.http import ProviderAPI

PROVIDER = "etsy"
# listings_r and listings_w cover the inventory action; shops_r lets Gluons read the user and shop.
SCOPES = ("listings_r", "listings_w", "shops_r")
AUTHORIZE_URL = "https://www.etsy.com/oauth/connect"
REFRESH_MARGIN = timedelta(seconds=60)
_TOKEN = re.compile(r"(\d{1,20})\.[A-Za-z0-9_\-.~]{8,2048}")


def _app_key(credentials: dict[str, Any]) -> dict[str, str]:
    keystring, secret = credentials.get("keystring"), credentials.get("shared_secret")
    if not isinstance(keystring, str) or not keystring or not isinstance(secret, str) or not secret:
        raise ProviderError("auth", "The Etsy app key is incomplete. Reconnect the shop.")
    return {"x-api-key": f"{keystring}:{secret}"}


TOKENS = ProviderAPI(PROVIDER, production="https://api.etsy.com/v3/public", headers=_app_key)


def callback_url() -> str:
    return f"{get_settings().public_api_url.rstrip('/')}/v1/oauth/etsy/callback"


def authorization_url(keystring: str, state: str, challenge: str) -> str:
    query = {"response_type": "code", "client_id": keystring, "redirect_uri": callback_url(), "scope": " ".join(SCOPES),
             "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    # Etsy documents the scope list as space separated and URL encoded (%20), not form encoded (+).
    return f"{AUTHORIZE_URL}?{urlencode(query, quote_via=quote)}"


def _ctx(tenant_id: str, credentials: dict[str, Any], transport: Any) -> ConnectorContext:
    return ConnectorContext(tenant_id=tenant_id, connection_id=None, provider=PROVIDER, environment="production",
                            external_account_id=None, metadata={}, credentials=lambda: dict(credentials), transport=transport)


def user_id(access_token: str) -> int:
    match = _TOKEN.fullmatch(access_token)
    if not match:
        raise ProviderError("permanent", "Etsy returned a token Gluons could not read.")
    return int(match.group(1))


def _tokens(reply: Any, app: dict[str, Any], previous_refresh: str | None = None) -> dict[str, Any]:
    if not isinstance(reply, dict) or not isinstance(reply.get("access_token"), str):
        raise ProviderError("permanent", "Etsy did not return an access token.")
    user_id(reply["access_token"])
    refresh = reply.get("refresh_token") or previous_refresh
    expires = reply.get("expires_in", 3600)
    if not isinstance(refresh, str) or not refresh or not isinstance(expires, int) or not 60 <= expires <= 86400:
        raise ProviderError("permanent", "Etsy returned a token set Gluons could not read.")
    scope = reply.get("scope") if isinstance(reply.get("scope"), str) else ""
    return {"keystring": app["keystring"], "shared_secret": app["shared_secret"], "access_token": reply["access_token"],
            "refresh_token": refresh, "expires_in": expires, "scope": scope}


def exchange(tenant_id: str, app: dict[str, str], code: str, verifier: str, *, transport: Any = None) -> dict[str, Any]:
    reply = TOKENS.call(_ctx(tenant_id, app, transport), "POST", "/oauth/token", read_only=True, data={
        "grant_type": "authorization_code", "client_id": app["keystring"], "redirect_uri": callback_url(),
        "code": code, "code_verifier": verifier})
    return _tokens(reply, app)


def refresh(tenant_id: str, credential: dict[str, Any], *, transport: Any = None) -> dict[str, Any]:
    reply = TOKENS.call(_ctx(tenant_id, credential, transport), "POST", "/oauth/token", read_only=True, data={
        "grant_type": "refresh_token", "client_id": credential["keystring"], "refresh_token": credential["refresh_token"]})
    return _tokens(reply, credential, previous_refresh=credential.get("refresh_token"))


def granted(credential: dict[str, Any]) -> list[str]:
    return sorted(set(str(credential.get("scope") or "").split()))


def identify(tenant_id: str, credential: dict[str, Any], *, transport: Any = None) -> Any:
    """The user behind the token must be the owner of exactly the shop Etsy names for that user."""
    from gluons.connections.keyed import Identity
    from gluons.connectors.etsy import ETSY

    ctx = _ctx(tenant_id, credential, transport)
    uid = user_id(credential["access_token"])
    me = ETSY.call(ctx, "GET", "/users/me", read_only=True)
    if not isinstance(me, dict) or me.get("user_id") != uid:
        raise ProviderError("permanent", "Etsy's profile names a different user than the token.")
    shop = ETSY.call(ctx, "GET", f"/users/{uid}/shops", read_only=True, allow_404=True)
    if shop is None:
        raise ProviderError("permanent", "This Etsy account has no shop to connect.")
    shop_id = shop.get("shop_id") if isinstance(shop, dict) else None
    if not isinstance(shop_id, int) or shop_id < 1 or shop.get("user_id", uid) != uid or me.get("shop_id", shop_id) != shop_id:
        raise ProviderError("permanent", "Etsy did not confirm a shop owned by this user.")
    name = " ".join(str(shop.get("shop_name") or "").split())[:120] or f"Etsy shop {shop_id}"
    metadata: dict[str, Any] = {"shop_id": shop_id, "user_id": uid}
    if shop.get("is_vacation") is True:
        metadata["is_vacation"] = True
    return Identity(str(shop_id), name, "production", credential, metadata=metadata, scopes=granted(credential),
                    detail="Etsy confirmed the shop owned by the seller who approved Gluons.")
