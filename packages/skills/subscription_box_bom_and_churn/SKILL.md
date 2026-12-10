# Subscription Box BOM and Churn

Allocate components for the cycle with skips and swaps, keep box stock separate from retail, match each box to its payment and shipment, and list churn risks for a retention review.

For `subscription_box_curated`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `allocation`: Variants, subscribers with skips and swaps, component stock and retail SKUs. Judged by `growth.allocate_box_bom_stock`.
- `cycle`: Each subscriber's state, payment and fulfilment readbacks for the cycle. Judged by `growth.reconcile_box_cycle`.

At least one part is needed. Hard-constraint facts: `inventory_updates`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses the archetype defaults. A case that carries its own guardrails is refused.

## Planned provider operations

- Release the cycle's fulfilment batch (shippo). Not a registered action yet; recorded as `not_executed`.
- Issue credits for charged skips (recharge). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
