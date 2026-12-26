# Threat model and data flow

Written on December 26, 2026 for the pilot release, from the code. No outside person has reviewed it. An independent
review is still required before real customer data (GA-1).

## Where data goes

```mermaid
flowchart LR
  owner([Owner's browser]) -- session cookie + CSRF token --> api
  assistant([Assistant: ChatGPT, Claude, Gemini]) -- OAuth token, scoped --> mcp[MCP server] --> api[API]
  provider([Gmail, WhatsApp, Shopify and others]) -- signed callback --> inbox[(Webhook inbox)]
  api --> db[(PostgreSQL, one business per transaction)]
  inbox --> queue[(Job queue)] --> worker[Worker]
  worker --> gateway{Action gateway} -- approved write, then readback --> provider
  gateway --> db
  worker -. order text, only if switched on .-> model([Language model])
  api & worker -- encrypt and decrypt data keys --> kms[Cloud KMS]
  worker -- alerts --> mail([Email])
  support([Support helper]) -- owner's time-limited invitation --> api
```

| Data | Kept where | Who can read it |
|---|---|---|
| Customer orders, messages, names, addresses | PostgreSQL, rows locked to one business | Members of that business, by role |
| Provider keys and tokens | PostgreSQL, sealed with a data key that Cloud KMS seals, bound to the business and record | The worker, for one call. Never shown again, exported or logged. |
| Passwords, codes, session and invitation tokens | Hashes only. Authenticator secrets are sealed. | Nobody |
| Audit log and decisions | PostgreSQL. Audit entries are chained, and the database refuses to change or delete either | Members, by role |
| Receipts | PostgreSQL, updated only as a write is sent, checked and settled | Members, by role |
| Logs and traces | Cloud Logging, after a filter removes secrets | Operators |

## What we protect, in order

1. No write reaches a provider that the owner didn't allow.
2. No business sees or changes another's data.
3. Provider keys stay secret.
4. The record of what happened can be trusted.

## Threats and what stops them

| Way in | Threat | What stops it | Proof |
|---|---|---|---|
| **Customer messages** | An email tells the software to ignore its rules, change a bank account or send goods elsewhere | Message text is data. Fixed rules read orders, unknown senders and unclear lines go to a person, and only signed permission lets the gateway act. If a model reads the text, every line is checked against the text again. | `test_order_reader.py`, `test_unclear_orders.py`, `test_pilot_simulation_scenario.py` |
| **Callbacks from providers** | Forged, replayed, late or out-of-order events | Signature over the raw body, age limit where the provider signs a time, one row per event ID, and the provider is read again before a fact is believed | `test_provider_webhooks*.py`, `test_connections.py`, `test_whatsapp.py` |
| | An event for one business lands in another | The account in the signed event picks the business. An unknown account is refused or set aside. | `test_whatsapp.py`, `test_provider_webhooks.py` |
| | Oversized or endless bodies | Bytes are counted as they arrive, with smaller limits per route | `test_platform_hardening.py` |
| **Job queue** | A job runs twice or a worker dies halfway | Leases, one idempotency key per write, a receipt before the call, and a lookup instead of a second send when the answer is lost | `test_core_runtime.py`, `test_failure_matrix.py`, `scripts/load_test.py` |
| | Someone outside wakes or feeds the queue | Internal routes accept only Google-signed identity for the right audience | `test_internal_wake.py` |
| **Assistants** | An assistant is talked into something, or acts beyond what the owner meant | Scoped tokens. An assistant can prepare and ask. It can't sign a permission, approve above its limit, invite people or connect an account. | `test_mcp_server.py`, `test_mcp_tools_contract.py`, `test_assistant_oauth_hardening.py` |
| | A stolen or replayed token | Short life, rotation, reuse ends the whole family, and tokens are bound to this server | `test_assistant_oauth.py` |
| **Sign-in** | Guessing passwords or codes, or trying many accounts | Limits per address and per mailbox, lockout after eight wrong tries, one-use codes, passkeys, an optional second step | `test_platform_hardening.py`, `test_email_sign_in.py`, `test_second_factor.py` |
| | Taking an account over through its mailbox | A mailbox alone can't remove an authenticator at once: a 72-hour wait with a warning and a stop link | `test_second_factor.py` |
| | A malicious page acts in the owner's browser | SameSite cookies, a token on every change, fixed allowed origins, and the business is named on each decision | `test_security_hardening.py`, `test_api_foundation.py` |
| **Another customer** | Reading or changing data across businesses | Row security is forced in PostgreSQL for the app's role, so a forgotten filter returns nothing | `test_api_foundation.py`, `test_core_identity.py` |
| **Outgoing calls** | A document or a model points Gluons at an internal address | Each connector has a fixed list of HTTPS hosts, private addresses are refused, no redirects, and writes need a one-time permit from the gateway | `test_provider_transport.py`, `test_provider_boundaries.py` |
| **Support and staff** | A helper sees or changes more than the owner agreed to | The owner invites one person for a limited time. The helper can prepare a setup but can't sign, approve, connect or export, and every step is in the audit log. | `test_assist_sessions.py`, `test_assist_trial_limits.py` |
| | An operator with database access | Separate roles for app, worker and migration, keys in Cloud KMS, and an audit chain that shows an edit. **Not prevented:** someone with both the database and the KMS role can read keys. | Cloud IAM review still open |
| **Software supply** | A changed or vulnerable package or image | Exact locked versions, pinned build steps, secret, dependency and image scans on every change, one digest from build to release | CI |

## Accepted for the pilot

- Order text is stored in readable form in the database so owners can check it. The disk is encrypted, the column isn't.
- Losing the authenticator, passkey and mailbox together has no self-service way back. See `LOST_SIGN_IN.md`.
- One region. An outage there stops the service until it returns or a backup is restored elsewhere.
- The language model reader is off. Turning it on sends order text to Google Cloud and needs the owner's yes.

## Before real customer data

1. An independent person tests sign-in, separation of businesses, the gateway and the callbacks.
2. An IAM review of the production project, with two named people for break-glass access.
3. The key rotation and restore drills on staging.
4. A lawyer settles how long kept receipts may hold a customer's details.
