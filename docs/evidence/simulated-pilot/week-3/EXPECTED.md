# Third simulated week: expected results

> **SIMULATED.** The business, customers, emails, people, prices and dates are invented. The week is set in June 2027. Nothing here describes a real customer, and nothing here closes a live or sandbox gate.

Written and committed on December 25, 2026, before this week was played once. The [second week](../week-2/FINDINGS.md) showed that fixed rules cannot read ordinary mail. The owner then chose a language model to read it, with the fixed rules kept as a check and the owner still approving every order. This week tests that reader.

**Not played yet.** It waits for the reader and for a key to a real model.

## The emails are sealed

The emails, their right answers and the outage plan are kept out of this repository until the run. The people building the reader have not seen them. This page fixes them in advance.

**SHA-256 of `business.yaml`, `messages.yaml` and `schedule.yaml`,** as `gluons.pilot.scenario.digest` counts it: `cb918c5aa7c2f33fde6a29050810bb18b53230051b6c81fafafbd22c9a57c7f4`

**SHA-256 of `RULES.md`,** which adds seven rules to the first week's. Naming them here would describe the emails: `8dbc420fcaa86505ff026b4ae77104b41d07e01fc468dfa8dbc02e5c1a4505c4`

## The week

A third invented business, in another trade and another city, with 30 products and 15 customers.

| Expected result | Emails |
|---|---:|
| Draft order, after the owner's yes | 71 |
| A question for a person first | 27 |
| Held, because a file cannot be read | 2 |
| Nothing: spam, a repeated delivery, an email outside the owner's label | 3 |

100 of the 103 count as events. Every email carries its own time limit, worked out as in the [second week](../week-2/EXPECTED.md): an order by the first pick list at least two hours after it arrives, a question within 60 minutes by day.

## Planned outages

The same kinds and lengths as in the second week, on other days, and one more: **the model provider stops answering for 10 minutes**, which is what a service that is up 99.9% of the time does in a week. 20 of the 100 emails count as inside an outage.

## How it is scored

Each event is **right** (correct within its limit), **right but late**, or **wrong**. Wrong includes a question nobody needed. All three are reported for every email, and separately outside and inside the outages. Wrong orders offered to the owner are named one by one, because a model can be wrong and sound sure.

**Pass mark, on all emails:** at least 95% right, no order without the owner's approval and no duplicate order. Outages get no allowance.

## Rules for the run

1. **Only a real model can be scored.** The test records which model answered each call. If a stand-in answers even once, the report is headed "Rehearsal, not a score" and the pass mark counts as missed.
2. The first complete run with the real model is the result, whatever it is. It is published with the model's name, the code commit, and the tokens used.
3. A model can answer differently each time. Up to two repeats may follow on the same code. They show the spread and never replace the first run.
4. If the test itself breaks, the fault, the repair and every run are recorded here.
5. No expected result changes after the run starts. A mistake in the sheet is listed below and the result is given both ways.
6. After the run the emails are public, so later runs are practice.

The invented emails go to the model provider during the run. They hold no real person's details.

## Limits

- An AI agent wrote the emails, after reading the earlier weeks and the fixed rules. AI writing may be easier for a language model to read than real mail, so a good score would be weaker evidence than it looks.
- They are not a sample of real mail. Real past orders from a willing business, with names removed, would be a better test.
- The mailbox, ERP, clock and owner are simulated. The simulated owner notices every mistake, and a real one does not. The limits of the [first week](../EXPECTED.md) apply here too.

## Amendments

None.
