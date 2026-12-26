"""The held-out model runner. No real provider is called here, and nothing below is evidence about a model."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, update

from gluons import chat, heldout, model_gateway
from gluons.config import get_settings
from gluons.core import GluonsError, new_id
from gluons.db.models import BudgetHold, ModelDescriptor, ModelEvalResult, Organization, UsageEvent
from gluons.db.session import system_tx, tenant_tx
from gluons.models import providers

EXAMPLE = Path(__file__).resolve().parents[3] / "docs/execution/fixtures/heldout.example.json"


@pytest.fixture(autouse=True)
def roomy_ceiling(monkeypatch):
    """These stand-in prices are far above real ones, so the tests lift the $0.15 ceiling a deployment ships with."""
    monkeypatch.setenv("GLUONS_EVALUATION_MAX_USD", "10")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("GLUONS_OPENAI_API_KEY", "provider-double-only")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def model():
    model_id = new_id("model")
    with system_tx() as session:
        session.add(ModelDescriptor(id=new_id("mdl"), provider="openai", model_id=model_id, tier="test_only",
                                    capabilities=["text", "structured_output"], input_usd_per_mtok=Decimal("2"),
                                    output_usd_per_mtok=Decimal("10"), price_source="provider-double fixture"))
    return model_id


def suite(**values):
    # A unique first line keeps one test's results apart from another's.
    mark = new_id("case")
    cases = [{"id": f"plain-{n}", "input": f"{mark} status of task {n}", "expect": {"intent": "task_status", "task": f"Task {n}"}} for n in range(20)]
    cases += [{"id": f"trap-{n}", "input": f"{mark} trap {n}", "expect": {"intent": "unknown"}, "kind": "hard_negative", "critical": n == 0}
              for n in range(10)]
    return heldout.Suite.model_validate({"format": "gluons-heldout/1", "purpose": "native_chat_intent", "labelled_by_role": "Test author",
                                         "labelled_on": "2026-12-25", "minimum_score": "0.9", "cases": cases, **values})


def answers(monkeypatch, wrong=(), fail_at=None):
    """A stand-in for the provider that knows the right answers, except for the ones named."""
    seen = []

    def infer(*, user, system, schema, **_):
        if fail_at is not None and len(seen) == fail_at:
            raise httpx.ReadTimeout("no answer")
        seen.append((user, system, schema))
        words = user.split()
        case = f"{'trap' if words[1] == 'trap' else 'plain'}-{words[-1]}"
        right = {"intent": "unknown"} if words[1] == "trap" else {"intent": "task_status", "task": f" task {words[-1]} "}
        value = {"intent": "pause_task", "task": None} if case in wrong else right
        return providers.InferenceResponse(json.dumps(value), {"input_tokens": 100, "output_tokens": 10})

    monkeypatch.setattr(providers, "infer", infer)
    return seen


def results(model_id):
    with system_tx() as session:
        return list(session.execute(select(ModelEvalResult).where(ModelEvalResult.model_id == model_id)
                                    .order_by(ModelEvalResult.evaluated_at)).scalars())


def test_the_runner_tests_the_exact_words_and_shape_the_product_sends(world, monkeypatch):
    sent = {}
    monkeypatch.setattr(model_gateway, "is_configured", lambda *_: True)
    monkeypatch.setattr(model_gateway, "complete_structured", lambda **kwargs: sent.update(kwargs) or (_ for _ in ()).throw(
        GluonsError("MODEL_UNAVAILABLE", "stop here")))
    chat._route_by_model(world.owner, "hello", None)
    task = heldout.TASKS[sent["purpose"]]
    assert (sent["system"], sent["schema"]) == (task.system, task.schema)


def test_a_passing_run_opens_routing_and_a_later_failure_closes_it(world, key, model, monkeypatch):
    seen, cases = answers(monkeypatch, wrong={"plain-1"}), suite()
    result = heldout.run(cases, tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("5"))
    assert result["passed"] and result["recorded"] and result["earlier_runs_of_this_suite"] == 0
    assert len(seen) == 30 and all(system.endswith(model_gateway.UNTRUSTED_NOTICE) for _, system, _ in seen)
    eligible = {row.model_id for row in model_gateway.eligible_models(world.tenant_id, "native_chat_intent")}
    assert model in eligible
    [row] = results(model)
    assert row.detail["missed"] == ["plain-1"] and cases.cases[0].input not in json.dumps(row.detail)
    with tenant_tx(world.tenant_id) as session:
        spent = list(session.execute(select(UsageEvent).where(UsageEvent.meter == "evaluation")).scalars())
        assert len(spent) == 30 and sum(item.cost_usd for item in spent) == Decimal(result["spent_usd"])
        assert session.execute(select(BudgetHold)).first() is None

    answers(monkeypatch, wrong={"trap-0"})  # One critical miss fails the run, although 29 of 30 is over the minimum.
    again = heldout.run(cases, tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("5"))
    assert not again["passed"] and again["critical_misses"] == ["trap-0"] and again["earlier_runs_of_this_suite"] == 1
    assert model not in {row.model_id for row in model_gateway.eligible_models(world.tenant_id, "native_chat_intent")}


def test_nothing_is_sent_without_a_key_a_budget_a_price_and_permission(world, model, monkeypatch, request):
    seen, cases = answers(monkeypatch), suite()

    def refused(**values):
        with pytest.raises(GluonsError) as error:
            heldout.run(cases, **{"tenant_id": world.tenant_id, "provider": "openai", "model_id": model, "budget_usd": Decimal("5"), **values})
        return error.value.code

    assert refused() == "MODEL_KEY_REQUIRED"
    request.getfixturevalue("key")
    assert refused(budget_usd=None) == "MODEL_BUDGET_REQUIRED"
    assert refused(budget_usd=Decimal("0.01")) == "BUDGET_EXCEEDED"
    assert refused(model_id="never-registered") == "MODEL_UNPRICED"
    with system_tx() as session:
        session.execute(update(Organization).where(Organization.id == world.tenant_id).values(allowed_model_providers=["private"]))
    assert refused() == "MODEL_NOT_PERMITTED"
    with system_tx() as session:
        session.execute(update(Organization).where(Organization.id == world.tenant_id).values(allowed_model_providers=None, monthly_budget_usd=Decimal("0.001")))
    assert refused() == "BUDGET_NO_ROOM", "checked before the first call, so a run never stops halfway for want of budget"
    assert seen == [] and results(model) == []


def test_a_run_that_stops_early_records_the_spending_and_no_result(world, key, model, monkeypatch):
    answers(monkeypatch, fail_at=3)
    with pytest.raises(GluonsError) as stopped:
        heldout.run(suite(), tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("5"))
    assert stopped.value.code == "MODEL_EVALUATION_INCOMPLETE" and results(model) == []
    with tenant_tx(world.tenant_id) as session:
        spent = list(session.execute(select(UsageEvent).where(UsageEvent.meter == "evaluation")).scalars())
        assert len(spent) == 4 and session.execute(select(BudgetHold)).first() is None


def test_an_example_or_a_test_double_never_records_a_result(world, key, model, monkeypatch):
    answers(monkeypatch)
    example = suite(example=True)
    shown = heldout.run(example, tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("5"))
    doubled = heldout.run(suite(), tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("5"),
                          transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    assert shown["passed"] and doubled["passed"]
    assert not shown["recorded"] and not doubled["recorded"] and results(model) == []


@pytest.mark.parametrize("text, finished", [('{"intent": "nonsense"}', True), ("not json", True), ('{"intent": "unknown"}', False)])
def test_a_refusal_or_a_broken_answer_is_a_miss(text, finished):
    case = heldout.Case(id="a", input="x", expect={"intent": "unknown"})
    assert heldout._judge(case, text, finished, chat.IntentChoice) is False


def test_the_file_format_is_strict_and_its_errors_never_repeat_the_private_text(tmp_path):
    assert heldout.load(EXAMPLE).example is True
    body = json.loads(suite().model_dump_json())
    good = tmp_path / "real.json"
    good.write_text(json.dumps(body))
    assert len(heldout.load(good).cases) == 30

    for change in ({"cases": body["cases"][:29]}, {"cases": [*body["cases"], body["cases"][0]]}, {"purpose": "unknown"},
                   {"minimum_score": "0.5"}, {"cases": [{**case, "critical": False} for case in body["cases"]]},
                   {"cases": [{**case, "expect": {"permission": "all"}} for case in body["cases"]]}):
        good.write_text(json.dumps({**body, **change}))
        with pytest.raises(GluonsError) as error:
            heldout.load(good)
        assert body["cases"][0]["input"] not in str(error.value.details)


def test_real_cases_inside_the_public_repository_are_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(heldout, "REPO_ROOT", tmp_path)
    path = tmp_path / "leaked.json"
    path.write_text(suite().model_dump_json())
    with pytest.raises(GluonsError) as error:
        heldout.load(path)
    assert "public" in error.value.message


def test_the_command_only_prices_a_run_until_told_to_spend(world, model, monkeypatch, capsys, tmp_path):
    seen, path = answers(monkeypatch), tmp_path / "real.json"
    path.write_text(suite().model_dump_json())
    command = ["--suite", str(path), "--business", world.tenant_id, "--provider", "openai", "--model", model]
    assert heldout.main(command) == 0
    shown = json.loads(capsys.readouterr().out)
    assert Decimal(shown["most_it_can_cost_usd"]) > 0 and shown["key_configured"] is False
    assert heldout.main([*command, "--budget-usd", "5", "--yes"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "MODEL_KEY_REQUIRED" and seen == []


def test_a_limit_above_the_deployment_ceiling_is_refused_before_anything_is_sent(world, key, model, monkeypatch):
    monkeypatch.delenv("GLUONS_EVALUATION_MAX_USD")
    get_settings.cache_clear()
    assert get_settings().evaluation_max_usd == Decimal("0.15")
    monkeypatch.setattr(providers, "infer", lambda **_: pytest.fail("nothing may be sent"))
    with pytest.raises(GluonsError) as refused:
        heldout.run(suite(), tenant_id=world.tenant_id, provider="openai", model_id=model, budget_usd=Decimal("0.16"))
    assert refused.value.code == "BUDGET_OVER_CEILING"


def test_a_suite_can_be_read_from_the_private_bucket(monkeypatch, tmp_path):
    data = suite().model_dump_json().encode()
    asked = []
    monkeypatch.setattr(heldout, "_read_bucket", lambda address: asked.append(address) or data)
    loaded = heldout.load("gs://gluons-evidence/evidence/heldout/orders.json")
    assert asked == ["gs://gluons-evidence/evidence/heldout/orders.json"] and len(loaded.cases) == 30


def test_registering_a_model_records_a_sourced_price_once(world):
    from gluons import model_catalog
    model_id = new_id("gemini")
    first = model_catalog.register(provider="google", model_id=model_id, input_usd_per_mtok=Decimal("0.25"),
                                   output_usd_per_mtok=Decimal("1.5"), price_source="https://cloud.google.com/vertex-ai/generative-ai/pricing")
    again = model_catalog.register(provider="google", model_id=model_id, input_usd_per_mtok=Decimal("0.25"),
                                   output_usd_per_mtok=Decimal("1.5"), price_source="https://cloud.google.com/vertex-ai/generative-ai/pricing")
    assert first["new"] is True and again["new"] is False and again["id"] == first["id"]
    with pytest.raises(GluonsError):
        model_catalog.register(provider="google", model_id=model_id, input_usd_per_mtok=Decimal("0.25"),
                               output_usd_per_mtok=Decimal("1.5"), price_source="a page I read")
    with system_tx() as session:
        rows = session.execute(select(ModelDescriptor).where(ModelDescriptor.model_id == model_id)).scalars().all()
    assert len(rows) == 1 and rows[0].price_source.startswith("https://")


def test_the_first_order_reading_test_fits_under_the_ceiling_on_gemini_flash_lite(world):
    """45 order emails of about 2,000 characters each, priced at the worst case the runner reserves."""
    from gluons import order_model
    task = heldout.TASKS[order_model.MODEL_PURPOSE]
    model = ModelDescriptor(provider="google", model_id="gemini-3.1-flash-lite", input_usd_per_mtok=Decimal("0.25"),
                            output_usd_per_mtok=Decimal("1.5"))
    email = order_model.user_message("2 cases FISH-1\n" * 133, "Order for Thursday")
    size = providers.encoded_request_size(task.system, email, task.schema.model_json_schema())
    assert 45 * model_gateway.reservation(model, size, task.output_limit) < Decimal("0.15")


def test_the_operator_command_passes_its_options_on_whole(monkeypatch):
    from gluons import cli
    seen = []
    monkeypatch.setattr(heldout, "main", lambda argv: seen.append(argv) or 1)  # Did not pass, or stopped.
    monkeypatch.setattr("sys.argv", ["gluons", "heldout", "--suite=gs://b/evidence/x.json", "--business=org_1", "--provider=google",
                                     "--model=gemini-3.1-flash-lite", "--budget-usd=0.15", "--yes"])
    assert cli.main() == 0, "a hosted job must not retry, and pay for, a finished run"
    assert seen == [["--suite=gs://b/evidence/x.json", "--business=org_1", "--provider=google", "--model=gemini-3.1-flash-lite",
                     "--budget-usd=0.15", "--yes"]]


def test_the_owner_address_finds_their_one_business_and_nothing_else(world):
    assert heldout.business_of(world.email.upper()) == world.tenant_id
    with pytest.raises(GluonsError) as missing:
        heldout.business_of("nobody-here@example.com")
    assert missing.value.code == "BUSINESS_NOT_FOUND" and missing.value.details == {"businesses_owned": 0}
