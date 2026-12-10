# India Cross-Border Export Compliance

Prepare the payment-rail decision, export paperwork list, Stripe descriptor and 3DS check and EU/UK returns wording for an Indian seller, flag restricted goods and destinations, and hold everything for owner and qualified review before any filing or submission.

For any archetype with an Indian seller. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

A chartered accountant or other qualified person must confirm this before anything is filed or submitted. Every case ends in review.

## Case parts in `facts`

- `rail`: Business model, target market, GSTIN and whether goods ship. Judged by `compliance.select_india_payment_rail`.
- `descriptor`: The statement descriptor, customer regions and the integration in use. Judged by `compliance.validate_stripe_descriptor_and_3ds`.
- `return_policy`: Markets, goods types and the store's return window. Judged by `compliance.generate_custom_goods_return_policy`.

At least one part is needed. Hard-constraint facts: `destination_country`, `restricted_destinations`, `sanctions_screening`, `line_items`, `consignee`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses the archetype defaults. A case that carries its own guardrails is refused.

## Planned provider operations

- Configure the selected payment rail and descriptor after qualified review (razorpay). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
