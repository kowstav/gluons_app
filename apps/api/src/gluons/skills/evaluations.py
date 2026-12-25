"""Executable preparation fixtures; they cannot certify a provider integration."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

from gluons.config import get_settings
from gluons.core import validation_failed
from gluons.skills.domain.drafts import prepare
from gluons.skills.registry import LoadedSkill, get_registry


def preparation_suite(skill_id: str) -> dict[str, Any]:
    skill = get_registry().loaded(skill_id)
    entry = skill.contract.graph.nodes[skill.contract.graph.entry]
    if entry.primitive != "domain" or entry.params.get("fn") != "drafts.prepare":
        raise validation_failed("Use the runtime evaluation for this skill.")
    fixtures = json.loads((Path(get_settings().skills_dir) / skill.contract.slug / "evals.json").read_text(encoding="utf-8"))
    started = perf_counter()
    cases = []
    for fixture in fixtures["cases"]:
        actual = prepare(skill.contract.slug, fixture["input"])
        failures = []
        for key, expected in fixture["expected"].items():
            if key == "injection_flags_present":
                observed = bool(actual["injection_flags"])
            elif key == "all_workflow_steps_pending":
                observed = all(step["status"] == "not_executed" for step in actual["pending_workflow"])
            else:
                observed = actual.get(key)
            if observed != expected:
                failures.append(key)
        cases.append({"id": fixture["id"], "passed": not failures, "failed_assertions": failures})
    return {
        "skill_id": skill.contract.slug, "version": skill.contract.version, "contract_hash": skill.contract_hash,
        "scope": "draft_preparation_only", "passed": bool(cases) and all(case["passed"] for case in cases),
        "cases": cases, "duration_ms": round((perf_counter() - started) * 1000, 3),
        "provider_calls": 0, "provider_certification": False,
    }


TIME_TOKEN = re.compile(r"^@now(?:([+-]\d{1,5})([mhd]))?$")
UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def resolve_times(value: Any, now: datetime) -> Any:
    """Fixture times are written relative to the run (`@now-5m`, `@now+20d`) so freshness rules stay testable."""
    if isinstance(value, dict):
        return {k: resolve_times(v, now) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_times(v, now) for v in value]
    if isinstance(value, str) and (match := TIME_TOKEN.match(value)):
        amount, unit = match.groups()
        return (now + timedelta(**{UNITS[unit]: int(amount)}) if amount else now).isoformat()
    return value


def walk(skill: LoadedSkill, payload: dict[str, Any], config: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Follow an expert graph in shadow mode without a database, branching exactly as the engine does."""
    from pydantic import ValidationError

    from gluons.skills.domain.expert import decide, rule_results
    from gluons.skills.domain.verdicts import RULES, case_facts, run_rule, state_key

    graph = skill.contract.graph
    state: dict[str, Any] = {}
    path: list[str] = []
    node_id: str | None = graph.entry
    while node_id is not None and len(path) <= len(graph.nodes):
        node = graph.nodes[node_id]
        path.append(node_id)
        branch = None
        if node.primitive == "domain":
            fn = node.params.get("fn")
            if fn == "expert.screen":
                state["draft"] = prepare(skill.contract.slug, payload)
            elif fn == "expert.decide":
                state["decision"] = decide(state["draft"], rule_results(state), node.params)
                branch = state["decision"]["status"]
            elif fn in RULES:
                raw = case_facts(payload, node.params)
                if raw is None and node.params.get("facts_from"):
                    if not node.params.get("optional"):
                        return {"outcome": "failed", "error": f"missing {node.params['facts_from']}", "path": path}
                    branch = "skipped"
                else:
                    try:
                        state[state_key(fn)] = result = run_rule(fn, raw, config, now)
                    except ValidationError as exc:
                        return {"outcome": "failed", "error": str(exc.errors()[0]["loc"]), "path": path}
                    branch = result["status"]
            else:
                raise validation_failed(f"{node_id} uses {fn}, which the expert evaluation cannot run.")
        elif node.primitive == "human_review":
            branch = "shadow"
        elif node.primitive in ("complete", "escalate"):
            outcome = node.params.get("outcome", "completed") if node.primitive == "complete" else "escalated_to_human"
            return {"outcome": outcome, "terminal": node_id, "decision": state.get("decision"), "path": path}
        else:
            raise validation_failed(f"{node_id} uses {node.primitive}, which the expert evaluation cannot run.")
        node_id = node.branches.get(branch, node.next) if branch in node.branches else node.next
    return {"outcome": "failed", "error": "the graph ended without an outcome", "path": path}


def compare(expected: dict[str, Any], got: dict[str, Any]) -> list[str]:
    decision = got.get("decision") or {}
    codes = {kind: {r["code"] for r in decision.get(f"{kind}_reasons", [])} for kind in ("blocked", "review")}
    failures = []
    for key, value in expected.items():
        if key == "outcome":
            ok = got["outcome"] == value
        elif key == "status":
            ok = decision.get("status") == value
        elif key == "blocked_codes":
            ok = codes["blocked"] == set(value)
        elif key == "review_codes_include":
            ok = set(value) <= codes["review"]
        elif key == "rules_run":
            ok = decision.get("rules_run") == sorted(value)
        else:
            ok = False
        if not ok:
            failures.append(key)
    return failures


def rule_suite(skill_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Run an expert package's fixtures through its own graph. Deterministic, local and provider-free."""
    skill = get_registry().loaded(skill_id)
    entry = skill.contract.graph.nodes[skill.contract.graph.entry]
    if entry.primitive != "domain" or entry.params.get("fn") != "expert.screen":
        raise validation_failed("Use the evaluation that matches this skill's graph.")
    fixtures = json.loads((Path(get_settings().skills_dir) / skill.contract.slug / "evals.json").read_text(encoding="utf-8"))
    now = now or datetime.now(UTC)
    started = perf_counter()
    cases = []
    for fixture in fixtures["cases"]:
        payload = resolve_times(fixture["input"], now)
        config = {"guardrails": {**fixtures.get("guardrails", {}), **fixture.get("guardrails", {})}}
        got = walk(skill, payload, config, now)
        failures = compare(fixture["expected"], got)
        cases.append({"id": fixture["id"], "passed": not failures, "failed_assertions": failures, "outcome": got["outcome"],
                      "status": (got.get("decision") or {}).get("status")})
    return {
        "skill_id": skill.contract.slug, "version": skill.contract.version, "contract_hash": skill.contract_hash,
        "scope": "deterministic_rules_shadow", "passed": bool(cases) and all(case["passed"] for case in cases),
        "cases": cases, "duration_ms": round((perf_counter() - started) * 1000, 3),
        "provider_calls": 0, "provider_certification": False,
    }
