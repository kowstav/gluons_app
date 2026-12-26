"""Why a task stopped and what to do about it, in words an owner uses.

Built only from codes the runtime recorded. A code with no entry says that it isn't known. Nothing is guessed.
"""
from __future__ import annotations

import re
from typing import Any, NamedTuple


class Cause(NamedTuple):
    what: str
    next: str
    link: str | None = None  # Where the owner does it.
    itself: bool = False  # It goes on by itself.


APPROVE, CONNECT, SETTLE, COSTS, SAFETY = "/approvals", "/connections", "/incidents", "/costs", "/security"
SIGN = "Open the automation, read the limits and sign the permission again."
NOTHING_SENT = "Nothing was sent. "

CAUSES: dict[str, Cause] = {
    # Accounts
    "CONNECTION_REQUIRED": Cause("No account is connected for this step.", "Connect the account. The task then goes on.", CONNECT),
    "CONNECTION_NOT_HEALTHY": Cause("The connected account needs attention.", "Reconnect it. The task then goes on.", CONNECT),
    "CONNECTION_REAUTH_REQUIRED": Cause("The connected account stopped accepting Gluons.", "Reconnect it. The task then goes on.", CONNECT),
    "ACCOUNT_IDENTITY_UNCONFIRMED": Cause("You haven't confirmed that this is the right account.", "Check the account name and confirm it.", CONNECT),
    "PROVIDER_SCOPE_MISSING": Cause("The account doesn't allow Gluons to do this.", "Connect it again and allow what the page asks for.", CONNECT),
    "CONNECTION_NOT_IN_POLICY": Cause("The permission you signed covers another account.", SIGN),
    "PROVIDER_UNREACHABLE": Cause("The connected service can't be reached.", "Wait. Gluons tries again for a day.", None, True),
    "PROVIDER_UNAVAILABLE": Cause("The connected service was busy or down.", "Wait. Gluons tries again.", None, True),
    "EXTERNAL_UNAVAILABLE": Cause("The connected service was busy or down.", "Wait. Gluons tries again.", None, True),
    "TRANSPORT_ERROR": Cause("The connection to the service broke off.", "Wait. Gluons tries again.", None, True),
    # Writes
    "OUTCOME_UNCERTAIN": Cause("A record was sent and no clear answer came back, so it may exist.", "Check it before you enter anything by hand.", SETTLE),
    "VERIFICATION_PENDING": Cause("The record was written and Gluons couldn't read it back yet.", "Check it before you enter anything by hand.", SETTLE),
    "ORDER_NOT_VERIFIED": Cause("The order couldn't be confirmed in your system.", "Check it before you enter anything by hand.", SETTLE),
    "READBACK_MISMATCH": Cause("The record in your system differs from what you approved.", "Compare the two and correct your system.", SETTLE),
    "PROVIDER_REJECTED": Cause("The connected service refused the record.", "Read its reason below and correct the data. Trying again unchanged won't help."),
    "ACTION_CLOSED_BY_PERSON": Cause("Someone closed this write by hand.", "Nothing. Gluons won't send it again."),
    "IDEMPOTENCY_PAYLOAD_MISMATCH": Cause("The same order came again with different contents.", NOTHING_SENT + "Compare the two messages and approve the right one.", SETTLE),
    "INVALID_ACTION_INPUT": Cause("The data for this step is incomplete or has the wrong form.", NOTHING_SENT + "Correct the missing detail and start the task again."),
    "CONCURRENT_ATTEMPT": Cause("Another worker was already on this step.", "Wait. Gluons tries again.", None, True),
    # Permission
    "NO_ACTIVE_POLICY": Cause("No signed permission covers this.", SIGN),
    "POLICY_EXPIRED": Cause("The permission you signed has ended.", SIGN),
    "POLICY_REVOKED": Cause("The permission for this was withdrawn.", SIGN),
    "POLICY_NOT_APPROVED": Cause("The permission for this isn't signed yet.", SIGN),
    "POLICY_SIGNATURE_INVALID": Cause("The signed permission no longer matches its signature, so Gluons doesn't trust it.", SIGN + " If you didn't change anything, tell support."),
    "POLICY_MODE_MISMATCH": Cause("The permission you signed is for another way of working.", SIGN),
    "POLICY_CURRENCY_MISMATCH": Cause("The amount is in a currency your permission doesn't cover.", SIGN),
    "ACTION_NOT_GRANTED": Cause("Your permission doesn't include this action.", SIGN),
    "ACTION_NOT_ALLOWLISTED": Cause("Gluons doesn't offer this action.", NOTHING_SENT + "Do this step yourself."),
    "ACTION_NOT_DECLARED_BY_SKILL": Cause("This automation isn't built to do that.", NOTHING_SENT + "Do this step yourself."),
    "POLICY_DENIED": Cause("Your limits don't allow this.", "Read the exact reason below, or change the limit and sign it."),
    "APPROVAL_ALREADY_USED": Cause("That approval was already used once.", "Approve the new request if it is right.", APPROVE),
    "APPROVAL_EXPIRED": Cause("The approval ran out before it was used.", "Gluons asks you again. Decide there.", APPROVE),
    "POLICY_REQUIRES_APPROVAL": Cause("Your limits say a person decides this.", "Approve or refuse it.", APPROVE),
    "SUPERVISED_MODE": Cause("While this is supervised, you approve every write.", "Approve or refuse it.", APPROVE),
    "MODE_FORBIDS_EXTERNAL_WRITES": Cause("This is a trial, and trials write nothing.", "Nothing. Turn the automation on when the trial is good enough."),
    "AUTOMATION_NOT_RUNNABLE": Cause("The automation is paused, stopped or waiting.", "Resume it when you want it to go on."),
    "AUTOMATION_REQUIRED": Cause("This step belongs to no automation.", "Start it from an automation."),
    "EMERGENCY_STOP_ACTIVE": Cause("The emergency stop is on, so nothing goes out.", "Release the stop when it is safe.", SAFETY),
    "CATEGORY_PAUSED": Cause("You paused this kind of action for the whole business.", "Turn it on again when you want it.", SAFETY),
    "TENANT_MISSING": Cause("The business for this task couldn't be found.", "Tell support. Nothing was sent."),
    # Money
    "BUDGET_EXCEEDED": Cause("The monthly budget is used up.", "Raise it, or wait for the next month. The task then goes on.", COSTS),
    "MONTHLY_SPEND_LIMIT_EXCEEDED": Cause("This would pass the monthly limit you signed.", "Sign a higher limit, or wait for the next month."),
    "PER_ACTION_LIMIT_EXCEEDED": Cause("This is above the limit for one action.", "Sign a higher limit, or do this one yourself."),
    # Messages
    "CONSENT_MISSING": Cause("This person hasn't agreed to be contacted.", NOTHING_SENT + "Ask them another way first."),
    "RECIPIENT_NOT_ALLOWED": Cause("Your limits don't cover this recipient.", NOTHING_SENT + "Add them to the permission, or write to them yourself."),
    "RECIPIENT_DOMAIN_NOT_ALLOWED": Cause("Your limits don't cover this recipient's company.", NOTHING_SENT + "Add it to the permission, or write to them yourself."),
    "RECIPIENT_NOT_VERIFIED_CUSTOMER": Cause("This recipient isn't a known customer.", NOTHING_SENT + "Add the customer first."),
    # Models
    "MODEL_EVALUATION_REQUIRED": Cause("No language model has passed the tests for this work.", "Nothing. The fixed rules and a person cover it."),
    "MODEL_UNAVAILABLE": Cause("The language model didn't answer.", "Wait. If it stays that way, a person does this step.", None, True),
    "MODEL_INPUT_TOO_LARGE": Cause("The message is too long for the language model.", "Do this one by hand."),
    "MODEL_INVALID_USAGE": Cause("The language model's cost couldn't be read, so its answer wasn't used.", "Do this one by hand."),
    # Safety
    "SIDE_EFFECT_BLOCKED": Cause("A step tried to write without passing the permission check, and Gluons blocked it.", "Tell support. Nothing was sent."),
    "NO_CONNECTOR_FOR_PROVIDER": Cause("Gluons can't work with this service yet.", NOTHING_SENT + "Do this step yourself."),
}
UNKNOWN = Cause("Gluons recorded a problem it has no plain explanation for.", "Look at the stored record below, and send it to support if it isn't clear.")
_EXCEPTION = re.compile(r"\s*\w+(Error|Exception|Timeout)\b")
_CODE = re.compile(r"\b[A-Z][A-Z]+(?:_[A-Z]+)+\b")


def explain(*recorded: Any, ended: bool = False) -> dict[str, Any] | None:
    """The first recorded code that says something the owner can act on. None when nothing went wrong."""
    text = " ".join(str(item) for item in recorded if item)
    if not text:
        return None
    codes = list(dict.fromkeys(_CODE.findall(text)))
    known = [code for code in codes if code in CAUSES]
    # A service that is down explains more than "no answer came back", and a person's part comes before a wait.
    known.sort(key=lambda code: (CAUSES[code].itself, code in ("PROVIDER_UNAVAILABLE", "POLICY_DENIED")))
    code = known[0] if known else None
    cause = CAUSES[code] if code else UNKNOWN
    if not codes and not _EXCEPTION.match(text):
        # The step already said it in words, such as which rule or stock figure is missing.
        cause = Cause(text[:500], "Correct it and start the task again.")
    if ended and cause.itself:
        cause = cause._replace(next="Gluons has stopped trying. Start the task again once the service works.", itself=False)
    return {"code": code or (codes[0] if codes else None), "what_happened": cause.what, "what_to_do": cause.next, "link": cause.link,
            "continues_by_itself": cause.itself}
