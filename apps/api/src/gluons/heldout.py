"""Held-out test cases for models, and the only runner that may record a pass.

A held-out suite is a private JSON file written by someone who knows the right answers. It stays outside this
public repository: a case a model could have read is not held out. The runner makes paid calls, so it needs a
configured provider key, a registered price, and a spending limit the operator types for that one run. It checks
the worst possible cost of every call before the first one. Test doubles and examples never record a result.

    python -m gluons.heldout --suite /private/intent.json --business org_x --provider openai --model NAME
    ... add --budget-usd 1.50 --yes to spend. Without them it only prices the run.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import func, select

from gluons import billing, chat, model_gateway, order_model
from gluons.config import REPO_ROOT, get_settings
from gluons.core import GluonsError, fingerprint, new_id, not_found, utcnow, validation_failed
from gluons.db.models import ModelDescriptor, ModelEvalResult, Organization
from gluons.db.session import system_tx, tenant_tx
from gluons.models import providers

FORMAT = "gluons-heldout/1"
MAX_SUITE_BYTES = 5_000_000
OUTPUT_LIMIT = 2048  # The gateway's own default, so an evaluated model faces the limit it will run with.


@dataclass(frozen=True)
class Task:
    schema: type[BaseModel]
    system: str
    # How an answer is judged against a case's expected fields, given the case input. None means exactly.
    judge: Callable[[dict[str, Any], dict[str, Any], str], bool] | None = None
    # The output limit the product calls with, so a run tests the limit the model will meet and prices it.
    output_limit: int = OUTPUT_LIMIT


# Every model purpose in the product, with the exact words and shape it runs with. A test compares them with
# what the product sends, so a changed prompt cannot keep an old pass.
TASKS = {chat.MODEL_PURPOSE: Task(
    chat.IntentChoice,
    "Pick the one intent that matches the owner's request, or unknown. You decide no permissions and take no action."),
    # Each case's input is order_model.user_message(email text, subject): exactly what the product sends.
    order_model.MODEL_PURPOSE: Task(order_model.ModelReading, order_model.MODEL_SYSTEM, order_model.same_reading,
                                     order_model.OUTPUT_LIMIT)}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    input: str = Field(min_length=1, max_length=20_000)
    expect: dict[str, Any] = Field(min_length=1, description="Fields that must be right. Each purpose says how close counts")
    kind: Literal["ordinary", "ambiguous", "hard_negative"] = "ordinary"
    critical: bool = Field(False, description="One miss fails the whole run")


class Suite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["gluons-heldout/1"]
    purpose: str
    example: bool = Field(False, description="Shows the format only. Can never record a result.")
    labelled_by_role: str = Field(min_length=3, max_length=200, description="Who decided the right answers. A role, not a name.")
    labelled_on: str
    minimum_score: Decimal = Field(ge=Decimal("0.8"), le=1)
    cases: list[Case] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _enough_to_judge(self) -> Suite:
        task = TASKS.get(self.purpose)
        if task is None:
            raise ValueError(f"{self.purpose} is not a model purpose in this product")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("case ids must be unique")
        if len({case.input.strip().lower() for case in self.cases}) != len(self.cases):
            raise ValueError("the same input appears twice")
        unknown = {name for case in self.cases for name in case.expect} - set(task.schema.model_fields)
        if unknown:
            raise ValueError(f"unknown expected fields: {sorted(unknown)}")
        if not self.example:
            hard = [case for case in self.cases if case.kind == "hard_negative"]
            if len(self.cases) < 30 or len(hard) < 10 or not any(case.critical for case in hard):
                raise ValueError("a real suite needs at least 30 cases, 10 of them hard negatives and one of those critical")
        return self


def _read_bucket(address: str) -> bytes:
    """A private suite kept in the deployment's evidence bucket, so it never enters the public repository."""
    from google.cloud import storage  # type: ignore[attr-defined]

    bucket, _, name = address.removeprefix("gs://").partition("/")
    if not bucket or not name:
        raise validation_failed("Give the test file as gs://bucket/path.")
    blob = storage.Client().bucket(bucket).blob(name)
    blob.reload()
    if (blob.size or 0) > MAX_SUITE_BYTES:
        raise validation_failed("The test file is too large.")
    return blob.download_as_bytes()


