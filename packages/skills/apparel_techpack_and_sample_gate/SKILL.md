# Apparel Tech Pack and Sample Gate

Check a tech pack and fit chart, refuse bulk production without an approved sample, keep pre-order cash in reserve and decide exchange-first returns without removing statutory refunds.

For `clothing_streetwear_brand`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `tech_pack`: Style, sizes, composition, measurements and care label. Feeds validation and the size chart. Judged by `apparel.validate_tech_pack`, `apparel.generate_laid_flat_size_chart`.
- `bulk_order`: A bulk purchase order with its sample approval record. Judged by `apparel.check_sample_approval_gate`.
- `preorder`: Pre-orders taken, cash collected and reserved, and the production timeline. Judged by `apparel.evaluate_preorder_reserve_risk`.
- `return_request`: A customer return with region, reason, dates and stock for an exchange. Judged by `apparel.evaluate_exchange_first_return`.

At least one part is needed. Hard-constraint facts: `action`, `archetype`, `moq_sample_required`, `sample_approved`, `margin_floor_pct`, `net_margin_pct`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `moq_sample_required`, `reserve_buffer_pct`, `refund_approval_threshold_usd`. A case that carries its own guardrails is refused.

## Planned provider operations

- Submit the bulk purchase order to the manufacturer (email_or_supplier_portal). Not a registered action yet; recorded as `not_executed`.
- Create the exchange or refund in the returns platform (loop_returns). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
