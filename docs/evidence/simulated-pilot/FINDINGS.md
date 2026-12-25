# Simulated pilot week: what it showed

A [fresh week](week-2/FINDINGS.md) with new emails was played after the faults below were fixed. It got 50 of 98 right, which shows that this week's score flattered the product.

> **SIMULATED.** An invented business, invented mail and a simulated clock, mailbox, owner and ERP. Nothing here describes a real customer or closes a live gate.

This page is written by hand after the run. The numbers come from [RESULTS.md](RESULTS.md) and `results.json`, which the script wrote. The rules are in [EXPECTED.md](EXPECTED.md) and did not change.

## The runs

| Run | Product code | Correct in time | Correct at all | Without approval | Duplicates |
|---|---|---|---|---|---|
| Practice week, before the order fixes | `cfe323f` | 36 of 89 (40%) | 36 of 89 | 0 | 0 |
| **The week, with R-1 to R-5** | `4dfa007`, harness `ea6c804` | **67 of 89 (75%)** | 81 of 89 (91%) | 0 | 0 |

The gate asks for 95% in time, so **the week missed it**. The published run is the first complete one on the fixed code. A repeat on the next harness commit gave every email the same result.

The later branch `claude/recovery-page` adds pages, tool labels and erasure. Its differences do not touch how orders are read, approved or written, so the week was not played again for it.

## The 22 that missed

**14 were right but late.** Four waited out the ERP outage, five the replaced key, two the mail outage and three the owner's pause. The rules give outages no allowance. At least 13 of the 14 could not have been on time whatever Gluons did, so the best possible score for this week was about 85%. That is a flaw in how the week was planned. It was seen only afterwards, and the rule stands. Without the late ones the share would be 67 of 75 (89%), which also misses.

**7 were questions nobody needed.** Safe, but each costs the owner time.

**1 was a wrong draft.** The simulated owner refused it.

## What still needs work in the product

1. **A weekly repeat without a day looks like a duplicate for ever** (`sun-05`). The key that spots duplicates holds the customer, goods and day. With no day given, the same goods a week later match the old order.
2. **An ERP that is down needs a person afterwards** (`wed-06`, `wed-07`, `wed-08`, `wed-10`). A refused connection is treated like a lost reply. The ERP came back at 14:10 and the orders waited until the owner looked at 15:30.
3. **One mail outage raised 18 stopped-job alerts**, one for each check in 90 minutes. The next check read the mail anyway.
4. **Orders that arrive while the ERP key is broken are not shown to the owner** until the key is replaced, so nobody can look at them meanwhile (`thu-05`, `thu-06`, `thu-08`).
5. **"Tomorrow" counts from when the mail provider received the email** (`wed-16`). A delayed email then gets the wrong day. Where the sender's date and the receipt date differ, asking would be safer.
6. **Plain wording that still raises a question:** "Our order is attached" (`tue-10`, `wed-14`), a small table with headings (`thu-13`), "1 tub garlic" (`mon-09`), a remark that names a weekday (`mon-11`).

## Expected results that can be argued with

None was changed.

- `fri-11`, "Deliver 2/8": the sheet says a US business reads this as February 8. Asking is a fair choice too.
- `wed-16`: the sheet counts "tomorrow" from when the customer wrote. Gluons distrusts that time on purpose, because the sender sets it.

If both went the other way, 69 of 89 would be correct in time. The gate would still be missed.
