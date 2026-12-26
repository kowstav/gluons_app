"""Register a model and its sourced price, so the gateway and the held-out runner may consider it.

A price is never overwritten: a new price is a new dated row. Registering is not permission to use a model.
Only a passing held-out run for a purpose lets the product call it (`model_gateway`, ADR-020).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select

from gluons.core import new_id, utcnow, validation_failed
from gluons.db.models import ModelDescriptor
from gluons.db.session import system_tx

PROVIDERS = ("google", "anthropic", "openai", "private")


def register(*, provider: str, model_id: str, input_usd_per_mtok: Decimal, output_usd_per_mtok: Decimal, price_source: str,
             data_region: str | None = None, retention_note: str | None = None, context_limit: int | None = None,
             tier: str = "standard") -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise validation_failed(f"Provider must be one of {', '.join(PROVIDERS)}.")
    if not model_id.strip() or len(model_id) > 200:
        raise validation_failed("Give the provider's own model id.")
    if input_usd_per_mtok <= 0 or output_usd_per_mtok <= 0:
        raise validation_failed("Give the provider's price per million tokens, above zero.")
    if not price_source.strip().startswith("https://"):
        raise validation_failed("Give the https address of the provider's price page.")
    with system_tx() as session:
        current = session.execute(select(ModelDescriptor).where(
            ModelDescriptor.provider == provider, ModelDescriptor.model_id == model_id, ModelDescriptor.retired_at.is_(None),
            ModelDescriptor.effective_from <= utcnow()).order_by(ModelDescriptor.effective_from.desc()).limit(1)).scalar_one_or_none()
        same = current is not None and (Decimal(current.input_usd_per_mtok), Decimal(current.output_usd_per_mtok), current.price_source) == (
            input_usd_per_mtok, output_usd_per_mtok, price_source)
        if not same:
            current = ModelDescriptor(id=new_id("mdl"), provider=provider, model_id=model_id, tier=tier,
                                      capabilities=["text", "structured_output"], context_limit=context_limit,
                                      data_region=data_region, retention_note=retention_note,
                                      input_usd_per_mtok=input_usd_per_mtok, output_usd_per_mtok=output_usd_per_mtok,
                                      price_source=price_source)
            session.add(current)
            session.flush()
        return {"id": current.id, "provider": provider, "model_id": model_id, "new": not same,
                "input_usd_per_mtok": str(current.input_usd_per_mtok), "output_usd_per_mtok": str(current.output_usd_per_mtok),
                "price_source": current.price_source}
