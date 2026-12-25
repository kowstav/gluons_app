"""Sign-in, recovery and session management. Never a chat flow."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field

from gluons import (
    account,
    email_sign_in,
    external_identity_intents,
    external_identity_links,
    google_identity,
    identity,
    passkey_sign_in,
    passkeys,
    second_factor,
)
from gluons.api.deps import SessionDep, session_token
from gluons.config import get_settings
from gluons.connections import google_return
from gluons.core import GluonsError, new_secret_token, not_found
from gluons.ratelimit import client_address, limited

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class RegisterBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=200)
    display_name: str = Field(min_length=1, max_length=200)


class TokenBody(BaseModel):
    token: str = Field(min_length=10, max_length=300)


class LoginBody(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class MfaBody(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class ChangeMfaBody(BaseModel):
    """A code from the current authenticator, or none right after signing in with a passkey."""

    code: str | None = Field(default=None, min_length=6, max_length=32)


class ReplaceMfaBody(MfaBody):
    ticket: str = Field(min_length=20, max_length=4000)


class EmailCodeRequestBody(BaseModel):
    email: EmailStr


class EmailCodeVerifyBody(EmailCodeRequestBody):
    challenge_id: str = Field(pattern=r"^emc_[0-9a-f]{24}$", max_length=28)
    code: str = Field(pattern=r"^[0-9]{8}$", max_length=8)


class ResetRequestBody(BaseModel):
    email: EmailStr


class ResetConfirmBody(BaseModel):
    token: str = Field(min_length=10, max_length=300)
    new_password: str = Field(min_length=12, max_length=200)


def _set_cookies(response: Response, issued: identity.IssuedSession) -> None:
    settings = get_settings()
    max_age = settings.session_ttl_hours * 3600
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        settings.session_cookie_name, issued.token, max_age=max_age, httponly=True,
        samesite="lax", secure=settings.hosted, path="/",
    )
    # Readable by the app, which echoes it in X-CSRF-Token. Another site cannot read it.
    response.set_cookie(
        "gluons_csrf", issued.csrf_token, max_age=max_age, httponly=False,
        samesite="lax", secure=settings.hosted, path="/",
    )


@router.post("/register", status_code=202)
def register(body: RegisterBody, _: None = limited("register")) -> dict[str, str]:
    identity.register(body.email, body.password, body.display_name)
    return {"status": "check_email"}


@router.post("/verify-email")
def verify_email(body: TokenBody, _: None = limited("verify_email")) -> dict[str, str]:
    identity.verify_email(body.token)
    return {"status": "verified"}


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response, _: None = limited("login")) -> dict[str, Any]:
    issued = identity.login(
        body.email,
        body.password,
        ip=client_address(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_cookies(response, issued)
    return {"status": "mfa_required" if issued.mfa_required else "signed_in", "csrf_token": issued.csrf_token}


@router.post("/email-code/request", status_code=202)
def request_email_code(body: EmailCodeRequestBody, response: Response, _: None = limited("email_code_request")) -> dict[str, str]:
    browser = new_secret_token()
    challenge_id = email_sign_in.request_code(body.email, browser)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(email_sign_in.BROWSER_COOKIE, browser, max_age=email_sign_in.CODE_TTL_SECONDS,
                        httponly=True, samesite="lax", secure=get_settings().hosted, path="/")
    return {"challenge_id": challenge_id}


@router.post("/email-code/verify")
def verify_email_code(body: EmailCodeVerifyBody, request: Request, response: Response,
                      _: None = limited("email_code_verify")) -> dict[str, Any]:
    browser = request.cookies.get(email_sign_in.BROWSER_COOKIE)
    if not browser or len(browser) != 43:
        raise GluonsError("EMAIL_CODE_INVALID", "That code is invalid or expired. Request a new code.", status=401)
    issued = email_sign_in.verify_code(body.challenge_id, browser, body.email, body.code,
                                       ip=client_address(request),
                                       user_agent=request.headers.get("user-agent"))
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(email_sign_in.BROWSER_COOKIE, path="/", secure=get_settings().hosted, httponly=True)
    _set_cookies(response, issued)
    return {"status": "mfa_required" if issued.mfa_required else "signed_in", "csrf_token": issued.csrf_token}


@router.post("/mfa/verify")
def mfa_verify(body: MfaBody, request: Request, view: SessionDep, _: None = limited("mfa")) -> dict[str, str]:
    identity.verify_mfa(session_token(request) or "", body.code)
    return {"status": "signed_in"}


@router.post("/passkey/sign-in/options")
def passkey_sign_in_options(response: Response, _: None = limited("passkey_sign_in_options")) -> dict[str, Any]:
    browser = new_secret_token()
    options = passkey_sign_in.begin(browser)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(passkey_sign_in.BROWSER_COOKIE, browser, max_age=passkey_sign_in.CHALLENGE_SECONDS,
                        httponly=True, samesite="lax", secure=get_settings().hosted, path="/")
    return options


@router.post("/passkey/sign-in/finish")
def verify_passkey_sign_in(body: passkeys.Proof, request: Request, response: Response,
                           _: None = limited("passkey_sign_in_verify")) -> dict[str, Any]:
    issued = passkey_sign_in.finish(request.cookies.get(passkey_sign_in.BROWSER_COOKIE, ""), body,
                                    ip=client_address(request),
                                    user_agent=request.headers.get("user-agent"))
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(passkey_sign_in.BROWSER_COOKIE, path="/", secure=get_settings().hosted, httponly=True)
    _set_cookies(response, issued)
    return {"status": "mfa_required" if issued.mfa_required else "signed_in", "csrf_token": issued.csrf_token}


def _forget_browser(response: Response) -> None:
    response.delete_cookie(get_settings().session_cookie_name, path="/")
    response.delete_cookie("gluons_csrf", path="/")


@router.post("/logout")
def logout(request: Request, response: Response, view: SessionDep) -> dict[str, str]:
    identity.logout(session_token(request) or "")
    _forget_browser(response)
    return {"status": "signed_out"}


@router.get("/session")
def session(view: SessionDep, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "user": {"id": view.user_id, "email": view.email, "display_name": view.display_name},
        "active_organization_id": view.active_tenant_id,
        "organizations": identity.list_organizations(view.user_id),
        "mfa_pending": view.mfa_pending,
        # Lets the app send an owner to passkey or authenticator setup before a 403.
        "second_factor": view.second_factor,
        "owner_second_factor_required": get_settings().mfa_required_for_owners,
        "csrf_token": view.csrf_token,
        "environment": get_settings().env,
    }


@router.post("/password-reset/request", status_code=202)
def password_reset_request(body: ResetRequestBody, _: None = limited("password_reset")) -> dict[str, str]:
    identity.request_password_reset(body.email)
    return {"status": "check_email"}


@router.post("/password-reset/confirm")
def password_reset_confirm(body: ResetConfirmBody, _: None = limited("password_reset")) -> dict[str, str]:
    identity.reset_password(body.token, body.new_password)
    return {"status": "password_changed"}


@router.post("/mfa/enroll")
def mfa_enroll(view: SessionDep) -> dict[str, str]:
    return identity.begin_mfa_enrollment(view.user_id, session_id=view.session_id)


@router.post("/mfa/confirm")
def mfa_confirm(body: MfaBody, view: SessionDep) -> dict[str, list[str]]:
    codes = identity.confirm_mfa_enrollment(view.user_id, body.code, session_id=view.session_id)
    second_factor.tell_turned_on(view.email)
    return {"recovery_codes": codes}


@router.get("/mfa")
def mfa_status(view: SessionDep, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return second_factor.status(view)


@router.post("/mfa/recovery-codes")
def mfa_recovery_codes(body: MfaBody, view: SessionDep, _: None = limited("mfa")) -> dict[str, list[str]]:
    return {"recovery_codes": second_factor.renew_recovery_codes(view, body.code)}


@router.post("/mfa/turn-off")
def mfa_turn_off(body: ChangeMfaBody, view: SessionDep, _: None = limited("mfa")) -> dict[str, bool]:
    second_factor.turn_off(view, body.code)
    return {"enabled": False}


@router.post("/mfa/replace")
def mfa_replace(body: ChangeMfaBody, view: SessionDep, response: Response, _: None = limited("mfa")) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return second_factor.begin_replacement(view, body.code)


@router.post("/mfa/replace/confirm")
def mfa_replace_confirm(body: ReplaceMfaBody, view: SessionDep, _: None = limited("mfa")) -> dict[str, list[str]]:
    return {"recovery_codes": second_factor.confirm_replacement(view, body.ticket, body.code)}


@router.post("/mfa/recovery", status_code=202)
def mfa_recovery(view: SessionDep, _: None = limited("mfa")) -> dict[str, Any]:
    return second_factor.request_recovery(view)


@router.post("/mfa/recovery/finish")
def mfa_recovery_finish(view: SessionDep, _: None = limited("mfa")) -> dict[str, bool]:
    second_factor.finish_recovery(view)
    return {"enabled": False}


@router.delete("/mfa/recovery")
def mfa_recovery_stop_own(view: SessionDep) -> dict[str, str]:
    second_factor.stop_own_recovery(view)
    return {"status": "stopped"}


@router.post("/mfa/recovery/stop")
def mfa_recovery_stop(body: TokenBody, _: None = limited("verify_email")) -> dict[str, str]:
    return {"status": "stopped" if second_factor.stop_recovery(body.token) else "already_closed"}


@router.get("/sessions")
def sessions(view: SessionDep) -> dict[str, Any]:
    return {"sessions": identity.list_sessions(view.user_id), "current": view.session_id}


@router.delete("/sessions/{session_id}")
def revoke_session(session_id: str, view: SessionDep) -> dict[str, str]:
    identity.revoke_session(view.user_id, session_id)
    return {"status": "revoked"}


# --- The person's own account (ADR-074) ------------------------------------------------------------

class CloseAccountBody(BaseModel):
    confirm_email: str = Field(min_length=3, max_length=320)


@router.get("/account")
def account_status(view: SessionDep) -> dict[str, Any]:
    return account.status(view)


@router.post("/account/export")
def account_export(view: SessionDep) -> JSONResponse:
    return JSONResponse(account.export(view), headers={"Cache-Control": "no-store",
                                                       "Content-Disposition": 'attachment; filename="gluons-account.json"'})


@router.post("/account/close")
def account_close(body: CloseAccountBody, response: Response, view: SessionDep) -> dict[str, Any]:
    result = account.close(view, confirm_email=body.confirm_email)
    _forget_browser(response)
    return result


# --- Google sign-in: identity only, off by default (ADR-073) ---------------------------------------

GOOGLE_COOKIE = "gluons_google_sign_in"
GOOGLE_RETURN = b"gluons:google-sign-in-return:v1"


def _google_client() -> google_identity.SignInClient:
    client = google_identity.sign_in_client()
    if client is None:
        raise not_found("Google sign-in")
    return client


def _google_start(response: Response, purpose: str, session_cookie: str | None = None) -> dict[str, str]:
    client = _google_client()
    started = external_identity_intents.begin(purpose=purpose, client_id=client.client_id, redirect_uri=client.redirect_uri,
                                              allow_loopback=client.allow_loopback, session_token=session_cookie)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(GOOGLE_COOKIE, started.browser, max_age=int(external_identity_intents.INTENT_TTL.total_seconds()),
                        httponly=True, samesite="lax", secure=get_settings().hosted, path="/")
    return {"authorization_url": started.authorization_url}


def _web(path: str, **query: str) -> RedirectResponse:
    target = get_settings().public_web_url.rstrip("/") + path + "?" + urlencode(query)
    return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/google")
def google_available() -> dict[str, bool]:
    return {"available": google_identity.sign_in_client() is not None}


@router.post("/google/start")
def google_start(response: Response, _: None = limited("google_sign_in_start")) -> dict[str, str]:
    return _google_start(response, "login")


@router.get("/google/link")
def google_link_status(view: SessionDep) -> dict[str, Any]:
    return {"available": google_identity.sign_in_client() is not None, "link": external_identity_links.linked(view.user_id)}


@router.post("/google/link")
def google_link(request: Request, response: Response, view: SessionDep,
                _: None = limited("google_sign_in_start")) -> dict[str, str]:
    return _google_start(response, "link", session_token(request))


@router.delete("/google/link")
def google_unlink(request: Request, view: SessionDep) -> dict[str, None]:
    # Works with the feature off, so nobody is left holding a link they cannot remove.
    external_identity_links.unlink(session_token=session_token(request) or "")
    second_factor.tell(view.email, "Google sign-in was removed from Gluons",
                       "Your Google account can no longer sign in to your Gluons account. If this was not you, sign in "
                       "with an email code and end your other sessions.")
    return {"link": None}


@router.get("/google/callback")
def google_callback(request: Request, state: str = Query(min_length=20, max_length=300),
                    code: str | None = Query(default=None, max_length=4096), error: str | None = Query(default=None, max_length=200),
                    _: None = limited("google_sign_in_callback")) -> RedirectResponse:
    if google_identity.sign_in_client() is not None and google_return.browser_proxy_enabled():
        # The browser's cookies belong to the web address, so carry the answer there first.
        try:
            ticket = google_return.seal(state, code, error, purpose=GOOGLE_RETURN)
        except GluonsError as exc:
            return _web("/login", google_error=exc.code)
        return _web("/api/v1/auth/google/browser-return", ticket=ticket)
    return _google_finish(request, state, code, error)


@router.get("/google/browser-return")
def google_browser_return(request: Request, ticket: str = Query(min_length=1, max_length=12500),
                          _: None = limited("google_sign_in_callback")) -> RedirectResponse:
    if not google_return.browser_proxy_enabled():
        raise not_found("Google sign-in return")
    try:
        state, code, error = google_return.unseal(ticket, purpose=GOOGLE_RETURN)
    except GluonsError as exc:
        return _web("/login", google_error=exc.code)
    return _google_finish(request, state, code, error)


def _signed_in(cookie: str | None) -> bool:
    try:
        return cookie is not None and not identity.resolve_session(cookie).mfa_pending
    except GluonsError:
        return False


def _google_finish(request: Request, state: str, code: str | None, error: str | None) -> RedirectResponse:
    cookie = session_token(request)
    page = "/security" if _signed_in(cookie) else "/login"
    try:
        client = _google_client()
        intent = external_identity_intents.consume(state=state, browser=request.cookies.get(GOOGLE_COOKIE, ""), session_token=cookie)
        page = "/security" if intent.purpose == "link" else "/login"
        if error or not code:
            raise GluonsError("GOOGLE_DECLINED", "You stopped at Google. Nothing changed.", status=400)
        token = google_identity.exchange_code(client_id=client.client_id, client_secret=client.client_secret, code=code,
                                              redirect_uri=client.redirect_uri, verifier=intent.verifier,
                                              allow_loopback=client.allow_loopback)
        verified = google_identity.verify_id_token(token, client_id=client.client_id, nonce_hash=intent.nonce_hash)
        if intent.purpose == "link":
            external_identity_links.link(intent, verified, session_token=cookie or "")
            view = identity.resolve_session(cookie or "")
            second_factor.tell(view.email, "Google sign-in was added to Gluons",
                               f"The Google account {verified.email} can now sign in to your Gluons account. If this was "
                               "not you, sign in with an email code, remove it under Account security and end your other sessions.")
            done = _web(page, google="linked")
        else:
            issued = external_identity_links.sign_in(verified, ip=client_address(request), user_agent=request.headers.get("user-agent"))
            done = _web("/", google="signed_in")
            _set_cookies(done, issued)
    except GluonsError as exc:
        done = _web(page, google_error=exc.code)
    done.delete_cookie(GOOGLE_COOKIE, path="/", secure=get_settings().hosted, httponly=True)
    return done
