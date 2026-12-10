# Newsletter Flywheel and Sponsorship Operations

Plan growth with labelled sponsor estimates, and release an issue only with approved content, an opted-in list, labelled sponsorships, approved sponsor copy and a paid sponsor invoice.

For `paid_newsletter_media`. Runs in historical replay and shadow only.

## Graph

`screen` runs the input schema, source-evidence, untrusted-text and hard-constraint checks. One rule node
per case part follows, each skipped when its part is absent. `decide` merges every finding: any block
ends at `stop_blocked`, any review at `review` (a person), otherwise at `finish_ready` for the owner's
approval.

## Case parts in `facts`

- `plan`: Subscribers, consent basis, engagement and sponsor rates. Judged by `creator.build_newsletter_flywheel_plan`.
- `issue`: The issue, its content approval, audience readback and sponsorship. Judged by `creator.check_sponsored_issue_release`.

At least one part is needed. Hard-constraint facts: `contacts`, `suppression_list`, `opt_in_status`, `reviews`, `refund_minor`, `refund_threshold_minor`, `live_campaign_send`, `price_edit_count`, `live_order_total_minor`, `budget_cap_minor`.

## Guardrails

Read from the automation's server-side `config.guardrails`, set by the business blueprint. This skill
uses the archetype defaults. A case that carries its own guardrails is refused.

## Planned provider operations

- Schedule the issue send (beehiiv). Not a registered action yet; recorded as `not_executed`.

Each needs a signed owner policy, a connected provider and an independent readback before it can run.

## Evaluation

`evals.json` runs through `gluons.skills.evaluations.rule_suite`, following this graph without a
database or provider. Fixture times are relative (`@now-5m`) so freshness rules stay testable.
