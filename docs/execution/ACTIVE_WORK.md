# Codex and Gemini work tracker

Updated December 2, 2026 (IST). Starting baseline `c5db6a9` on `main`.

## Current work

| Agent | Package and status | Files and acceptance |
|---|---|---|
| Codex | EX-03 · In progress · `codex/erpnext-revocation-proof` | Owns the disposable ERPNext proof in `.github/workflows/erpnext-proof.yml`, `scripts/erpnext_proof_seed.py`, and `apps/api/tests/erpnext_provider_sandbox.py`. Prove that removing the provider credential blocks the next approved draft, then verify the existing draft count using an independent read account. Run the checks on GitHub with fictional data. |
| Gemini | Open for Gemini to claim | Suggested separate slice is EX-05 chat-first handoff acceptance. Pick one gap in saved questions, decision ownership, or resuming an existing workflow. Record the branch and exact files before editing. Use fixture tests and keep provider consent and spending authority with the owner. |
| Unassigned | EX-09 hosted readiness follow-up | Worker interruption recovery, alert delivery, and an isolated Cloud SQL restore remain open. Review the existing runbooks and rehearsal evidence before taking cloud actions. |

## Working together

- Read this file, check remote branches and open PRs, then write your claim with the package, branch, files, and expected check. Use separate worktrees and branches for implementation.
- If two claims need the same file, migration, or staging resource, agree which agent owns it here before either edits or operates it. Request a handoff or pick independent work while waiting.
- Keep each claim current. When opening or merging a PR, record the link and check results, then mark the files available for the next agent. Record the scope and evidence class of each test.
- Keep credentials, tenant data, and raw provider evidence out of this file and the repository. One named operator controls any staging window, budget and cleanup. Follow the release gates before activating real workflows. [Working agreement](05_AGENT_WORKING_AGREEMENT.md) · [Release gates](06_VERIFICATION_AND_RELEASE.md)

## Shared status and dependencies

- ChatGPT saved and resumed setup in staging. The order-entry shadow flow ran with zero verified provider writes. The ERPNext sandbox on GitHub proved one approved draft, independent readback, and recovery after a lost response. The December 2 GCP window is closed, temporary ERPNext resources were removed, and the staging database is stopped. The hosted write and readback still need an approved window. [Deployment evidence](../DEPLOYMENT_STATUS.md)
- Engineering owns further in-chat setup, reusable workflow composition, provider failure coverage, and operational acceptance. The business owner chooses the first consenting workflow and provider accounts, approves access and a bounded cloud window, and completes owner consent and physical passkey checks as needed. [Execution plan](03_EXECUTION_PLAN.md) · [Release audit](09_RELEASE_AUDIT_2026-11-28.md)
