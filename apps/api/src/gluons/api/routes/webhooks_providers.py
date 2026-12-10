"""Unified signed ingress for provider webhooks.

The raw body is read with a size cap and handed over as bytes. Signature verification happens in
the service, before the body is parsed. Existing provider routes (Shopify, WhatsApp, Gmail push,
voice) keep their own paths and behaviour.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from gluons import provider_webhooks
from gluons.core import validation_failed

router = APIRouter(prefix="/v1/webhooks/providers", tags=["webhooks"])


@router.post("/{provider}/{endpoint_id}")
async def receive(provider: str, endpoint_id: str, request: Request) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > provider_webhooks.MAX_BODY_BYTES:
            raise validation_failed("Webhook exceeds the size limit.")
    return await run_in_threadpool(provider_webhooks.receive, provider, endpoint_id, bytes(raw), dict(request.headers))
