"""Which model reads the mail of a simulated week, at what price, and how much the week may spend.

The product uses a model only after its price is registered and it has passed the held-out cases. A simulated
business starts with an empty database, so a plan file carries both over: the price, and the result that
`python -m gluons.heldout` printed for the same model. The plan's limit becomes the business's own monthly
budget, so the product refuses a call that could go past it.

    {"provider": "google", "model_id": "...", "input_usd_per_mtok": "0.25", "output_usd_per_mtok": "1.50",
     "price_source": "...", "limit_usd": "0.30", "location": "us-central1", "evaluation": {the printed result}}
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from gluons import model_gateway, order_model
from gluons.config import get_settings
from gluons.core import GluonsError, fingerprint, new_id
from gluons.db.models import ModelDescriptor, ModelEvalResult, Organization
from gluons.db.session import system_tx, tenant_tx
from gluons.models import providers
from gluons.pilot.scenario import Scenario

OUTPUT_LIMIT = 2048  # The gateway's default, which reading an order runs with.
REHEARSAL = "rehearsal, no model was tested"
_LINE = re.compile(r"(?P<quote>(?P<number>\d+|one|two|three|four|five|six)\s+(?:(?P<unit>bags?|box(?:es)?|cases?|jugs?|packs?|pails?|bottles?)\s+(?:of\s+)?)?"
                   r"(?P<item>[a-z][a-z ]*?))(?=\s+(?:and|for|by|on|please|tomorrow)\b|[.,;\n]|$)", re.I)
_DAY = re.compile(r"^deliver (\d{4}-\d\d-\d\d)$", re.I | re.M)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    model_id: str
    input_usd_per_mtok: Decimal = Field(gt=0)
    output_usd_per_mtok: Decimal = Field(gt=0)
    price_source: str = Field(min_length=3)
    limit_usd: Decimal = Field(gt=0)
    location: str | None = None  # Where Google runs it. The price depends on it.
    evaluation: dict[str, Any] = Field(default_factory=dict)

    def descriptor(self) -> ModelDescriptor:
        return ModelDescriptor(id=new_id("mdl"), provider=self.provider, model_id=self.model_id, tier="simulated_week",
                               capabilities=["text", "structured_output"], input_usd_per_mtok=self.input_usd_per_mtok,
                               output_usd_per_mtok=self.output_usd_per_mtok, price_source=self.price_source)

    def problems(self) -> list[str]:
        """Why a real model may not play a week with this plan. Empty means it may."""
        found = self.evaluation
        wanted = {"purpose": order_model.MODEL_PURPOSE, "provider": self.provider, "model_id": self.model_id}
        wrong = [f"The evaluation is for another {name}." for name, value in wanted.items() if found.get(name) != value]
        if found.get("passed") is not True or found.get("recorded") is not True:
            wrong.append("The evaluation is not a recorded pass on the held-out cases.")
        if not providers.configured(self.provider):
            wrong.append("This machine has no access set up for that provider.")
        settings = get_settings()
        if self.location and self.location != (settings.google_genai_location or settings.gcp_region):
            wrong.append("This machine would use the model in another location than the plan's price is for.")
        return wrong


def load(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def most_it_can_cost(story: Scenario, plan: Plan) -> dict[str, Any]:
    """The product's own worst-case price of one call for every email that could start one. Makes no call."""
    schema, model = order_model.ModelReading.model_json_schema(), plan.descriptor()
    sent = [m for m in story.messages if m.expected.outcome in ("draft", "review")]
    each = [model_gateway.reservation(model, providers.encoded_request_size(
        order_model.MODEL_SYSTEM, order_model.user_message(m.body, m.subject), schema), OUTPUT_LIMIT) for m in sent]
    total = sum(each, Decimal(0))
    return {"model": f"{plan.provider}:{plan.model_id}", "emails": len(each), "most_it_can_cost_usd": str(total),
            "limit_usd": str(plan.limit_usd), "fits_the_limit": total <= plan.limit_usd, "price_source": plan.price_source}


def register(tenant_id: str, plan: Plan, *, rehearsal: bool) -> None:
    """Puts the price, the evaluation and the limit in the throwaway database, where the product looks for them."""
    found = {"passed": True, "score": "0", "evidence": REHEARSAL} if rehearsal else plan.evaluation
    with system_tx() as session:
        session.add(plan.descriptor())
        session.add(ModelEvalResult(id=new_id("eval"), skill_id=order_model.MODEL_PURPOSE, provider=plan.provider, model_id=plan.model_id,
                                    suite_hash=fingerprint(found), score=Decimal(str(found["score"])), passed=bool(found["passed"]),
                                    detail={"copied_into_a_simulated_week": found}))
    with tenant_tx(tenant_id) as session:
        session.get(Organization, tenant_id).monthly_budget_usd = plan.limit_usd


def stand_in(request: httpx.Request) -> httpx.Response:
    """Answers in the provider's place in a rehearsal. It knows one simple way of writing and is no measure of anything."""
    text = json.loads(request.content)["contents"][0]["parts"][0]["text"]
    body = text.partition("\n\n")[2] or text
    numbers = order_model.NUMBER_WORDS
    lines = [{"quote": m["quote"], "quantity": numbers.get(m["number"].lower()) or float(m["number"]), "unit": m["unit"], "item": m["item"]}
             for m in _LINE.finditer(body)]
    day = _DAY.search(body)
    answer = {"is_order": bool(lines), "lines": lines, "delivery_quote": day[1] if day else None, "unclear": []}
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}, "finishReason": "STOP"}],
                                     "usageMetadata": {"promptTokenCount": len(text) // 4, "candidatesTokenCount": 40}})


def rehearse() -> Callable[[], None]:
    """Lets a rehearsal run without any provider account. Returns the undo."""
    original = providers._google_authorization
    providers._google_authorization = lambda: "Bearer rehearsal-only"

    def undo() -> None:
        providers._google_authorization = original

    return undo


def sign_in_with_gcloud() -> Callable[[], None]:
    """Uses the token of the person signed in to Cloud Shell, asked for again every ten minutes. Returns the undo."""
    original, held = providers._google_authorization, {"token": "", "until": 0.0}

    def authorization() -> str:
        if time.monotonic() >= held["until"]:
            answer = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, timeout=60)  # noqa: S607
            if answer.returncode or not answer.stdout.strip():
                raise GluonsError("MODEL_UNAVAILABLE", "gcloud gave no access token.")
            held.update(token=answer.stdout.strip(), until=time.monotonic() + 600)
        return f"Bearer {held['token']}"

    providers._google_authorization = authorization

    def undo() -> None:
        providers._google_authorization = original

    return undo
