"""Shared inputs and verdicts for the deterministic business-rule modules.

A rule reads structured facts that the owner supplied or a provider returned, and returns one of
three verdicts: `pass`, `needs_review` or `blocked`. Stale, future-dated or synthetic facts never
pass a decision that a live action depends on, and a rule that needs provider state passes only on
a provider readback. Guardrails come from the automation's server-side configuration (the merged
archetype and owner guardrails), never from the event or case being judged, so a payload cannot
loosen its own limits. Rules perform no external action; they decide what the gateway may be asked
to do next.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from gluons.archetypes.catalog import DomainConstraints
from gluons.runtime.step import StepContext, StepOutcome
from gluons.skills.contract import Node
from gluons.skills.primitives import domain

Basis = Literal["owner_supplied", "provider_readback", "synthetic"]
Status = Literal["pass", "needs_review", "blocked"]
Minor = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Count = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]
Pct = Annotated[Decimal, Field(ge=0, le=100)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Ref = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/#@-]{0,119}$")]
Label = Annotated[str, Field(min_length=1, max_length=120)]
Sku = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")]
FUTURE_SKEW = timedelta(minutes=5)
Guardrails = DomainConstraints


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Strict):
    """Where a case's facts came from. Each decision cites its evidence and judges its age."""

    observed_at: AwareDatetime
    basis: Basis
    evidence_refs: list[Ref] = Field(min_length=1, max_length=20)


@dataclass
class Verdict:
    checks: list[str] = field(default_factory=list)
    blocked: list[dict[str, Any]] = field(default_factory=list)
    review: list[dict[str, Any]] = field(default_factory=list)

    def block(self, code: str, reason: str, **detail: Any) -> None:
        self.blocked.append({"code": code, "reason": reason, **detail})

    def flag(self, code: str, reason: str, **detail: Any) -> None:
        self.review.append({"code": code, "reason": reason, **detail})

    @property
    def status(self) -> Status:
        return "blocked" if self.blocked else "needs_review" if self.review else "pass"

    def result(self, **data: Any) -> dict[str, Any]:
        return {"status": self.status, "blocked_reasons": self.blocked, "review_reasons": self.review,
                "checks": self.checks, **data, "external_actions_performed": 0}


def now_utc() -> datetime:
    return datetime.now(UTC)


def pct(value: Decimal | int | float) -> float:
    """A percentage for output, rounded half up to two places."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _age(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours:.0f} hours" if hours >= 2 else f"{delta.total_seconds() / 60:.0f} minutes"


def check_source(verdict: Verdict, source: Source, *, max_age: timedelta, now: datetime, live: bool = True,
                 readback: bool = False, stale_blocks: bool = False) -> None:
    """Age, origin and provenance checks that every case-specific decision repeats independently."""
    verdict.checks.append("source_facts")
    age = now - source.observed_at
    if source.observed_at > now + FUTURE_SKEW:
        verdict.flag("future_dated_input", "The source facts are dated in the future. Check the source before relying on them.")
    elif age > max_age:
        (verdict.block if stale_blocks else verdict.flag)(
            "stale_input", f"The source facts are {_age(age)} old, past the {_age(max_age)} limit. Refresh them first.",
            observed_at=source.observed_at.isoformat())
    if live and source.basis == "synthetic":
        verdict.flag("synthetic_input", "These facts are synthetic. They can rehearse a decision, not support a live one.")
    if readback and source.basis != "provider_readback":
        verdict.flag("readback_required", "This decision needs facts read back from the provider, not supplied by hand.")


RuleFn = Callable[[Any, Guardrails, datetime], dict[str, Any]]
RULES: dict[str, tuple[type[Strict], RuleFn]] = {}


def case_facts(payload: dict[str, Any], params: dict[str, Any]) -> Any:
    """The facts a rule node judges: the whole case, or the part named by its `facts_from` param."""
    facts = payload.get("facts") if isinstance(payload.get("facts"), dict) else payload
    key = params.get("facts_from")
    return facts.get(key) if key else facts


def run_rule(name: str, raw: Any, config: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Validate the facts and the automation's guardrails, then judge. Raises `ValidationError`."""
    model, fn = RULES[name]
    return fn(model.model_validate(raw), Guardrails.model_validate(config.get("guardrails") or {}), now)


def rule[M: Strict](name: str, model: type[M], *, version: int = 1) -> Callable[[RuleFn], RuleFn]:
    """Register a pure rule and its graph step. The step branches on the verdict.

    A node may judge one part of the case (`facts_from`) and skip it when absent (`optional`), so one
    graph can handle the several kinds of case a business sends it.
    """

    def register(fn: RuleFn) -> RuleFn:
        if name in RULES and RULES[name][1] is not fn:
            raise ValueError(f"rule {name} defined twice")
        RULES[name] = (model, fn)

        @domain(name)
        def step(ctx: StepContext, node: Node) -> StepOutcome:
            raw = case_facts(ctx.input, node.params)
            key = node.params.get("facts_from")
            if raw is None and key:
                if node.params.get("optional"):
                    return StepOutcome(output={"status": "skipped", "rule": name}, branch="skipped")
                return StepOutcome(kind="fail", error=f"Supply `{key}` facts for {name}.")
            try:
                Guardrails.model_validate(ctx.config.get("guardrails") or {})
            except ValidationError:
                return StepOutcome(kind="fail", error="This automation's guardrails are invalid. Re-create it from its blueprint.")
            try:
                result = run_rule(name, raw, ctx.config, now_utc())
            except ValidationError as exc:
                fields = sorted({".".join(str(p) for p in error["loc"]) or "root" for error in exc.errors()})[:10]
                return StepOutcome(kind="fail", error=f"Supply valid structured facts for {name}. Check: {', '.join(fields)}.")
            return StepOutcome(output={"status": result["status"], "rule": name}, branch=result["status"],
                               state={state_key(name): result}, model_identifier=f"deterministic:{name}-v{version}")

        return fn

    return register


def state_key(name: str) -> str:
    return name.replace(".", "_")


def evaluate(name: str, facts: dict[str, Any], *, guardrails: dict[str, Any] | None = None,
             now: datetime | None = None) -> dict[str, Any]:
    """Run one rule directly. Invalid facts raise `ValidationError`; nothing is guessed."""
    from gluons.skills.primitives import load_domain

    load_domain()
    model, fn = RULES[name]
    return fn(model.model_validate(facts), Guardrails.model_validate(guardrails or {}), now or now_utc())
