"""One-click entry to the labelled local demo workspace. Off unless the demo runner turns it on."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from gluons import demo
from gluons.api.deps import PrincipalDep
from gluons.api.routes.auth import _set_cookies
from gluons.config import get_settings
from gluons.ratelimit import client_address, limited

router = APIRouter(prefix="/v1/demo", tags=["demo"])


@router.get("")
def status() -> dict[str, Any]:
    settings = get_settings()
    enabled = settings.demo_mode and settings.env in {"local", "test", "demo"}
    return {"enabled": enabled, "public": enabled and settings.env == "demo", "samples": settings.env != "production",
            "business": demo.DEMO_BUSINESS if enabled else None, "label": demo.LABEL}


@router.post("/sign-in")
def sign_in(request: Request, response: Response, _: None = limited("demo_sign_in")) -> dict[str, Any]:
    issued = demo.sign_in(ip=client_address(request), user_agent=request.headers.get("user-agent"))
    _set_cookies(response, issued)
    return {"status": "signed_in", "csrf_token": issued.csrf_token, "label": demo.LABEL}


@router.post("/sample-data")
def sample_data(principal: PrincipalDep) -> dict[str, Any]:
    return demo.add_samples(principal)
