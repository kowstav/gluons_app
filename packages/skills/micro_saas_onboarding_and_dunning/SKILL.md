# Micro-SaaS Onboarding and Dunning

Measure activation against the time-to-value target, keep access matched to billing after the grace period, confirm restrictions by readback and catch billing webhook drift.

For `micro_saas_subscription`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `account`: Signup, first value, subscription and access readbacks for one account. Judged by `growth.check_saas_ttv_and_dunning_state`.
- `webhooks`: Expected and observed billing webhook subscriptions. Judged by `creator.check_zap_or_webhook_drift`.

At least one part is needed. Hard-constraint facts: `access_revocation`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses `ttv_target_minutes`, `dunning_grace_days`. A case that carries its own guardrails is refused.

## Planned provider operations

- Send the dunning reminder or restrict access, then read it back (stripe). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
