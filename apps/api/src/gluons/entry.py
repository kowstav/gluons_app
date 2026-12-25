"""One way in from a chat: the owner's own words, and the single next step that fits them.

Planning a business and handing over existing work are two saved flows. This picks between them, finds what the
owner already started in either, and says which business the chat works for. It reads only and grants nothing.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from sqlalchemy import func, select

from gluons import discovery_sessions, identity, setup_sessions
from gluons.archetypes import service as archetypes
from gluons.authz import Principal, Role
from gluons.core import validation_failed
from gluons.db.models import Approval, Automation, Organization
from gluons.db.session import tenant_tx
from gluons.skills import catalog

Path = Literal["resume", "running_work", "new_business", "existing_work", "choose"]

_RESUME = re.compile(r"\b(?:continue|keep going|carry on|resume|pick up|where (?:was|were) (?:i|we)|left off|finish (?:setting|the setup|my setup|what)|my (?:plan|setup)|(?:other|last|previous) chat)\b", re.I)
_RUNNING = re.compile(r"\b(?:what(?:'s| is| are)? (?:running|happening|waiting|pending|going on)|status|pause|stop|cancel|how (?:is|are) (?:it|things|my)|approve|approvals?|anything (?:for|need)|need(?:s)? (?:me|my)|failed|went wrong|alerts?)\b", re.I)
_NEW = re.compile(
    r"\b(?:start|build|launch|open|create|set ?up|make|begin|grow|run)\b(?:\s+\S+){0,6}?\s*\b(?:business|store|shop|brand|company|agency|startup|boutique|side ?hustle|newsletter|marketplace|channel|course|podcast)\b|"
    r"\b(?:business|startup|side ?hustle|money[- ]?making) ideas?\b|\b(?:want|like|how) to (?:sell|start)\b|\bmake (?:me )?(?:some |a lot of |more )?money\b|\bmillion[- ]dollar\b", re.I)
_WORK = re.compile(
    r"\b(?:orders?|invoices?|stock|inventory|suppliers?|bookings?|appointments?|dispatch|technicians?|returns?|refunds?|leads?|emails?|inbox|calls?|quotes?|erp(?:next)?|"
    r"deliver(?:y|ies)|shipping|shipments?|payroll|claims?|tickets?|reports?|customers?)\b", re.I)
_OWNED = re.compile(r"\b(?:my|our|we|us|every|each|whenever|when|automate|take over|hand (?:off|over)|arrive|come in|incoming|handle)\b", re.I)

PATHS: dict[str, str] = {
    "new_business": "Plan and start a new business",
    "existing_work": "Hand over work I already do",
    "running_work": "See what is running or waiting for me",
}


def route(text: str) -> Path:
    """What the words ask for. Anything that could be two things is a question for the owner."""
    chosen = next((key for key, label in PATHS.items() if text.casefold().strip(" .") in (label.casefold(), key)), None)
    if chosen is not None:
        return chosen  # type: ignore[return-value]
    if _RESUME.search(text):
        return "resume"
    if _NEW.search(text):
        return "new_business"
    work = len({word.lower() for word in _WORK.findall(text)})
    if _RUNNING.search(text) and not re.search(r"\b(?:when|whenever|every)\b", text, re.I):
        return "running_work"
    if work and (work > 1 or _OWNED.search(text)):
        return "existing_work"
    return "choose"


def business(session: Any, principal: Principal) -> dict[str, Any]:
    """Shown with every setup answer, so nobody plans for the wrong business."""
    row = session.get(Organization, principal.tenant_id)
    return {"id": principal.tenant_id, "name": row.name if row is not None else None}


def _saved(principal: Principal) -> list[dict[str, Any]]:
    """What the owner started and didn't finish, newest first. Expired work can't go on, so it isn't offered."""
    if principal.role != Role.OWNER:
        return []
    found = []
    plan = discovery_sessions.latest_open(principal)
    if plan is not None:
        found.append({"kind": "business_plan", "id": plan["discovery_session_id"], "title": plan["chain"]["title"], "expires_at": plan["expires_at"],
                      "waiting_for": (plan["question"] or {}).get("prompt"),
                      "tool": "get_business_discovery_state", "arguments": {"discovery_session_id": plan["discovery_session_id"]}})
    for item in setup_sessions.list_guided(principal):
        if item["expired"] or item["status"] == "workflow_linked":
            continue
        found.append({"kind": "existing_work" if item["intent"] == "delegate_workflow" else "business_setup", "id": item["id"],
                      "title": (item["workflow_type"] or "a new setup").replace("_", " "), "expires_at": item["expires_at"],
                      "waiting_for": item["next_question_id"] and item["next_question_id"].replace("_", " "),
                      "tool": "get_workflow_setup", "arguments": {"setup_id": item["id"]}})
    return found


