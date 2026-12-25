# Print-on-Demand Seasonal Cutoff and Compliance

Check the design sample, the delivery cutoff on the slowest route and the owner's policy sign-off before a print-on-demand order or campaign, keep landed margin above the floor and draft returns wording for personalised goods.

For `print_on_demand_merch`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `cutoff`: Order date, deliver-by date, production days, slowest transit and sign-offs. Judged by `marketplaces.check_seasonal_pod_cutoff`.
- `margin`: Price and every per-order cost from the print provider. Judged by `marketplaces.detect_supplier_margin_drift`.
- `return_policy`: Markets, goods types and the store's return window. Judged by `compliance.generate_custom_goods_return_policy`.

At least one part is needed. Hard-constraint facts: `action`, `margin_floor_pct`, `net_margin_pct`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `min_net_margin_pct`. A case that carries its own guardrails is refused.

## Planned provider operations

- Submit the print order or publish the seasonal listing (printful). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
