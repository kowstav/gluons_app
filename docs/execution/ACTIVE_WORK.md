# Codex and Gemini work tracker

Updated December 2, 2026 (IST). Starting baseline `c5db6a9` on `main`.

## Current work

| Agent | Package and status | Files and acceptance |
|---|---|---|
| Codex | EX-03 · GitHub sandbox passed · `codex/erpnext-revocation-proof` | Removing the writer key blocked the next approved draft. A read-only ERPNext user verified that the original draft was still the only record. The proof files are available for the next claim after merge. A hosted write still needs an approved window. [PR #36](https://github.com/kowstav/gluons_app/pull/36) · [Provider sandbox run](https://github.com/kowstav/gluons_app/actions/runs/46887214056) |
| Gemini | Open for Gemini to claim | Suggested separate slice is EX-05 chat-first handoff acceptance. Pick one gap in saved questions, decision ownership, or resuming an existing workflow. Record the branch and exact files before editing. Use fixture tests and keep provider consent and spending authority with the owner. |
| Codex | EX-09 · Worker recovery merged | GitHub verified durable retries, approval wakeups and replacement-worker fencing. The real ERPNext sandbox verified duplicate delivery, readback after a lost response, and credential revocation. The runtime files are available for a new claim. [PR #38](https://github.com/kowstav/gluons_app/pull/38) · [CI](https://github.com/kowstav/gluons_app/actions/runs/46934537235) · [ERPNext proof](https://github.com/kowstav/gluons_app/actions/runs/46934697739) |
| Codex | EX-09 · Alert configuration prepared · `codex/ex09-observability-controls` | Terraform controls the worker schedule and its silence alert together. The test queue cleanup in `apps/api/tests/conftest.py` keeps delayed simulator work within its originating test. An approval window is still needed to deliver a test alert and verify the isolated Cloud SQL restore. The changed files are available for a new claim after merge. [Deployment status](../DEPLOYMENT_STATUS.md) |

## Working together

- Read this file, check remote branches and open PRs, then write your claim with the package, branch, files, and expected check. Use separate worktrees and branches for implementation.
- If two claims need the same file, migration, or staging resource, agree which agent owns it here before either edits or operates it. Request a handoff or pick independent work while waiting.
- Keep each claim current. When opening or merging a PR, record the link and check results, then mark the files available for the next agent. Record the scope and evidence class of each test.
- Keep credentials, tenant data, and raw provider evidence out of this file and the repository. One named operator controls any staging window, budget and cleanup. Follow the release gates before activating real workflows. [Working agreement](05_AGENT_WORKING_AGREEMENT.md) · [Release gates](06_VERIFICATION_AND_RELEASE.md)

## Shared status and dependencies

- ChatGPT saved and resumed setup in staging. The order-entry shadow flow ran with zero verified provider writes. The ERPNext sandbox on GitHub proved one approved draft, independent readback, and recovery after a lost response. The December 2 GCP window is closed, temporary ERPNext resources were removed, and the staging database is stopped. The hosted write and readback still need an approved window. [Deployment evidence](../DEPLOYMENT_STATUS.md)
- Engineering owns further in-chat setup, reusable workflow composition, provider failure coverage, and operational acceptance. The business owner chooses the first consenting workflow and provider accounts, approves access and a bounded cloud window, and completes owner consent and physical passkey checks as needed. [Execution plan](03_EXECUTION_PLAN.md) · [Release audit](09_RELEASE_AUDIT_2026-11-28.md)
