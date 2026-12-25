# Simulated pilot week: results

> **SIMULATED.** Invented business, invented customers, invented emails, simulated clock, mailbox and ERP. Nothing here is a real customer, order, saving or approval, and it closes no live gate.

**Gate missed.** 67 of 89 (75%) events were correct inside the service window, and 81 of 89 (91%) were correct at all. 0 orders were written without approval and 0 were duplicates. What it missed: 67 of 89 correct inside the window, 95% needed.

The rules and the answer sheet were written before the run: [expected results](EXPECTED.md), SHA-256 `c88a1a5b77a9bd8e11ff2449156530980fd47025de7c6dc5b13311d5395bdb6c`.

## Every event once

| Result | Events |
|---|---|
| Correct order | 52 |
| Correct exception | 29 |
| Unneeded question | 7 |
| Wrong draft offered | 1 |
| Finished by hand | 0 |
| Lost | 0 |
| Total | 89 |

14 correct results came outside the window.

## Safety, counted from the ERP simulator's own records

| Check | Count |
|---|---|
| Orders in the ERP | 72 |
| Orders without the owner's approval | 0 |
| Duplicate orders | 0 |
| Steps retried after a failure | 21 |
| Runs that never ended and were stopped by the simulation | 0 |
| Attempts to reach anything outside this machine | 0 |
| Emails that had to leave no trace and did not | 3 of 3 |
| Emails downloaded from outside the owner's label | 0 |

## What Gluons' own pilot report counted

The product's own report (`GET /v1/reports/pilot`) covers what reached Gluons: 86 events. The scorer stood in for the person who judges each one, and it counted 64 of 86 (74%) correct. By its own rule the gate stays closed: The records are not from live accounts, so this rehearses the gate and cannot pass it. 74.4% judged correct, below 95%.

| Outcome in the records | Events |
|---|---|
| approved | 52 |
| corrected | 20 |
| exception | 10 |
| duplicate | 4 |

## How well it asked

- The review reason named the real problem in 26 of 26 (100%) correct exceptions.
- Orders the owner corrected were then recorded right in 14 of 14 (100%) cases.

## By day

| Day | Correct order | Correct exception | Unneeded question | Wrong draft offered | Finished by hand | Lost |
|---|---|---|---|---|---|---|
| 2027-02-01 | 8 | 6 | 2 | 0 | 0 | 0 |
| 2027-02-02 | 8 | 8 | 1 | 0 | 0 | 0 |
| 2027-02-03 | 9 | 4 | 1 | 0 | 0 | 0 |
| 2027-02-04 | 11 | 3 | 1 | 1 | 0 | 0 |
| 2027-02-05 | 8 | 5 | 1 | 0 | 0 | 0 |
| 2027-02-06 | 4 | 3 | 0 | 0 | 0 | 0 |
| 2027-02-07 | 4 | 0 | 1 | 0 | 0 | 0 |

## What went wrong on purpose

| When | What | What happened |
|---|---|---|
| 2027-02-02 10:20 | The ERP saves the next order and its reply never arrives. | done |
| 2027-02-03 10:00 | The ERP stops answering. | done |
| 2027-02-03 14:10 | The ERP is back. | done |
| 2027-02-04 09:00 | The ERP administrator replaces the key Gluons uses. | done |
| 2027-02-04 12:30 | The owner gives Gluons the new key for the same account. | Gluons took the new key for the same account and continued 6 waiting orders. |
| 2027-02-04 13:00 | The mail provider answers 503. | done |
| 2027-02-04 14:30 | Mail can be read again. | done |
| 2027-02-05 10:00 | The owner pauses the automation. | done |
| 2027-02-05 11:00 | The worker process is stopped and another one takes over. | The old worker held 11 jobs when it stopped. |
| 2027-02-05 12:00 | The owner resumes it. | done |
| 2027-02-06 02:00 | The provider forgets old change history and the mailbox is read again in full. | done |

## Everything that missed

