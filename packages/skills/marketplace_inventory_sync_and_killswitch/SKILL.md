# Marketplace Inventory Sync and Kill Switch

Sync channel quantities from a fresh count with a buffer and quantity-only changes, pause every channel at a stock-out, and resume paused listings only on stock above the buffer, with the owner releasing any kill switch.

For `multichannel_marketplace`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `sync`: Fresh stock counts, channel listings and any requested changes. Judged by `marketplaces.compute_channel_safe_quantities`.
- `stockout`: Stock counts and listings to check for a stock-out. Judged by `marketplaces.trigger_cross_channel_stockout_pause`.
- `release`: Paused listings, why they were paused and the listings to resume. Judged by `marketplaces.check_listing_release`.

At least one part is needed. Hard-constraint facts: `inventory_updates`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `inventory_safety_buffer`, `max_inventory_sync_lag_minutes`. A case that carries its own guardrails is refused.

## Planned provider operations

- Update, pause or resume listing quantities, then read them back (etsy). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
