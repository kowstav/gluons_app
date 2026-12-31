"""Alerts for the iPhone, iPad and Mac app. Each sign-in controls only its own device."""
from __future__ import annotations

from fastapi import APIRouter

from gluons import push
from gluons.api.deps import SessionDep
from gluons.ratelimit import limited

router = APIRouter(prefix="/v1/auth/device", tags=["auth"])


@router.get("")
def status(view: SessionDep) -> dict[str, bool]:
    return push.status(view)


@router.put("")
def register(body: push.Registration, view: SessionDep, _: None = limited("app_device")) -> dict[str, bool]:
    return push.register(view, body)


@router.delete("")
def unregister(view: SessionDep) -> dict[str, bool]:
    return push.unregister(view)
