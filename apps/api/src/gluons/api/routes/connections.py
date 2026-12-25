"""Account linking is separate from an automation's operational permission."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from gluons.api.deps import PrincipalDep, current_principal, current_session
from gluons.authz import Principal
from gluons.config import get_settings
from gluons.connections import google_return, service
from gluons.core import GluonsError, not_found, validation_failed

ETSY_RETURN = google_return.ETSY_PURPOSE

router = APIRouter(prefix="/v1", tags=["connections"])


class BeginConnection(BaseModel):
    provider: str
    capabilities: list[str] = Field(default_factory=list, max_length=20)
    automation_plan_id: str | None = None


class ErpnextCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr = Field(min_length=8, max_length=128)
    api_secret: SecretStr = Field(min_length=8, max_length=128)


class KeyCredentials(BaseModel):
    """Values for a provider key connection; field names are checked against the provider's own list."""
    model_config = ConfigDict(extra="forbid")
    fields: dict[str, SecretStr] = Field(min_length=1, max_length=4)


@router.post("/connections/sessions", status_code=201)
@router.post("/connection-sessions", status_code=201)
def begin(body: BeginConnection, principal: PrincipalDep) -> dict:
    return service.begin_session(principal, body.provider, capabilities=body.capabilities, automation_plan_id=body.automation_plan_id)


@router.get("/connections/sessions/{session_id}")
@router.get("/connection-sessions/{session_id}")
def status(session_id: str, principal: PrincipalDep) -> dict:
    return service.session_status(principal, session_id)


@router.post("/connections/sessions/{session_id}/authorize")
def authorize(session_id: str, principal: PrincipalDep) -> dict:
    return service.authorize(principal, session_id)


@router.post("/connections/sessions/{session_id}/erpnext")
def authorize_erpnext(session_id: str, body: ErpnextCredentials, principal: PrincipalDep) -> dict:
    return service.authorize_erpnext(principal, session_id, api_key=body.api_key.get_secret_value(),
                                     api_secret=body.api_secret.get_secret_value())


@router.post("/connections/sessions/{session_id}/credentials")
def authorize_keyed(session_id: str, body: KeyCredentials, principal: PrincipalDep) -> dict:
    values = {name: value.get_secret_value() for name, value in body.fields.items()}
    if any(len(name) > 40 or len(value) > 4096 for name, value in values.items()):
        raise validation_failed("A credential field is too long.")
    return service.authorize_keyed(principal, session_id, values)


@router.get("/oauth/gmail/callback")
def callback(request: Request, state: str = Query(min_length=20, max_length=300), code: str | None = Query(default=None, max_length=4096), error: str | None = Query(default=None, max_length=200)) -> RedirectResponse:
    if not google_return.browser_proxy_enabled():
        principal = current_principal(current_session(request), request.headers.get("x-expected-organization"))
        return _complete_gmail(principal, state, code, error)
    try:
        query = urlencode({"ticket": google_return.seal(state, code, error)})
        return _owner_redirect(f"/api/v1/oauth/gmail/browser-return?{query}")
    except GluonsError as exc:
        return _gmail_error(exc)


@router.get("/oauth/gmail/browser-return")
def browser_return(principal: PrincipalDep, ticket: str = Query(min_length=1, max_length=12500)) -> RedirectResponse:
    if not google_return.browser_proxy_enabled():
        raise not_found("Gmail browser return")
    try:
        state, code, error = google_return.unseal(ticket)
    except GluonsError as exc:
        return _gmail_error(exc)
    return _complete_gmail(principal, state, code, error)


def _owner_redirect(path: str) -> RedirectResponse:
    web = get_settings().public_web_url.rstrip("/")
    return RedirectResponse(web + path, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _gmail_error(exc: GluonsError) -> RedirectResponse:
    return _owner_redirect("/connections?" + urlencode({"connection_error": exc.code}))


def _complete_gmail(principal: Principal, state: str, code: str | None, error: str | None) -> RedirectResponse:
    try:
        result = service.callback(principal, state=state, code=code, error=error)
    except GluonsError as exc:
        return _gmail_error(exc)
    return _owner_redirect(f"/setup/{result['session_id']}")


@router.get("/oauth/etsy/callback")
def etsy_callback(request: Request, state: str = Query(min_length=20, max_length=300), code: str | None = Query(default=None, max_length=4096), error: str | None = Query(default=None, max_length=200)) -> RedirectResponse:
    if not google_return.browser_proxy_enabled():
        principal = current_principal(current_session(request), request.headers.get("x-expected-organization"))
        return _complete_owner_oauth(principal, "etsy", state, code, error)
    try:
        query = urlencode({"ticket": google_return.seal(state, code, error, purpose=ETSY_RETURN)})
        return _owner_redirect(f"/api/v1/oauth/etsy/browser-return?{query}")
    except GluonsError as exc:
        return _owner_oauth_error("etsy", exc)


@router.get("/oauth/etsy/browser-return")
def etsy_browser_return(principal: PrincipalDep, ticket: str = Query(min_length=1, max_length=12500)) -> RedirectResponse:
    if not google_return.browser_proxy_enabled():
        raise not_found("Etsy browser return")
    try:
        state, code, error = google_return.unseal(ticket, purpose=ETSY_RETURN)
    except GluonsError as exc:
        return _owner_oauth_error("etsy", exc)
    return _complete_owner_oauth(principal, "etsy", state, code, error)


def _owner_oauth_error(provider: str, exc: GluonsError) -> RedirectResponse:
    session_id = (exc.details or {}).get("session_id")
    if isinstance(session_id, str) and session_id.startswith("cns_"):
        return _owner_redirect(f"/connect/{provider}/{session_id}")
    return _owner_redirect(f"/providers/{provider}?" + urlencode({"connection_error": exc.code}))


def _complete_owner_oauth(principal: Principal, provider: str, state: str, code: str | None, error: str | None) -> RedirectResponse:
    try:
        result = service.oauth_callback(principal, provider, state=state, code=code, error=error)
    except GluonsError as exc:
        return _owner_oauth_error(provider, exc)
    return _owner_redirect(f"/connect/{provider}/{result['session_id']}")


@router.post("/connections/sessions/{session_id}/cancel")
def cancel_setup(session_id: str, principal: PrincipalDep) -> dict:
    return service.cancel_session(principal, session_id)


@router.get("/connections")
def list_connections(principal: PrincipalDep) -> dict:
    return {"connections": service.list_connections(principal)}


@router.post("/connections/{connection_id}/verify")
def verify(connection_id: str, principal: PrincipalDep) -> dict:
    return service.verify_connection(principal, connection_id)


@router.post("/connections/{connection_id}/confirm")
def confirm(connection_id: str, principal: PrincipalDep) -> dict:
    return service.confirm_account(principal, connection_id)


@router.delete("/connections/{connection_id}")
def disconnect(connection_id: str, principal: PrincipalDep) -> dict:
    return service.disconnect(principal, connection_id)
