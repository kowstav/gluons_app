# Fresh simulated week: expected results

The week has since been played: [results](RESULTS.md) and [what they mean](FINDINGS.md). The page below is as it stood before the run, apart from where the emails are kept.

> **SIMULATED.** The business, customers, emails, people, prices and dates are invented. The week is set in April 2027. Nothing here describes a real customer, and nothing here closes a live or sandbox gate.

Written and committed on December 25, 2026, before this week was played once. It exists because the [first week](../FINDINGS.md) missed its pass mark, and its emails are now known to the people fixing the faults.

## The emails are sealed

The emails and their right answers were kept out of this repository until the run, so the fixes could not be shaped to them. This page fixed them in advance instead. They are now in [data](data).

**SHA-256 of `business.yaml`, `messages.yaml` and `schedule.yaml`:** `83e86165594a5f0fed202598c787f8aabf43ce0347256a99f59af262742a0142`

Anyone can check the three files against this number with `gluons.pilot.scenario.digest`.

## The week

A second invented business: a wholesaler of coffee and cafe supplies in Chicago, with 27 products and 14 customers. Each customer keeps one way of writing, such as a numbered purchase order, a formal letter, a phone message or a dictated line.

| Expected result | Emails |
|---|---:|
| Draft order, after the owner's yes | 70 |
| A question for a person first | 26 |
| Held, because a file cannot be read | 2 |
| Nothing: spam, a repeated delivery, an email outside the owner's label | 3 |

98 of the 101 count as events. The rules behind the right answers are the first week's.

## Time limits

Every email carries its own limit, written into the sealed file.

- **An order** must be verified in the ERP before the first pick list printed at least two hours after it arrives. Lists print at 06:30 and 18:00 every day.
- **A question** must be where a person can see it within 60 minutes from 06:00 to 20:00, and otherwise by 07:00.

The first week allowed 30 minutes for everything. These limits follow what a warehouse needs. The owner looks at Gluons at set times, and every order that arrives in ordinary conditions can still make its list.

## Planned outages

Sized to an ordinary week, with a mail service that is up 99.9% of the time and a self-hosted ERP that is up 99.5%. That is about 10 and 50 minutes away in seven days.

| When (Chicago time) | What |
|---|---|
| Tuesday 11:20 | The ERP saves one order and its reply is lost |
| Wednesday 12:40 to 13:15 | The ERP is down |
| Thursday 09:30 to 09:45 | The ERP key is changed as planned |
| Thursday 14:05 | An update replaces the worker while it holds work |
| Friday 10:10 to 10:20 | Mail cannot be read |
| Friday 15:00 to 15:30 | The owner pauses the automation |
| Saturday 22:00 to 22:15 | The ERP is updated |

An email counts as **inside an outage** if it arrives during one of the five timed windows or up to two hours before it starts. That is 17 of the 98.

## How it is scored

Each event is **right** (correct within its limit), **right but late**, or **wrong**. Wrong includes a question nobody needed. All three are reported for every email, and separately outside and inside the outages.

**Pass mark, on all emails:** at least 95% right, no order without the owner's approval and no duplicate order. Outages get no allowance. The split outside outages is information and passes nothing.

## Rules for the run

1. It is played once, on the code the build work hands over. That result is published whatever it is.
2. If the test itself breaks, the fault, the repair and both runs are recorded here.
3. No expected result changes after the run starts. A mistake in the sheet is listed below and the result is given both ways.
4. Later runs on the same emails are practice and are labelled so.

A trial with 21 placeholder emails was played to prove that this week's business, clock and outages run through. The sealed emails were not used.

## Limits

- The emails were written by the same AI agent that built the test, after it had read the order reader and knew what the first week got wrong. They are new to the build work and not to the author.
- They are not a sample of real mail, so the share says little about a real business.
- The mailbox, ERP, clock and owner are simulated. The limits of the [first week](../EXPECTED.md) apply here too.

## Added on December 25, 2026, after the page was fixed and before the run

Nothing in the sealed files changed.

**What the build work had seen.** It read the description of pull request 103, which lists the first week's faults with short examples, and fixed them in general. It has not seen the sealed emails. Ten sealed emails share a pattern with one of those examples, so the result is also given without them:

| Pattern named in pull request 103 | Sealed emails |
|---|---|
| "Our order is attached", or a table with headings | `mo-11`, `tu-10`, `we-08`, `fr-10` |
| "1 tub" | `tu-18`, `fr-03` |
| A remark that names a weekday, or a weekly repeat with no day | `mo-01`, `tu-13`, `su-05` |
| "Tomorrow" on a delayed email | `th-17` |

**Changes to the test itself.** Mail now reaches Gluons through the worker's own mail jobs, so what they do in an outage is the product's doing. Before, the test called the reading functions for them. The mailbox double also answers the new check that the owner's label still exists. A trial with the 21 placeholder emails passed again.

## Amendments

None.
