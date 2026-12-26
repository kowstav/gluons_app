# Targets for the pilot

What the pilot promises itself, how each number is measured, and what has been measured so far. These are internal
targets. The pilot agreement promises none of them.

| What | Target | Measured by | Evidence so far |
|---|---|---|---|
| Available | API and web answer 99.5% of a month's checks, planned windows aside | Uptime checks in Cloud Monitoring | None. Needs a deployment that stays on. |
| Page speed | 95 of 100 page requests answered within 500 ms | Load balancer latency, and `scripts/load_test.py` | Local only, below |
| An order becomes a question | 95 of 100 within 60 seconds of Gluons receiving it | `approvals.created_at` minus `runs.created_at` | Local only, below |
| A yes becomes a record | 95 of 100 confirmed at the provider within 60 seconds | `action_receipts.verified_at` minus `approvals.decided_at` | Local only, below |
| Queue age | Oldest waiting job under 5 minutes. Look at 5, act at 15. | `min(run_at)` of queued jobs that are due | Local only, below |
| Lost or doubled writes | None, ever | The daily comparison in `gluons.canary`, and receipts against the provider | No loss or double in tests, faults included |
| Data loss after a disaster | At most 15 minutes | Cloud SQL point-in-time recovery | Restore from a backup proven on December 5. Point-in-time recovery not drilled. |
| Time to restore | Working again within 4 hours of deciding to restore | The restore drill in `local_and_recovery.md` | Not timed end to end |

A write is never hurried to meet a target. When a provider is down, work waits and the owner is told. That time doesn't
count against the two order targets, but it counts in the daily report.

## Load test

`python scripts/load_test.py` starts a throwaway database and the **simulated** ERP on one computer. Many businesses send
orders at the same moment, real workers read them, people approve them all at once, and the script compares the ERP with
what was approved. It fails if an order is lost, written twice or slower than the targets above.

Pilot size is one business with up to about 40 orders a day. The default run is 10 businesses with 20 orders each, all
sent within a few seconds, which is about five busy days at once.

| Run on December 26, 2026 (4 processor cores, everything on one machine) | 200 orders | 500 orders | 500 orders |
|---|---|---|---|
| Businesses and workers | 10 and 4 | 20 and 4 | 20 and 8 |
| Orders in the ERP, lost, doubled | 200, 0, 0 | 500, 0, 0 | 500, 0, 0 |
| Orders read per minute | 424 | 425 | 398 |
| Order to question, 95 of 100 within | 25 s | **61 s, missed** | **64 s, missed** |
| Yes to confirmed record, 95 of 100 within | 22 s | 56 s | **64 s, missed** |
| Page requests, 95 of 100 within | 152 ms | 161 ms | 381 ms |

What it shows: nothing is lost or doubled under load, the queue drains at a steady 400 or so orders a minute, and the
targets hold up to roughly 450 orders arriving in the same instant. More workers on the same four cores don't help, so
the processor is the limit here and not a lock. What it doesn't show: the speed of Cloud Run, of Cloud SQL's smallest
size, of a real ERP or of a network. Repeat it against staging before the pilot starts.
