"""Expert skill graphs: screen the case, judge each part with its business rule, then decide once.

Every expert package follows the same reviewable graph. `expert.screen` runs the shared draft checks
(input schema, source evidence, the untrusted-text scan and the skill's hard constraints). Each rule
node judges its own part of the case. `expert.decide` merges every finding into one decision that
branches to a stop, a person or a ready outcome. Nothing here calls a provider: the decision lists
the provider operations an authorised graph would perform later, each marked `not_executed`.
"""
from __future__ import annotations

from typing import Any

from gluons.runtime.step import StepContext, StepOutcome
from gluons.skills.contract import Node
from gluons.skills.domain.drafts import prepare_step
from gluons.skills.domain.verdicts import RULES, state_key
from gluons.skills.primitives import domain

# Hard-constraint stops that a person resolves rather than ones that stop the case outright.
REVIEW_STOPS = frozenset({"owner_approval_required", "ALLERGEN_CONFIRMATION_REQUIRED"})


def rule_results(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: state[state_key(name)] for name in sorted(RULES) if state_key(name) in state}


def decide(draft: dict[str, Any], results: dict[str, dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
    """One decision from the screen and every rule that ran. Any block wins, then any review."""
    blocked: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    stop_reasons = set()
    for stop in draft["hard_constraints"]["stops"]:
        stop_reasons.add(stop["reason"])
        target = review if stop["code"] in REVIEW_STOPS else blocked
        target.append({"source": "hard_constraint", "code": stop["code"], "reason": stop["reason"]})
    review += [{"source": "screen", "code": "screen_review", "reason": reason}
               for reason in draft["review_reasons"] if reason not in stop_reasons]
    for name, result in results.items():
        blocked += [{"source": name, "code": r["code"], "reason": r["reason"]} for r in result["blocked_reasons"]]
        review += [{"source": name, "code": r["code"], "reason": r["reason"]} for r in result["review_reasons"]]
    if not results:
        review.append({"source": "decide", "code": "no_case_facts", "reason": "No rule had facts to judge. Supply at least one case."})
    if params.get("always_review"):
        review.append({"source": "decide", "code": "qualified_review_required", "reason": str(params["always_review"])})
    status = "blocked" if blocked else "needs_review" if review else "pass"
    return {
        "skill_id": draft["skill_id"], "skill_version": draft["skill_version"], "status": status,
        "blocked_reasons": blocked, "review_reasons": review, "rules_run": sorted(results), "results": results,
        "planned_operations": [{**op, "status": "not_executed"} for op in params.get("planned_operations", [])],
        "escalation": draft["escalation"], "execution_scope": "draft_only",
        "external_actions_performed": 0, "verified_external_outcome": False,
    }


@domain("expert.screen")
def screen_step(ctx: StepContext, node: Node) -> StepOutcome:
    """The shared draft checks, under a name that marks the skill for runtime evaluation."""
    return prepare_step(ctx, node)


@domain("expert.decide")
def decide_step(ctx: StepContext, node: Node) -> StepOutcome:
    draft = ctx.state.get("draft")
    if not isinstance(draft, dict):
        return StepOutcome(kind="fail", error="The case was not screened before the decision.")
    decision = decide(draft, rule_results(ctx.state), node.params)
    reasons = [r["reason"] for r in decision["blocked_reasons"] + decision["review_reasons"]]
    return StepOutcome(output={"status": decision["status"], "rules_run": decision["rules_run"]}, branch=decision["status"],
                       state={"decision": decision, "review_reasons": reasons}, model_identifier="deterministic:expert-decision-v1")
