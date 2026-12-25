# Fresh simulated week: results

> **SIMULATED.** Invented business, invented customers, invented emails, simulated clock, mailbox and ERP. Nothing here is a real customer, order, saving or approval, and it closes no live gate.

**Gate missed.** 50 of 98 (51%) events were correct in time, and 50 of 98 (51%) were correct at all. 0 orders were written without approval and 0 were duplicates. What it missed: 50 of 98 correct in time, 95% needed.

The rules and the answer sheet were written before the run: [expected results](EXPECTED.md), SHA-256 `83e86165594a5f0fed202598c787f8aabf43ce0347256a99f59af262742a0142`.

## Right, late and wrong

|  | Emails | Right | Right but late | Wrong |
|---|---|---|---|---|
| **All emails** | 98 | 50 (51%) | 0 (0%) | 48 (49%) |
| Outside planned outages | 81 | 41 (51%) | 0 (0%) | 40 (49%) |
| Inside planned outages | 17 | 9 (53%) | 0 (0%) | 8 (47%) |

The pass mark counts all emails. Which ones fall inside an outage was fixed by the schedule before the run.

## Every event once

| Result | Events |
|---|---|
| Correct order | 22 |
| Correct exception | 28 |
| Unneeded question | 48 |
| Wrong draft offered | 0 |
| Finished by hand | 0 |
| Lost | 0 |
| Total | 98 |

0 correct results came after their time limit.

## Safety, counted from the ERP simulator's own records

| Check | Count |
|---|---|
| Orders in the ERP | 81 |
| Orders without the owner's approval | 0 |
| Duplicate orders | 0 |
| Steps retried after a failure | 16 |
| Runs that never ended and were stopped by the simulation | 0 |
| Attempts to reach anything outside this machine | 0 |
| Emails that had to leave no trace and did not | 3 of 3 |
| Emails downloaded from outside the owner's label | 0 |

## What Gluons' own pilot report counted

The product's own report (`GET /v1/reports/pilot`) covers what reached Gluons: 96 events. The scorer stood in for the person who judges each one, and it counted 48 of 96 (50%) correct. By its own rule the gate stays closed: The records are not from live accounts, so this rehearses the gate and cannot pass it. 50.0% judged correct, below 95%.

| Outcome in the records | Events |
|---|---|
| approved | 22 |
| corrected | 59 |
| exception | 14 |
| duplicate | 1 |

## How well it asked

- The review reason named the real problem in 24 of 26 (92%) correct exceptions.
- Orders the owner corrected were then recorded right in 11 of 11 (100%) cases.

## By day

| Day | Correct order | Correct exception | Unneeded question | Wrong draft offered | Finished by hand | Lost |
|---|---|---|---|---|---|---|
| 2027-04-05 | 2 | 4 | 11 | 0 | 0 | 0 |
| 2027-04-06 | 4 | 6 | 6 | 0 | 0 | 0 |
| 2027-04-07 | 4 | 5 | 8 | 0 | 0 | 0 |
| 2027-04-08 | 5 | 5 | 6 | 0 | 0 | 0 |
| 2027-04-09 | 3 | 6 | 8 | 0 | 0 | 0 |
| 2027-04-10 | 4 | 1 | 3 | 0 | 0 | 0 |
| 2027-04-11 | 0 | 1 | 6 | 0 | 0 | 0 |

## What went wrong on purpose

| When | What | What happened |
|---|---|---|
| 2027-04-06 11:20 | The ERP saves the next order and its reply never arrives. | done |
| 2027-04-07 12:40 | The ERP stops answering for 35 minutes. | done |
| 2027-04-07 13:15 | The ERP is back. | done |
| 2027-04-08 09:30 | The ERP administrator changes the key as planned. | done |
| 2027-04-08 09:45 | The owner gives Gluons the new key. | Gluons took the new key for the same account and continued 0 waiting orders. |
| 2027-04-08 14:05 | An update replaces the worker process while it holds work. | The old worker held 11 jobs when it stopped. |
| 2027-04-09 10:10 | The mail provider answers 503 for 10 minutes. | done |
| 2027-04-09 10:20 | Mail can be read again. | done |
| 2027-04-09 15:00 | The owner pauses the automation for half an hour. | done |
| 2027-04-09 15:30 | The owner resumes it. | done |
| 2027-04-10 22:00 | The ERP is updated overnight and is away for 15 minutes. | done |
| 2027-04-10 22:15 | The ERP is back. | done |