def load(path: Path | str) -> Suite:
    if str(path).startswith("gs://"):
        data, resolved = _read_bucket(str(path)), None
    else:
        resolved = Path(path).resolve()
        if resolved.stat().st_size > MAX_SUITE_BYTES:
            raise validation_failed("The test file is too large.")
        data = resolved.read_bytes()
    try:
        suite = Suite.model_validate_json(data.decode("utf-8"))
    except ValidationError as exc:
        # The cases are private, so report where the problem is and never the text.
        raise validation_failed("The test file does not match the format.", errors=[
            {"at": ".".join(str(part) for part in error["loc"]), "problem": error["msg"]} for error in exc.errors()][:20]) from exc
    if not suite.example and resolved is not None and resolved.is_relative_to(REPO_ROOT):
        raise validation_failed("Keep real test cases outside the repository. It is public, so they would not stay held out.")
    return suite


def suite_hash(suite: Suite) -> str:
    task = TASKS[suite.purpose]
    return fingerprint({"suite": suite.model_dump(mode="json"), "system": task.system, "schema": task.schema.model_json_schema()})


def _descriptor(tenant_id: str, provider: str, model_id: str) -> ModelDescriptor:
    with tenant_tx(tenant_id) as session:
        org = session.get(Organization, tenant_id)
        if org is None or org.deleted_at:
            raise not_found("Business")
        if org.allowed_model_providers is not None and provider not in org.allowed_model_providers:
            raise GluonsError("MODEL_NOT_PERMITTED", "This business does not allow that model provider.", status=403)
        row = session.execute(select(ModelDescriptor).where(
            ModelDescriptor.provider == provider, ModelDescriptor.model_id == model_id, ModelDescriptor.retired_at.is_(None),
            ModelDescriptor.effective_from <= utcnow()).order_by(ModelDescriptor.effective_from.desc()).limit(1)).scalar_one_or_none()
    if row is None or not row.price_source:
        raise GluonsError("MODEL_UNPRICED", "Register this model with a sourced price before testing it.", status=409)
    return row


def _worst_cost(suite: Suite, model: ModelDescriptor, case: Case) -> Decimal:
    task = TASKS[suite.purpose]
    size = providers.encoded_request_size(task.system, case.input, task.schema.model_json_schema())
    return model_gateway.reservation(model, size, task.output_limit)


def price(suite: Suite, *, tenant_id: str, provider: str, model_id: str) -> dict[str, Any]:
    """The most a run can cost. Makes no call."""
    model = _descriptor(tenant_id, provider, model_id)
    return {"purpose": suite.purpose, "cases": len(suite.cases), "provider": provider, "model_id": model_id,
            "most_it_can_cost_usd": str(sum((_worst_cost(suite, model, case) for case in suite.cases), Decimal(0))),
            "price_source": model.price_source, "key_configured": providers.configured(provider)}


def _judge(case: Case, text: str, finished: bool, schema: type[BaseModel],
           judge: Callable[[dict[str, Any], dict[str, Any], str], bool] | None = None) -> bool:
    if not finished:
        return False
    try:
        value = schema.model_validate_json(text).model_dump(mode="json")
    except (ValidationError, ValueError):
        return False
    if judge is not None:
        return judge(value, case.expect, case.input)
    return all(_plain(value.get(name)) == _plain(wanted) for name, wanted in case.expect.items())


def _plain(value: Any) -> Any:
    """Capital letters and outer spaces are not a wrong answer. Everything else is."""
    return value.strip().casefold() if isinstance(value, str) else value


