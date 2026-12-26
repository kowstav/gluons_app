# Alerts and what to do about them

Every alert the product can raise. The table comes from `apps/api/src/gluons/alert_catalog.py`, and a test fails if code raises an alert that isn't in it or if this page falls behind. After changing the catalog, run `python -c "from gluons.alert_catalog import table; print(table())"` and paste the result between the markers.

## How an alert reaches a person

- **In the feed:** always, at once, for the people whose role it concerns.
- **By email:** for everything marked Yes, within about a minute, to verified addresses of the owner or the role chosen in alert settings. Quiet hours and escalation to the owner apply where they are set.
- **When many come at once:** the first five of a kind in an hour are emailed. One more email says there are others, and the rest stay in the feed. Safety alerts are never held back.
- **When an email doesn't go out:** delivery is retried for a day. After 15 minutes without success, the alert in the feed says that no email went out.

## The alerts

<!-- alerts:start -->
| Alert | Email | When | What to do |
| --- | --- | --- | --- |
| `approval_requested` | Yes | A write, a message or an unclear order needs a decision. | Open the approval inbox and decide. It expires if nobody does. |
| `human_escalation` | Yes | A task ended and handed its case to a person, and nobody had seen it yet. | Open the task and finish the case by hand. |
| `run_failed` | Yes | A task stopped after its retries. | Open the task, read the reason, then submit the work again or finish it by hand. |
| `reconciliation_required` | Yes | A write was sent and its result is unclear or differs from the approval. | Open Problems to settle and press Check now. Never enter the record again before checking. |
| `stale_action` | Yes | A write has had no clear answer for too long, for example after a crash. | Open Problems to settle and check the record. |
| `job.dead_letter` | Yes | A background job ran out of retries. | Open the incident. Run it again if that is offered, otherwise resolve it with a note. |
| `provider_webhook.dead_letter` | Yes | An update from a connected service could not be processed. | Open the provider's page and retry the event. |
| `trial_safety_escalation` | Yes | A draft trial met an emergency. | Act on the case yourself now. Gluons never contacts emergency services. |
| `connection_needs_reauth` | Yes | A connected account refused Gluons. | Reconnect it. The work that waited then continues by itself. |
| `provider_unreachable` | Yes | A connected service has not answered for several minutes. | Check whether it is down. Work continues by itself for a day, so enter nothing by hand meanwhile. |
| `connection_token_expiring` | Yes | An account's access ends soon. | Reconnect it before the date in the alert. |
| `connection_removed` | Yes | A store or WhatsApp account removed Gluons' access. | Connect it again if that was a mistake. |
| `gmail_permission_ending` | Yes | Permission to read a mailbox ends within seven days. | Renew it on the Connections page. |
| `gmail_permission_ended` | Yes | Permission to read a mailbox has ended, so new orders wait in the mailbox. | Renew it on the Connections page. |
| `gmail_label_missing` | Yes | A label that Gluons reads no longer exists. | Put the label back in Gmail, or choose another label. |
| `gmail_message_unreadable` | Yes | An email could not be read safely. | Open it in Gmail and enter the order by hand if it is one. |
| `gmail_attachment_review` | Yes | An order email has an attachment Gluons won't read. | Open the email and enter the order by hand. |
| `connection_changed` | Yes | A store took back something it let Gluons do, or Meta limited or turned off a WhatsApp account. | Open the account at the provider and settle it there. Work that needs it waits until then. |
| `payment_dispute` | Yes | A customer's bank opened a dispute, or a dispute was lost. | Answer it at the payment provider before its deadline. Gluons never answers a dispute for you. |
| `parcel_needs_you` | Yes | Gluons stopped tracking a parcel: the courier returned or lost it, it showed no delivery for 30 days, or the account can't be read. | Follow the parcel with the courier, then settle it with the customer. |
| `anomaly_spend_spike` | Yes | Recorded spending is far above the week before. | Open Costs, then pause the automation or lower its budget. |
| `anomaly_token_loop` | Yes | One task used far more model calls than usual. | Open the task and cancel it if it is going in circles. |
| `anomaly_failed_events` | Yes | Many tasks failed in a day. | Check Connections first. An account that stopped working is the usual cause. |
| `alerts_grouped` | Yes | More than five alerts of one kind came within an hour. | Open the feed. Deal with the cause before the single alerts. |
| `policy_activation_requested` | Yes | An assistant prepared a permission for you to sign. | Read the exact limits and sign or refuse in Gluons Web. |
| `policy_change_requested` | Yes | An assistant asked to change a signed permission. | Compare the change with what you signed, then sign or refuse. |
| `assist_requested` | Yes | Someone asked to help with your setup. | Allow it only if you know the person. It ends by itself. |
| `assist_completed` | Feed only | Assisted setup finished and the helper's access ended. | Read what they changed. |
| `trial_expired` | Yes | A trial ended. | Read its report, then decide whether to start another or turn the automation on. |
| `automation_cancelled` | Feed only | An automation was cancelled. | Nothing. Records already written stay as they are. |
| `shopify_data_request` | Yes | Shopify passed on a customer's request about their data. | Answer it from Your data within the time the alert gives. |
<!-- alerts:end -->

## Answering a support question

1. Ask for the business name and the time, never for a password, a code or a key.
2. Find the alert's kind in the table and follow the last column.
3. If a write is involved, check the record at the provider before anyone sends or enters it again.
4. If the same alert returns after its fix, treat it as an incident and follow `incidents.md`.
