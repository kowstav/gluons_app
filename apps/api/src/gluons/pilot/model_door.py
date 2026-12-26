"""The one opening through which a simulated week may reach a language model.

It leaves the call as the product makes it. It can close for a planned outage, opens the network for the model
providers' own hosts only, and keeps count, so a report can say what read the mail. A week read by a stand-in
model shows that the software holds together and says nothing about how well a model reads.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

import httpx

NOBODY, STAND_IN, REAL = "no model", "stand-in model", "real model"


@dataclass
class ModelDoor:
    outside: Callable[[], AbstractContextManager[None]]  # Lifts the network guard for one call.
    live: bool = False
    available: bool = True
    stand_in: httpx.BaseTransport | None = None  # Answers every call in a rehearsal.
    calls: list[dict[str, Any]] = field(default_factory=list)

    def install(self) -> Callable[[], None]:
        from gluons.models import providers

        original = providers.infer

        def infer(*, provider: str, model_id: str, **request: Any) -> Any:
            if self.stand_in is not None:
                request["transport"] = self.stand_in
            stand_in = request.get("transport") is not None
            row = {"provider": provider, "model_id": model_id, "stand_in": stand_in, "answered": False, "usage": {}}
            self.calls.append(row)
            if not self.available:
                raise httpx.ConnectError("The simulated week has taken the model provider away.")
            if stand_in or not self.live:  # Not live: the call meets the network guard, which blocks and reports it.
                answer = original(provider=provider, model_id=model_id, **request)
            else:
                with self.outside():
                    answer = original(provider=provider, model_id=model_id, **request)
            row.update(answered=True, usage=dict(answer.usage))
            return answer

        providers.infer = infer

        def undo() -> None:
            providers.infer = original

        return undo

    def summary(self) -> dict[str, Any]:
        """Who read the mail. One answer from a stand-in is enough to make the whole week a rehearsal."""
        answered = [call for call in self.calls if call["answered"]]
        kind = NOBODY if not answered else STAND_IN if any(call["stand_in"] for call in answered) else REAL
        return {"read_by": kind, "models": sorted({f"{call['provider']}:{call['model_id']}" for call in answered}),
                "calls": len(self.calls), "unanswered": len(self.calls) - len(answered),
                "input_tokens": sum(call["usage"].get("input_tokens", 0) for call in answered),
                "output_tokens": sum(call["usage"].get("output_tokens", 0) for call in answered)}