def run(suite: Suite, *, tenant_id: str, provider: str, model_id: str, budget_usd: Decimal | None,
        transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Run every case once, then record the result. A run that stops early records nothing."""
    if not providers.configured(provider):
        raise GluonsError("MODEL_KEY_REQUIRED", "No key is configured for this provider. An operator adds it.", status=409)
    if budget_usd is None or budget_usd <= 0:
        raise GluonsError("MODEL_BUDGET_REQUIRED", "Give the most this run may spend.", status=409)
    ceiling = get_settings().evaluation_max_usd
    if budget_usd > ceiling:
        raise GluonsError("BUDGET_OVER_CEILING", "That limit is above the most a model test may spend here. Nothing was sent.",
                          status=402, details={"limit_usd": str(budget_usd), "ceiling_usd": str(ceiling)})
    model = _descriptor(tenant_id, provider, model_id)
    most = sum((_worst_cost(suite, model, case) for case in suite.cases), Decimal(0))
    if most > budget_usd:
        raise GluonsError("BUDGET_EXCEEDED", "This run could cost more than the limit you gave. Nothing was sent.", status=402,
                          details={"limit_usd": str(budget_usd), "most_it_can_cost_usd": str(most)})
    with tenant_tx(tenant_id) as session:
        room = billing.room_left(session, tenant_id)
    if room is not None and most > room:
        # Checked before the first call, so a run never stops halfway for want of budget.
        raise GluonsError("BUDGET_NO_ROOM", f"This business has ${room.quantize(Decimal('0.01'))} left of its monthly budget, and the "
                          f"test could cost up to ${most.quantize(Decimal('0.01'))}. Nothing was sent.", status=402,
                          details={"room_usd": str(room), "most_it_can_cost_usd": str(most)})
    task, run_id = TASKS[suite.purpose], new_id("evr")
    missed: list[Case] = []
    spent, latencies = Decimal(0), []
    for index, case in enumerate(suite.cases):
        text, finished, cost, latency = _ask(suite, model, case, task, tenant_id, f"{run_id}:{index}", transport)
        spent += cost
        latencies.append(latency)
        if not _judge(case, text, finished, task.schema, task.judge):
            missed.append(case)
    score = Decimal(len(suite.cases) - len(missed)) / Decimal(len(suite.cases))
    critical = [case.id for case in missed if case.critical]
    passed = score >= suite.minimum_score and not critical
    recordable = not suite.example and transport is None
    result = {"purpose": suite.purpose, "provider": provider, "model_id": model_id, "score": str(score.quantize(Decimal("0.0001"))),
              "minimum_score": str(suite.minimum_score), "passed": passed, "critical_misses": critical,
              "missed_by_kind": {kind: sum(case.kind == kind for case in missed) for kind in ("ordinary", "ambiguous", "hard_negative")},
              "spent_usd": str(spent), "mean_latency_ms": sum(latencies) // len(latencies), "recorded": recordable,
              "evidence": "held-out cases against the real provider" if recordable else "format check only, not evidence"}
    if recordable:
        result["earlier_runs_of_this_suite"] = _record(suite, result, missed, spent)
    return result


def _ask(suite: Suite, model: ModelDescriptor, case: Case, task: Task, tenant_id: str, key: str,
         transport: httpx.BaseTransport | None) -> tuple[str, bool, Decimal, int]:
    worst = _worst_cost(suite, model, case)
    with tenant_tx(tenant_id) as session:  # The business's own monthly budget still applies.
        hold = billing.place_hold(session, tenant_id, None, worst)
    started, error, response, cost, basis = time.monotonic(), None, None, worst, "estimated"
    try:
        response = providers.infer(provider=model.provider, model_id=model.model_id, schema=task.schema.model_json_schema(),
                                   system=task.system + model_gateway.UNTRUSTED_NOTICE, user=case.input,
                                   max_output_tokens=task.output_limit, transport=transport)
        cost, basis = model_gateway.task_cost(model, response.usage), "token_rate_estimate"
    except (httpx.TransportError, GluonsError) as exc:
        error = exc
    finally:
        latency = int((time.monotonic() - started) * 1000)
        with tenant_tx(tenant_id) as session:
            billing.release_hold(session, hold)
            billing.record_usage(session, tenant_id=tenant_id, dedupe_key=key, category="model", provider=model.provider,
                                 meter="evaluation", quantity=1, cost_usd=cost, cost_basis=basis, skill_id=suite.purpose,
                                 price_version=model.id, latency_ms=latency, detail={"model_id": model.model_id, "case": case.id})
    if error is not None or response is None:
        raise GluonsError("MODEL_EVALUATION_INCOMPLETE", "The provider did not answer every case, so nothing was recorded. "
                          "The unanswered call may still be billed.", status=502, details={"case": case.id}) from error
    return response.text, response.finished, cost, latency


def _record(suite: Suite, result: dict[str, Any], missed: list[Case], spent: Decimal) -> int:
    digest = suite_hash(suite)
    with system_tx() as session:
        # Tuning against the same cases wears a suite out, so the count travels with the result.
        earlier = session.execute(select(func.count()).select_from(ModelEvalResult).where(
            ModelEvalResult.suite_hash == digest)).scalar_one()
        session.add(ModelEvalResult(
            id=new_id("eval"), skill_id=suite.purpose, provider=result["provider"], model_id=result["model_id"], suite_hash=digest,
            score=Decimal(result["score"]), passed=result["passed"], mean_latency_ms=result["mean_latency_ms"],
            mean_cost_usd=(spent / len(suite.cases)).quantize(Decimal("0.000001")),
            detail={"format": FORMAT, "cases": len(suite.cases), "missed": [case.id for case in missed][:200],
                    "critical_misses": result["critical_misses"], "minimum_score": result["minimum_score"],
                    "labelled_by_role": suite.labelled_by_role, "earlier_runs_of_this_suite": earlier}))
    return int(earlier)


def business_of(email: str) -> str:
    """The one business this address owns. Prints nothing about anyone else."""
    from gluons import identity
    from gluons.db.models import User
    from gluons.db.session import public_tx

    with public_tx() as session:
        user = session.execute(select(User).where(User.email == email.strip().lower())).scalar_one_or_none()
    owned = [org for org in identity.list_organizations(user.id) if org["role"] == "owner"] if user else []
    if len(owned) != 1:
        raise GluonsError("BUSINESS_NOT_FOUND", "No Gluons account with that address owns exactly one business. Give --business "
                          "with the id from /api/v1/organizations/current instead.", status=404, details={"businesses_owned": len(owned)})
    return str(owned[0]["id"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gluons heldout", description="Test a model on private, held-out cases.")
    parser.add_argument("--suite", required=True, help="A file path, or gs://bucket/path for a suite kept in a bucket")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--business", help="The business whose budget pays for the run")
    which.add_argument("--owner-email", help="Or the sign-in address of its owner, who owns only that business")
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--budget-usd", type=Decimal)
    parser.add_argument("--yes", action="store_true", help="Make the paid calls. Without it, only the price is shown.")
    args = parser.parse_args(argv)
    try:
        suite = load(args.suite)
        business = args.business or business_of(args.owner_email)
        target = {"tenant_id": business, "provider": args.provider, "model_id": args.model}
        result = run(suite, **target, budget_usd=args.budget_usd) if args.yes else price(suite, **target)
    except GluonsError as exc:
        # One line each, so a hosted log keeps the whole answer as one entry. Neither holds a case's text.
        sys.stderr.write(json.dumps({"error": exc.code, "message": exc.message, "details": exc.details}) + "\n")
        return 2
    sys.stdout.write(json.dumps(result) + "\n")
    return 0 if not args.yes or result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
