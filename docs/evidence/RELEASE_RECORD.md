# Release record: template

Copy this file for each release and fill every row. An empty row means the release isn't ready. Put no personal details,
keys or provider account numbers here, because the repository is public. Name private evidence by its reference only.

| | |
|---|---|
| Release and date | |
| Commit | Full hash. Must be in `main`. |
| Pull requests since the last release | |
| CI run | Link. Every job green on that commit. |
| Image digests | api, worker, web, each `sha256:`. The same digests go to every environment. |
| Database change | From and to. Upgrade from the running version tested: yes or no. |
| Skills | `packages/skills/releases.yaml` release name. Any change of decision. |
| Settings changed | Names only |
| Backup | Reference and time, taken before the change |

## Results, by kind of evidence

A stronger kind never comes from a weaker one. "None" is a fine answer. A guess isn't.

| What was shown | Local | Simulator | Provider's test account | Staging | Live |
|---|---|---|---|---|---|
| Order email to confirmed record | | | | | |
| Denied, expired and changed approvals | | | | | |
| Lost answer, outage and reconnect | | | | | |
| Separation of two businesses | | | | | |
| Phone run (`docs/OWNER_PHONE_RUN.md`) | | | | | |
| Load test (`docs/runbooks/TARGETS.md`) | | | | | |
| Restore and key rotation drills | | | | | |
| Seven-day pilot | | | | | |

## Known limits

What an owner could run into, in their words, and what to do about each.

## Way back

| | |
|---|---|
| Previous digests | |
| Does the old version run on the new database? | |
| Who decides to go back, and what triggers it | |

## Decision

| Role | Person's reference | Decision | Date |
|---|---|---|---|
| Built it | | | |
| Checked it, not the same person | | | |
| Owner of the release | | | |
