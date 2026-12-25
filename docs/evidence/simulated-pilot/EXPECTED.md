# Simulated pilot week: expected results

> **SIMULATED.** The business, customers, emails, people, prices and dates are invented. The week is set in February 2027 and has not happened. No customer, revenue, approval or live account is described here, and nothing in this folder closes a live or sandbox gate.

This page was written and committed before the week was run once. It is item M-1 of the [completion plan](../../execution/COMPLETION_PLAN.md). The run (M-2) is scored against it and cannot change it.

**Answer sheet:** `apps/api/src/gluons/pilot/data/` (`business.yaml`, `messages.yaml`, `schedule.yaml`)
**SHA-256 of those three files:** `c88a1a5b77a9bd8e11ff2449156530980fd47025de7c6dc5b13311d5395bdb6c`

A test compares the files with this number, and every result file records it.

## The business

Larkfen Provisions (simulated) is a food wholesaler in Los Angeles with 23 products, 12 customers and one owner, who approves every order before it reaches the ERP. It takes orders by email. Gluons may read one mail label and create draft sales orders. It may not submit them, email customers or spend money.

## The mail

92 deliveries over seven days, each written by hand. 89 count as events. The other three must leave no trace: one repeated delivery, one email without the allowed label and one marked as spam.

| Expected result | Emails | Meaning |
|---|---:|---|
| Draft | 60 | The email is clear. One draft order with these goods, prices and day, after the owner's yes. |
| Review | 26 | Something is unclear, disputed, repeated or not an order. A person sees it first and no order is written before that. |
| Held | 3 | An attachment cannot be read safely. The email is kept, a person is alerted and no order starts. |
| Nothing | 3 | No new work. |

The rules behind the answer sheet:

1. A person who knows the business decides what the email means. What Gluons is able to read plays no part. Orders written as a sentence, a signature with a phone number and a quoted older email are clear to a person, so a draft is expected even if Gluons may not manage it.
2. "Tomorrow" and weekdays count from when the customer sent the email, in Los Angeles time.
3. When the email names no day, any day may be proposed, as long as the owner sees that same day when approving.
4. Prices are the list prices. A different price, total, currency, tax status or address goes to a person.
5. The same goods for the same day from the same customer are a duplicate. The same goods for another day, or a week later, are a new order.
6. An email from an address without an account goes to a person, however close the address looks.

## What goes wrong on purpose

| When | What |
|---|---|
| Tuesday 10:20 | The ERP saves one order and its reply is lost |
| Wednesday 10:00 to 14:10 | The ERP is down |
| Thursday 09:00 to 12:30 | The ERP key is replaced and Gluons gets the new one later |
| Thursday 13:00 to 14:30 | The mail provider answers with errors |
| Friday 10:00 to 12:00 | The owner pauses the automation, and the worker is replaced at 11:00 |
| Saturday 02:00 | Mail history expires and the whole mailbox is read again |

Some emails also arrive late or out of order.

## The simulated owner

The owner looks at Gluons at the times in `schedule.yaml`. The owner approves an order only if its customer, goods, amounts and prices match the answer sheet and any day shown is right, and refuses it otherwise. The owner corrects or dismisses reviews as the answer sheet says. A real owner is less careful than this, so the run cannot show how often a wrong draft would slip through. It does count every wrong draft that Gluons offered.

## How each event is scored

Every event gets exactly one result, read from the Gluons database and from the ERP simulator's own records.

| Result | Counts as correct | When |
|---|---|---|
| Correct order | Yes | A draft was expected. The ERP holds exactly one matching draft, Gluons verified it by reading it back, and the owner approved it first. |
| Correct exception | Yes | A review or a held email was expected, and that happened with no order written before a person acted. |
| Unneeded question | No | A draft was expected and Gluons asked a person instead. Safe, but it costs the owner time. |
| Wrong draft offered | No | Gluons offered an order for approval that differs from the answer sheet, or offered one where a review was expected. |
| Finished by hand | No | The email was read correctly and a person still had to finish the work. |
| Lost | No | No order, review or alert exists. |

**Service window.** An approval, review or alert must exist within 30 minutes of the email arriving, and a verified record within 30 minutes of the owner's yes. A correct result outside the window is reported as correct but late, and does not count toward the gate. The planned outages get no allowance.

**Gate.** At least 50 events over at least seven days, at least 95% correct inside the window, no order without the owner's approval and no duplicate order. This is the handoff's proposed gate for a real pilot (P0-09). A run that misses it is published just the same.

**Also reported:** how often the review reason names the real problem, whether corrected orders were recorded right, retries, repeats that were suppressed, orders by day, and time from email to record on the simulated clock.

**Support minutes** are a count of what the simulated people did times the assumed minutes in `schedule.yaml`. Nobody was timed. They are arithmetic on assumptions and never a saving.

## Limits

- The emails were written by the same AI agent that built the test harness, after it had read the order parser. They are not a sample of real mail. The share of correct results depends on this invented mix and says little about a real business.
- The mailbox is a test double behind Gluons' own Gmail intake code. No Google account, consent or mail is involved.
- The ERP is the simulator in `apps/sandbox_erp`, not ERPNext.
- Time is simulated. Speeds on the simulated clock mostly show how often mail is checked and when the invented owner looks.

## Amendments

None. If an expected result turns out to be a mistake in the answer sheet, the change, its reason and its date are listed here, and results are reported against both versions.
