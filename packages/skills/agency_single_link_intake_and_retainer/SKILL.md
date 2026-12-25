# Agency Single-Link Intake and Retainer

Build one link that books a call, takes the deposit and confirms scope; confirm each booking only on its own paid deposit; and score retainer health with an ROI estimate labelled by its basis.

For `productized_service_agency`, `retainer_b2b_agency`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `intake`: Services, prices, deposit percentages and lead response time. Judged by `growth.build_single_link_agency_intake`.
- `booking`: The booking readback, the deposit readback and scope acceptance. Judged by `growth.reconcile_booking_deposit`.
- `retainer`: Hours, deliverables, response times and attributed value for one client. Judged by `growth.score_retainer_health_and_roi`.

At least one part is needed. Hard-constraint facts: `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `deposit_pct_min`, `deposit_pct_max`, `speed_to_lead_minutes`. A case that carries its own guardrails is refused.

## Planned provider operations

- Create the booking link and deposit checkout (calcom). Not a registered action yet; recorded as `not_executed`.
- Invoice the retainer (stripe). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
