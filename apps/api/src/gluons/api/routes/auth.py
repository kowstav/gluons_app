"""Sign-in, recovery and session management. Never a chat flow."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, EmailStr, Field

from gluons import email_sign_in, identity, passkey_sign_in, passkeys, second_factor
from gluons.api.deps import SessionDep, session_token
from gluons.config import get_settings
from gluons.core import GluonsError, new_secret_token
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


@router.post("/logout")
def logout(request: Request, response: Response, view: SessionDep) -> dict[str, str]:
    identity.logout(session_token(request) or "")
    response.delete_cookie(get_settings().session_cookie_name, path="/")
    response.delete_cookie("gluons_csrf", path="/")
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
