# Fresh simulated week: what it showed

> **SIMULATED.** An invented business, invented mail and a simulated clock, mailbox, owner and ERP. Nothing here describes a real customer or closes a live gate.

Written by hand after the run. The numbers come from [RESULTS.md](RESULTS.md) and `results.json`, which the script wrote. The rules are in [EXPECTED.md](EXPECTED.md). The emails and right answers are now in [data](data) and match the fingerprint published before the run.

**The week missed its pass mark by a wide margin: 50 of 98 right (51%), against 95%.** It was played once, on harness commit `0ff8db6`, which holds the product at `b17984c` (#107).

| | Emails | Right | Right but late | Wrong |
|---|---|---|---|---|
| **All** | 98 | 50 (51%) | 0 | 48 (49%) |
| Outside planned outages | 81 | 41 (51%) | 0 | 40 (49%) |
| Inside planned outages | 17 | 9 (53%) | 0 | 8 (47%) |
| Without the ten named beforehand as close to published examples | 88 | 47 (53%) | 0 | 41 (47%) |

## What it means

**All 48 misses are the same kind: Gluons asked a person about an email that was clear.** Of the 70 plain orders it read 22 without help. For the others the owner had to correct or confirm what it read.

**It failed safely.** It offered no wrong order, wrote nothing without a yes, wrote nothing twice and lost nothing. After the simulated owner answered, all 81 orders the week called for were in the ERP.

**The outages were handled.** Nothing was late, inside or outside an outage. No uncertain write or stopped job needed a person. That part of the earlier fixes held up on new mail.

**The first week's score was flattering.** Its emails used a narrow style that the reader had come to fit. This week used another trade and fourteen people's habits, and the share fell from 75% to 51%. Reading ordinary mail, and not recovering from outages, is now what stands between Gluons and a pilot.

## Why a person was asked

Each miss is counted once, under its main cause.

| Cause | Emails | Examples |
|---|---|---|
| Phone and dictated writing: several items on one line, "tmrw", no punctuation | 14 | "2 oat 2 almond 1 soy tomorrow" |
| Signatures, names, addresses and order numbers read as part of the order | 13 | "Anders Holm", "312 555 0148", "HL-3315" |
| Ordinary ways to name a day | 8 | "Tuesday delivery please", "Thursday as normal" |
| Polite sentences and small remarks | 8 | "we have a premiere on", "Please supply 3 boxes of large gloves" |
| A product whose name is also listed as its own alias can never be matched | 5 | "sugar packets", "chai concentrate" |

The last one is a plain fault in `orders.resolve_lines`: the name and the alias count as two products. It also added a needless question to five of the emails above, and it is the only reason `su-04` was counted as a right question. `th-15` was also asked about for the wrong reason.

## What could change

1. Fix the name and alias fault. It is small and would have saved 5 emails here.
2. Recognise signatures. The same sender signs the same way every time, so Gluons could learn a signature after the first email a person confirms.
3. Decide how to read free writing. Fixed rules cover one style at a time, and each new customer brings another. A language model could propose the lines, with the same checks and the same yes after it. That is a product and privacy decision for the owner, because mail would go to a model provider.
4. Write any further test with emails that neither the tester nor the builder wrote. Real past orders from a willing business, with names removed, would be best.

## Later runs

These emails are now public, so playing them again is practice and proves nothing new.

The first week's emails were also replayed on this code, as practice: 71 of 89 in time and 84 of 89 at all. The builders knew those emails.
