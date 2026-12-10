# Local Service Dispatch and Quote

Escalate emergencies before anything else, schedule with the verified OR-Tools dispatcher, recompute quotes from their lines, keep deposits in range and invoice completed work only with field evidence.

For `local_home_service`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `quote`: Quote lines, tax, the quoted total, deposit, validity and field evidence. Judged by `growth.check_service_quote_and_deposit`.

At least one part is needed. Hard-constraint facts: `emergency_reported`, `emergency_contacts`, `dispatch_problem`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `deposit_pct_min`, `deposit_pct_max`. A case that carries its own guardrails is refused.

## Planned provider operations

- Book the visit and take the deposit (calcom). Not a registered action yet; recorded as `not_executed`.
- Send the final invoice (stripe). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