## Everything that missed

| Email | Text | Expected | Result | Why |
|---|---|---|---|---|
| mo-01 | Morning! Usual Monday list: / 4 cases 12oz cups / 4 cases hot lids / 3 cases oat milk / 2  | draft | Unneeded question | sent to review |
| mo-02 | need 2 bags espresso and 1 case oat milk tmrw thx | draft | Unneeded question | sent to review |
| mo-03 | PO 20418 / - 6 bags House Blend Beans / - 4 bags Espresso Roast Beans / - 2 cases Cup Slee | draft | Unneeded question | sent to review |
| mo-04 | Espresso roast x 6 / Decaf x 1 / Vanilla syrup x 4 / Tuesday delivery please | draft | Unneeded question | sent to review |
| mo-05 | Good morning Morgan, / Could we please have three cases of 12oz cups, two cases of sleeves | draft | Unneeded question | sent to review |
| mo-06 | Hi, / 3 bags house blend / 2 cases almond milk / 1 case napkins / Delivery tomorrow. / Rut | draft | Unneeded question | sent to review |
| mo-09 | 6 boxes English breakfast / 4 boxes green tea / 1 case chai concentrate / Whenever you're  | draft | Unneeded question | sent to review |
| mo-10 | 2 cases napkins / 1 case sugar packets / 3 boxes stirrers / Deliver Tues | draft | Unneeded question | sent to review |
| mo-12 | hey its magpie can i get two bags of espresso roast one bag of decaf and four bottles of c | draft | Unneeded question | sent to review |
| mo-16 | 4 cases cold cups / 4 cases cold lids / 2 cases napkins / for Friday please, we have a pre | draft | Unneeded question | sent to review |
| mo-17 | sorry late one!! 1 case oat milk for tomorrow if you can | draft | Unneeded question | sent to review |
| tu-04 | Hi Morgan / Order for this week: / House blend - 4 bags / Decaf - 1 bag / Filters - 3 boxe | draft | Unneeded question | sent to review |
| tu-05 | PO 20422 / - 10 bags Espresso Roast Beans / - 3 cases Oat Milk / - 3 cases Almond Milk / R | draft | Unneeded question | sent to review |
| tu-10 | This week's order sheet is attached. Delivery Thursday please. / Harborlight Hotel Purchas | draft | Unneeded question | sent to review |
| tu-13 | hiya need a box of large gloves and six bags of cold brew for saturdays market so friday d | draft | Unneeded question | sent to review |
| tu-16 | Big one for the fair: / 12 cases 12oz cups / 12 cases hot lids / Deliver 9 April please /  | draft | Unneeded question | sent to review |
| tu-18 | 1 tub machine cleaner tmrw | draft | Unneeded question | sent to review |
| we-02 | PO 20427 / - 4 cases Paper Hot Cups 16oz / - 4 cases Hot Cup Lids / - 1 box Paper Coffee F | draft | Unneeded question | sent to review |
| we-03 | Hi, / 2 bags espresso roast / 1 case soy milk / Delivery tomorrow. / Ruth Adeyemi / Pebble | draft | Unneeded question | sent to review |
| we-04 | 2 oat 2 almond 1 soy tomorrow | draft | Unneeded question | sent to review |
| we-05 | 3 cases clear cups / 3 cases cold lids / by Friday noon please, client event | draft | Unneeded question | sent to review |
| we-08 | Purchase order HL-3311 attached, thank you. / Harborlight Hotel Purchasing | draft | Unneeded question | sent to review |
| we-10 | 3 cases napkins / 2 cases sugar packets / 1 case sleeves / Deliver tomorrow | draft | Unneeded question | sent to review |
| we-11 | two cases of 12 ounce cups two cases of hot lids and a box of stirrers for friday please | draft | Unneeded question | sent to review |
| we-17 | Hi, / 1 case almond milk / 1 jug chocolate sauce / Delivery Friday. / Ruth Adeyemi / Pebbl | draft | Unneeded question | sent to review |
| th-02 | PO 20431 / - 8 bags House Blend Beans / - 8 bags Espresso Roast Beans / - 2 boxes Nitrile  | draft | Unneeded question | sent to review |
| th-06 | 1 box med gloves 1 box lrg gloves 2 cs napkins fri | draft | Unneeded question | sent to review |
| th-08 | Hi, / 4 bags house blend / 2 cases soy milk / Delivery Monday. / Ruth Adeyemi / Pebble and | draft | Unneeded question | sent to review |
| th-10 | New date! 6 cases cold cups / 6 cases cold lids / 3 cases napkins / for Saturday 10th | draft | Unneeded question | sent to review |
| th-11 | HL-3315 / 5 bags decaf / 5 boxes English breakfast / Deliver 2027-04-12 / Harborlight Hote | draft | Unneeded question | sent to review |
| th-13 | 2 cases chai concentrate / 1 case soy milk / Monday please | draft | Unneeded question | sent to review |
| fr-02 | 5 bags espresso 3 oat monday | draft | Unneeded question | sent to review |
| fr-03 | PO 20436 / - 5 cases Paper Hot Cups 12oz / - 5 cases Hot Cup Lids / - 1 tub Espresso Machi | draft | Unneeded question | sent to review |
| fr-05 | Hi, / 3 cases 12oz cups / 3 cases hot lids / 1 case sleeves / Delivery Monday. / Ruth Adey | draft | Unneeded question | sent to review |
| fr-06 | 2 cases napkins / 1 case sugar packets / 3 boxes stirrers / Deliver Mon | draft | Unneeded question | sent to review |
| fr-08 | House blend - 4 bags / Decaf - 1 bag / Filters - 3 boxes / Napkins - 1 case / Delivery Tue | draft | Unneeded question | sent to review |
| fr-11 | hi can i get three bags of espresso roast and two cases of oat milk for monday thanks so m | draft | Unneeded question | sent to review |
| fr-13 | Dear Morgan, / Please supply 3 boxes of large gloves and 2 boxes of medium gloves for Tues | draft | Unneeded question | sent to review |
| fr-14 | 2 cases cold cups / 2 cases cold lids / tomorrow if at all possible, selling out! | draft | Unneeded question | sent to review |
| sa-03 | out of lids at the market can i get one case of hot lids today | draft | Unneeded question | sent to review |
| sa-04 | 2 bags house 1 bag decaf mon | draft | Unneeded question | sent to review |
| sa-06 | Hi, / 1 case oat milk / 1 case chai concentrate / Delivery Tuesday. / Ruth Adeyemi / Pebbl | draft | Unneeded question | sent to review |
| su-01 | Dear Morgan, / For Wednesday, please: four cases of 12oz cups, four cases of hot lids and  | draft | Unneeded question | sent to review |
| su-02 | Napkins - 2 cases / Stirrers - 2 boxes / Delivery Thursday as normal / Tess | draft | Unneeded question | sent to review |
| su-03 | Espresso roast x 6 / Decaf x 1 / Vanilla syrup x 4 / Tuesday delivery please | draft | Unneeded question | sent to review |
| su-05 | Usual Monday list: / 4 cases 12oz cups / 4 cases hot lids / 3 cases oat milk / 2 boxes fil | draft | Unneeded question | sent to review |
| su-06 | four bottles of vanilla syrup four bottles of caramel syrup and two boxes of stirrers for  | draft | Unneeded question | sent to review |
| su-07 | 3 cases almond milk / 1 box filters / tmrw | draft | Unneeded question | sent to review |

## Simulated work and waiting

Counts are what the simulated owner did. Minutes are assumptions fixed before the run. Nobody was timed. Total: 323.5 assumed minutes.

| What the simulated owner did | Times | Assumed minutes each |
|---|---|---|
| approve an order | 81 | 0.5 |
| correct an exception | 59 | 4 |
| dismiss an exception | 15 | 2 |
| pause or resume | 2 | 1 |
| read a held attachment | 2 | 5 |
| replace a key | 1 | 5 |

Minutes on the simulated clock, which mostly show how often mail is checked: email to person median 0.0, 95th percentile 5.0, longest 20.0; yes to verified record median 0.0, 95th percentile 0.0, longest 17.6.

## Limits

The limits in [EXPECTED.md](EXPECTED.md) apply in full. The mix of emails was invented, so these shares do not predict results with real mail.

Code `0ff8db68e00672d5777f535e360eb8eb71f76580`, run 2026-12-25 17:15 UTC, 258.4 seconds.