def _step(tool: str, say: str, **arguments: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "instruction": say}


def begin(principal: Principal, request: str) -> dict[str, Any]:
    principal.require("skills:read")
    text = " ".join(request.replace("’", "'").split())
    if not 2 <= len(text) <= 1000:
        raise validation_failed("Say in a few words what you want to do.")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        here = business(session, principal)
        running = session.scalar(select(func.count()).select_from(Automation).where(Automation.status.in_(("active", "trial_shadow", "trial_replay", "paused"))))
        waiting = session.scalar(select(func.count()).select_from(Approval).where(Approval.status == "pending"))
    others = sum(1 for item in identity.list_organizations(principal.user_id) if item["id"] != principal.tenant_id) if principal.user_id else 0
    saved = _saved(principal)
    path: Path = route(text)
    question = None
    options: list[dict[str, Any]] = []
    if path == "resume" and not saved:
        path = "running_work" if running else "choose"
    if path in ("new_business", "existing_work") and principal.role != Role.OWNER:
        next_step = _step("list_running_tasks", "Only the owner can plan a business or hand over work. Say so, and offer what is already running.")
        path = "running_work"
    elif path == "resume":
        first = saved[0]
        next_step = _step(first["tool"], "Continue this, and ask its current question." if len(saved) == 1
                          else "Several are open. Ask which one, naming them by title, then use its own tool and arguments.", **first["arguments"])
    elif path == "running_work":
        next_step = _step("list_pending_approvals" if waiting else "list_running_tasks", "Say what waits for the owner first, then what is running.")
    elif path == "new_business":
        match = archetypes.match_goal(principal, text[:300])["match"]
        open_plan = next((item for item in saved if item["kind"] == "business_plan"), None)
        if open_plan is not None:
            next_step = _step(open_plan["tool"], "A plan is already open. Ask whether to continue it or start fresh. For a fresh start, call "
                              "drop_business_discovery for this one if the owner no longer wants it, then start_business_discovery.", **open_plan["arguments"])
        elif match is not None:
            next_step = _step("start_business_discovery", f"Start with {match['display_name']} and ask only the returned question. The owner can choose another type.",
                              archetype_id=match["archetype_id"])
        else:
            next_step = _step("start_business_discovery", "Ask only the returned question.")
    elif path == "existing_work":
        options = [{"skill_id": item["id"], "title": item["title"], "missing_connections": item["missing_connections"]}
                   for item in catalog.discover(principal, text, limit=3)["opportunities"]]
        next_step = _step("start_workflow_setup", "Start the setup and ask only its current question. The options show what could take the work over.", intent="delegate_workflow")
    else:
        question = {"prompt": "What would you like to do first?", "choices": [{"value": key, "label": label} for key, label in PATHS.items()]}
        if saved:
            question["choices"].insert(0, {"value": "resume", "label": f"Continue {saved[0]['title']}"})
        next_step = _step("start_here", "Ask this one question, then call start_here again with the label the owner chose.")
    return {
        "business": here, "path": path, "question": question, "next_step": next_step, "saved": saved, "options": options,
        "work": {"automations": running, "waiting_for_approval": waiting},
        "other_businesses": others,
        **({"switch_business": "This chat works only for the business above. To use another one, the owner connects Gluons again and chooses it there."} if others else {}),
        "notice": "Nothing was started or changed.",
    }
