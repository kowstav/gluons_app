"""Every alert Gluons can raise, when it is raised and what the person should do. `docs/runbooks/ALERTS.md` is written from this."""
from __future__ import annotations

from typing import NamedTuple


class Alert(NamedTuple):
    emailed: bool
    when: str
    do: str


ALERTS: dict[str, Alert] = {
    # Work that waits on a person
    "approval_requested": Alert(True, "A write, a message or an unclear order needs a decision.", "Open the approval inbox and decide. It expires if nobody does."),
    "human_escalation": Alert(True, "A task ended and handed its case to a person, and nobody had seen it yet.", "Open the task and finish the case by hand."),
    "run_failed": Alert(True, "A task stopped after its retries.", "Open the task, read the reason, then submit the work again or finish it by hand."),
    "reconciliation_required": Alert(True, "A write was sent and its result is unclear or differs from the approval.",
                                     "Open Problems to settle and press Check now. Never enter the record again before checking."),
    "stale_action": Alert(True, "A write has had no clear answer for too long, for example after a crash.", "Open Problems to settle and check the record."),
    "job.dead_letter": Alert(True, "A background job ran out of retries.", "Open the incident. Run it again if that is offered, otherwise resolve it with a note."),
    "provider_webhook.dead_letter": Alert(True, "An update from a connected service could not be processed.", "Open the provider's page and retry the event."),
    "trial_safety_escalation": Alert(True, "A draft trial met an emergency.", "Act on the case yourself now. Gluons never contacts emergency services."),
    # Accounts
    "connection_needs_reauth": Alert(True, "A connected account refused Gluons.", "Reconnect it. The work that waited then continues by itself."),
    "provider_unreachable": Alert(True, "A connected service has not answered for several minutes.",
                                  "Check whether it is down. Work continues by itself for a day, so enter nothing by hand meanwhile."),
    "connection_token_expiring": Alert(True, "An account's access ends soon.", "Reconnect it before the date in the alert."),
    "connection_removed": Alert(True, "A store or WhatsApp account removed Gluons' access.", "Connect it again if that was a mistake."),
    "gmail_permission_ending": Alert(True, "Permission to read a mailbox ends within seven days.", "Renew it on the Connections page."),
    "gmail_permission_ended": Alert(True, "Permission to read a mailbox has ended, so new orders wait in the mailbox.", "Renew it on the Connections page."),
    "gmail_label_missing": Alert(True, "A label that Gluons reads no longer exists.", "Put the label back in Gmail, or choose another label."),
    "gmail_message_unreadable": Alert(True, "An email could not be read safely.", "Open it in Gmail and enter the order by hand if it is one."),
    "gmail_attachment_review": Alert(True, "An order email has an attachment Gluons won't read.", "Open the email and enter the order by hand."),
    "connection_changed": Alert(True, "A store took back something it let Gluons do, or Meta limited or turned off a WhatsApp account.", "Open the account at the provider and settle it there. Work that needs it waits until then."),
    # Money and parcels
    "payment_dispute": Alert(True, "A customer's bank opened a dispute, or a dispute was lost.",
                             "Answer it at the payment provider before its deadline. Gluons never answers a dispute for you."),
    "parcel_needs_you": Alert(True, "Gluons stopped tracking a parcel: the courier returned or lost it, it showed no delivery for 30 days, or the account can't be read.",
                              "Follow the parcel with the courier, then settle it with the customer."),
    # Unusual activity
    "anomaly_spend_spike": Alert(True, "Recorded spending is far above the week before.", "Open Costs, then pause the automation or lower its budget."),
    "anomaly_token_loop": Alert(True, "One task used far more model calls than usual.", "Open the task and cancel it if it is going in circles."),
    "anomaly_failed_events": Alert(True, "Many tasks failed in a day.", "Check Connections first. An account that stopped working is the usual cause."),
    "alerts_grouped": Alert(True, "More than five alerts of one kind came within an hour.", "Open the feed. Deal with the cause before the single alerts."),
    # Setup and permissions
    "policy_activation_requested": Alert(True, "An assistant prepared a permission for you to sign.", "Read the exact limits and sign or refuse in Gluons Web."),
    "policy_change_requested": Alert(True, "An assistant asked to change a signed permission.", "Compare the change with what you signed, then sign or refuse."),
    "assist_requested": Alert(True, "Someone asked to help with your setup.", "Allow it only if you know the person. It ends by itself."),
    "assist_completed": Alert(False, "Assisted setup finished and the helper's access ended.", "Read what they changed."),
    "trial_expired": Alert(True, "A trial ended.", "Read its report, then decide whether to start another or turn the automation on."),
    "automation_cancelled": Alert(False, "An automation was cancelled.", "Nothing. Records already written stay as they are."),
    "shopify_data_request": Alert(True, "Shopify passed on a customer's request about their data.", "Answer it from Your data within the time the alert gives."),
}


def table() -> str:
    rows = ["| Alert | Email | When | What to do |", "| --- | --- | --- | --- |"]
    return "\n".join(rows + [f"| `{kind}` | {'Yes' if alert.emailed else 'Feed only'} | {alert.when} | {alert.do} |" for kind, alert in ALERTS.items()])