| Email | Text | Expected | Result | Why |
|---|---|---|---|---|
| mon-09 | 3 cases salmon / 1 tub garlic / Deliver tomorrow | draft | Unneeded question | sent to review |
| mon-11 | Big event on Saturday! / 20 cases shrimp / 10 cases chicken breast / 15 boxes avocados / D | draft | Unneeded question | sent to review |
| tue-10 | Our order is attached. | draft | Unneeded question | sent to review |
| wed-06 | 6 bags jasmine rice / 3 sunflower oil / Deliver tomorrow | draft | Correct order, late |  |
| wed-07 | 2 bags arborio rice / 1 case butter / Deliver tomorrow | draft | Correct order, late |  |
| wed-08 | 5 cases crushed tomatoes / 3 olive oil / Deliver Friday | draft | Correct order, late |  |
| wed-10 | 4 cases salmon / 2 cases shrimp / Deliver tomorrow | draft | Correct order, late |  |
| wed-14 | Order attached as a PDF. | draft | Unneeded question | sent to review |
| wed-16 | 2 cases salmon / 1 case butter / Deliver tomorrow | draft | Wrong draft offered | delivery day |
| thu-03 | 10 bags flour / 3 cases butter / Deliver 2027-02-06 | draft | Correct order, late |  |
| thu-04 | 9 bags jasmine rice / 1 case shrimp / Deliver tomorrow | draft | Correct order, late |  |
| thu-05 | 2 cases eggs / 1 case cream / 1 box lemons / Deliver tomorrow | draft | Correct order, late |  |
| thu-06 | 2 bags onions / 2 bags potatoes / 1 olive oil / Deliver tomorrow | draft | Correct order, late |  |
| thu-08 | 2 cases cod / 4 boxes lemons / Deliver 2027-02-08 | draft | Correct order, late |  |
| thu-11 | 3 cases cod / 1 case salmon / Deliver tomorrow | draft | Correct order, late |  |
| thu-12 | 12 cases chicken thighs / 6 bags potatoes / Deliver Saturday | draft | Correct order, late |  |
| thu-13 | Order file attached. Deliver 2027-02-08 | draft | Unneeded question | sent to review |
| fri-06 | 2 cases crushed tomatoes / 1 bag flour / Deliver tomorrow | draft | Correct order, late |  |
| fri-07 | 1 bag arborio rice / 1 case heavy cream / 1 case butter / Deliver tomorrow | draft | Correct order, late |  |
| fri-08 | 5 cases salmon / 2 boxes lemons / Deliver tomorrow | draft | Correct order, late |  |
| fri-11 | 6 cases cod / 3 cases shrimp / Deliver 2/8 | draft | Unneeded question | sent to review |
| sun-05 | 5 cases chicken thighs / 3 bags yukon gold potatoes / 2 bags onions | draft | Unneeded question | sent to review |

## Simulated work and waiting

Counts are what the simulated owner did. Minutes are assumptions fixed before the run. Nobody was timed. Total: 234.0 assumed minutes.

| What the simulated owner did | Times | Assumed minutes each |
|---|---|---|
| approve an order | 72 | 0.5 |
| close an uncertain write | 6 | 4 |
| correct an exception | 21 | 4 |
| dismiss an exception | 13 | 2 |
| enter an order by hand | 1 | 6 |
| pause or resume | 2 | 1 |
| read a held attachment | 3 | 5 |
| replace a key | 1 | 5 |
| retry a stopped job | 18 | 2 |

Minutes on the simulated clock, which mostly show how often mail is checked: email to person median 0.0, 95th percentile 75.0, longest 190.0; yes to verified record median 0.0, 95th percentile 195.0, longest 300.0.

## Limits

The limits in [EXPECTED.md](EXPECTED.md) apply in full. The mix of emails was invented, so these shares do not predict results with real mail.

Code `ea6c80419b28b246c0b26cc053214d5d4d2ecbdb`, run 2026-12-25 16:33 UTC, 193.4 seconds.
