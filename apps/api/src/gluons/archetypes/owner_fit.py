"""Owner fit: four questions that decide which launch steps Gluons handles and which stay with the owner.

The split is deterministic and published, so an assistant can explain it and the owner can change it.
It never grants authority. Anything that spends money, reaches customers or signs the owner in is
always the owner's decision, whatever the answers say; automations still need a signed owner policy.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from gluons.archetypes.catalog import Archetype, Milestone, get_catalog
from gluons.authz import Principal
from gluons.core import validation_failed

Bucket = Literal["gluons", "you_decide", "you_do"]

QUESTIONS: tuple[dict[str, Any], ...] = (
    {"id": "selling_experience", "prompt": "Have you sold online before?", "choices": [
        {"id": "never", "label": "Never, this is my first time"},
        {"id": "a_little", "label": "A little, on a marketplace or social"},
        {"id": "experienced", "label": "Yes, I've run a store"}]},
    {"id": "creative_assets", "prompt": "Do you have the designs or content ready?", "choices": [
        {"id": "ready", "label": "Yes, I have them"},
        {"id": "can_create", "label": "Not yet, but I can make them"},
        {"id": "need_help", "label": "I'll need help with that"}]},
    {"id": "weekly_hours", "prompt": "How much time can you give it each week?", "choices": [
        {"id": "under_5", "label": "Under 5 hours"},
        {"id": "5_10", "label": "5 to 10 hours"},
        {"id": "10_plus", "label": "More than 10 hours"}]},
    {"id": "hands_on", "prompt": "How hands-on do you want to be?", "choices": [
        {"id": "handle_it", "label": "Handle what you can, ask me to approve"},
        {"id": "draft_for_me", "label": "Prepare it, I'll make the calls"},
        {"id": "show_me", "label": "Show me how, I'll do most of it"}]},
)
_ALLOWED = {q["id"]: {c["id"] for c in q["choices"]} for q in QUESTIONS}

GUARDRAILS = (
    "Nothing is published, sent to customers or paid for without your approval.",
    "Connecting an account lets Gluons read it. Acting needs a separate approval with a spending limit.",
    "New automations start with a practice run that sends nothing, so you see what they would do before they do it.",
)

_CREATIVE = re.compile(r"\b(designs?|artwork|mockups?|brand(ing)?|logo|content|recipes?|menu|lessons?|course|write|writing|photos?)\b", re.I)
_MONEY = re.compile(r"^(order|buy|purchase|pay|hire|stock|fund)\b|\b(budget|deposit|ad spend|payroll)\b", re.I)
_POLICY = re.compile(r"\b(polic(y|ies)|returns?|terms|cutoff|compliance|legal|tax|gst|vat|licen[cs]e|insurance)\b", re.I)
_REVIEW = re.compile(r"\b(review|re-check|check|monitor|reconcile|track|exceptions?|audit)\b", re.I)
_PUBLISH = re.compile(r"^(publish|launch|go live|announce|send)\b", re.I)


def questions(principal: Principal, archetype_id: str) -> dict[str, Any]:
    principal.require("skills:read")
    archetype = get_catalog().get(archetype_id)
    return {"archetype_id": archetype.id, "display_name": archetype.display_name, "questions": list(QUESTIONS),
            "instruction": "Ask these one at a time, then call assess_owner_fit with every answer."}


def _validated(answers: dict[str, Any]) -> dict[str, str]:
    problems = [name for name in _ALLOWED if answers.get(name) not in _ALLOWED[name]]
    extra = sorted(set(answers) - set(_ALLOWED))
    if problems or extra:
        detail = [f"{name} must be one of {', '.join(sorted(_ALLOWED[name]))}" for name in problems]
        detail += [f"{name} is not an owner-fit question" for name in extra]
        raise validation_failed("Check the owner-fit answers: " + "; ".join(detail))
    return {name: str(answers[name]) for name in _ALLOWED}


def _place(milestone: Milestone, fit: dict[str, str]) -> tuple[Bucket, str]:
    text = f"{milestone.id.replace('_', ' ')} {milestone.title}"
    new = fit["selling_experience"] == "never"
    style = fit["hands_on"]
    if milestone.setup_area:
        return "you_decide", "Approve one sign-in. Gluons sets up the rest and checks it works."
    if milestone.skill:
        if style == "show_me":
            return "you_decide", "Gluons drafts it. You review each draft before it runs."
        return "gluons", "Gluons practises this first without sending anything, then asks before it goes out."
    if _MONEY.search(milestone.title):
        return "you_decide", "This spends money, so Gluons prepares the options and you choose."
    if _PUBLISH.search(milestone.title):
        return "you_decide", "Gluons gets it ready and checks it. You give the go-ahead to publish."
    if _POLICY.search(text):
        if new or style == "handle_it":
            return "gluons", "Gluons drafts it from the rules for your market. You approve the final wording."
        return "you_decide", "Gluons drafts the options and the rules behind them. You decide."
    if _CREATIVE.search(text):
        if fit["creative_assets"] in {"ready", "can_create"}:
            return "you_do", "This is your work. Gluons checks it against the specs before it's used."
        return "gluons", "Gluons writes a brief and shortlists options for you to pick from."
    if _REVIEW.search(text):
        return "gluons", "Gluons keeps watch and tells you only when something needs you."
    if style == "show_me":
        return "you_do", "Gluons shows you the steps and checks your work."
    if style == "draft_for_me" or fit["weekly_hours"] == "10_plus":
        return "you_decide", "Gluons prepares it and you make the call."
    return "gluons", "Gluons handles it and reports back."


def _read(fit: dict[str, str], archetype: Archetype) -> str:
    experience = {"never": "a first-time seller", "a_little": "someone who has sold a little",
                  "experienced": "an experienced seller"}[fit["selling_experience"]]
    assets = {"ready": "with your own designs ready", "can_create": "who will make the designs",
              "need_help": "who needs help with designs"}[fit["creative_assets"]]
    hours = {"under_5": "under 5 hours", "5_10": "5 to 10 hours", "10_plus": "more than 10 hours"}[fit["weekly_hours"]]
    warning = ""
    if fit["weekly_hours"] == "under_5" and archetype.weekly_hours_min > 5:
        warning = f" This business usually needs about {archetype.weekly_hours_min} hours a week, so Gluons takes on more."
    return f"You're {experience} {assets}, with {hours} a week.{warning}"


def assess(principal: Principal, archetype_id: str, answers: dict[str, Any]) -> dict[str, Any]:
    """Split the archetype's 30-day roadmap into what Gluons handles, what you decide and what you do."""
    principal.require("skills:read")
    archetype = get_catalog().get(archetype_id)
    fit = _validated(answers)
    if fit["weekly_hours"] == "under_5" and fit["hands_on"] == "show_me":
        fit = {**fit, "hands_on": "draft_for_me"}  # too little time to do most of it yourself
    split: dict[str, list[dict[str, Any]]] = {"gluons": [], "you_decide": [], "you_do": []}
    for phase_id, phase_label, milestones in archetype.thirty_day_roadmap.phases():
        for milestone in milestones:
            bucket, why = _place(milestone, fit)
            split[bucket].append({"id": milestone.id, "title": milestone.title, "phase": phase_id,
                                  "phase_label": phase_label, "why": why, "setup_area": milestone.setup_area,
                                  "skill": milestone.skill})
    total = sum(len(items) for items in split.values())
    return {
        "archetype_id": archetype.id, "display_name": archetype.display_name, "answers": answers,
        "summary": _read(fit, archetype), "split": split,
        "counts": {name: len(items) for name, items in split.items()},
        "gluons_share_pct": round(100 * len(split["gluons"]) / total) if total else 0,
        "guardrails": list(GUARDRAILS), "grants_authority": False,
        "next_step": {"tool": "materialize_business_blueprint",
                      "instruction": "Show the owner this split in three short lists, ask if it looks right, then build the blueprint."},
        "evidence": {"basis": "published_deterministic_rules", "measured": False},
    }
