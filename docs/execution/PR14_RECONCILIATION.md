# PR #14 Reconciliation Against Current `main`

- **Legacy Branch / PR:** `ccr-b3d43185-vnkjhx` ([PR #14](https://github.com/kowstav/gluons_app/pull/14), commit `eb34dea`, Nov 16, 2026)
- **Evaluated Against:** `origin/main` (`e5df384`, including PR #60, PR #63–#75, PR #78, PR #80) plus PR #76 and PR #77.

## File-by-File Mapping

| PR #14 Change | Status on `main` / Action Taken |
|---|---|
| `apps/api/migrations/versions/0015_mfa_single_use.py` & `db/models.py` (`authenticator_used_steps`, `AuthenticatorUsedStep`) | **Superseded by PR #60 (`0020_mfa_single_use.py`)** — already live on `main` with cleaner revision chain. |
| `apps/api/src/gluons/identity.py` & `api/routes/auth.py` (`mfa.confirm` replay lock, `csrf_token` in session response, `same-origin` CSRF hardening) | **Superseded by PR #60 & PR #77** — `main` already enforces single-use TOTP step tracking and CSRF token return; `PR #77` adds member role/cap transactional hardening. |
| `apps/api/src/gluons/config.py` (`GLUONS_ALLOWED_WEB_ORIGINS` exact-https validation, dev-password rejection, `session_ttl_hours` bounds, hosted file-mail ban) | **Superseded on `main` + PR #77** (`validate_for_environment` already enforces exact HTTPS origins, non-dev passwords, and PR #77 bans `mail_transport == "file"` in hosted boot). |
| `apps/api/src/gluons/net.py` (`is_private_address` non-global / IPv4-mapped unwrap / multicast guard) | **Superseded by PR #76** (`neon/production-readiness` already includes `not (mapped or address).is_global or address.is_multicast`). |
| `apps/api/src/gluons/db/session.py` (`@lru_cache` sessionmaker factories cleared on `reset_engines()`) | **Already superseded / evolved cleanly** (`reset_engines()` + UTC session timezone in PR #77). |
| `apps/api/src/gluons/api/app.py` (`BodyLimit` 2 MiB streaming body cap, `unexpected_errors` JSON 500 handler inside CORS, API response security headers + hosted HSTS) | **Forward-ported here** into `apps/api/src/gluons/api/app.py` with unit regression coverage (`test_pr14_hardening.py`). Also enforces the application-level body cap required when pilots run without Cloud Armor. |
| `apps/api/src/gluons/vault.py` (`@lru_cache(maxsize=4)` KMS `KeyProvider` reuse + upfront `key_bytes` validation) | **Forward-ported here** into `apps/api/src/gluons/vault.py` with cache-clearing on `Settings` / `key_provider` tests. |

## Maintainer Action
After this reconciliation PR merges, no unique security change remains stranded on PR #14; a maintainer can safely close PR #14 as superseded/reconciled.
