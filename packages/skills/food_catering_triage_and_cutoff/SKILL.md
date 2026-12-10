# Food and Catering Triage and Cutoff

Check each catering or custom-order request against the advance cutoff and remaining capacity, and send every allergen, dietary or food-safety request to a person with the statements carried verbatim.

For `local_food_bakery_catering`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `request`: Event date, guests, remaining capacity and any dietary notes. Judged by `growth.triage_food_or_catering_intent`.

At least one part is needed. Hard-constraint facts: `allergen_statements`, `substitutions`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `advance_cutoff_hours`. A case that carries its own guardrails is refused.

## Planned provider operations

- Reply with a quote and deposit link (gmail). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
