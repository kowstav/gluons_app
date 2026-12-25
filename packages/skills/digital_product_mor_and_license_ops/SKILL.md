# Digital Product Merchant-of-Record and Licence Operations

Reconcile each paid order with its provider-issued licence, revoke licences on refunded orders and confirm by readback, check webhook drift, and for Indian sellers choose the payment rail and its export paperwork.

For `digital_products_templates`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `licence`: The order readback and the provider's licence readback. Judged by `creator.mint_and_verify_license_key`.
- `webhooks`: Expected and observed webhook subscriptions. Judged by `creator.check_zap_or_webhook_drift`.
- `payment_rail`: For an Indian seller: business model, market, GSTIN and goods. Judged by `compliance.select_india_payment_rail`.

At least one part is needed. Hard-constraint facts: `access_revocation`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses the archetype defaults. A case that carries its own guardrails is refused.

## Planned provider operations

- Issue, verify or revoke the licence key (owner_licence_system). Not a registered action yet; recorded as `not_executed`. Lemon Squeezy, which issued licence keys, stops taking payments on March 31, 2027, and Gluons has no other licence-key connector, so the licence comes from the seller's own licensing service.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
