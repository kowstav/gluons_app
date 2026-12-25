# Dropship Margin and Fraud Guard

Stop publishing or ordering below the landed-margin floor, refuse stale supplier stock, hold risky payments before the supplier order and review stalled tracking.

For `dropshipping_branded`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `margin`: Price, supplier cost (baseline and current), shipping, duties, fees and ad cost per order. Judged by `marketplaces.detect_supplier_margin_drift`.
- `inventory`: Supplier stock counts and storefront listings with their quantities. Judged by `marketplaces.compute_channel_safe_quantities`.
- `order_risk`: An order with the processor's risk readback, card checks and tracking. Judged by `marketplaces.review_order_fraud_and_tracking`.

At least one part is needed. Hard-constraint facts: `action`, `margin_floor_pct`, `net_margin_pct`, `inventory_updates`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `min_net_margin_pct`, `max_supplier_cost_drift_pct`, `inventory_safety_buffer`, `max_inventory_sync_lag_minutes`. A case that carries its own guardrails is refused.

## Planned provider operations

- Place the supplier order (cjdropshipping). Not a registered action yet; recorded as `not_executed`.
- Publish the product or update listing quantities (shopify). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
