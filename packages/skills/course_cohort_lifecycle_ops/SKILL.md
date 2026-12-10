# Course Cohort Lifecycle Operations

Link each payment to its course access, grant access only on a paid readback, revoke it after a refund and confirm the revocation, and catch webhook drift so delayed events cannot strand a case.

For `online_courses_community`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `enrolment`: The order, the payment readback, the enrolment readback and the cohort. Judged by `creator.verify_course_access_grant`.
- `refund`: A refund readback and the access readback after it. Judged by `creator.verify_course_refund_revocation`.
- `webhooks`: Expected and observed webhook or Zapier subscriptions. Judged by `creator.check_zap_or_webhook_drift`.

At least one part is needed. Hard-constraint facts: `access_revocation`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses the archetype defaults. A case that carries its own guardrails is refused.

## Planned provider operations

- Grant or revoke course access, then read it back (teachable). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
