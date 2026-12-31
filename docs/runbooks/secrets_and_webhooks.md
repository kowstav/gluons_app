# Secrets and webhooks

Secrets live in Secret Manager when hosted, and in the git-ignored `.env` locally. Never put one in chat, a ticket, a tfvars file or a log. To check that a value exists, ask Secret Manager for its metadata, not its payload.

## Staging account mail

Configure a dedicated staging sender with a STARTTLS endpoint (`smtp://…:587`) or an implicit TLS endpoint (`smtps://…:465`) and add the SMTP URL to `gluons-smtp-url` in Secret Manager. URL-encode the username and credential. Set `GLUONS_MAIL_FROM` and `GLUONS_MAIL_ALLOWED_RECIPIENTS` in staging's private Terraform inputs and include `smtp-url` in `populated_secrets`. The recipient list is comma-separated. It covers account email, invitations, and Gluons owner notifications. Customer messaging still uses its own provider connection and signed policy.

For an owner-approved Gmail pilot, use `smtp.gmail.com` on port 587 with 2-Step Verification and a dedicated Google app password. Request one sign-in code to an approved test inbox, enter it in the same browser, and record the outcome without recording the address or code. Revoke the app password when ending the pilot. [Gmail transport settings](https://support.google.com/mail/answer/7104828) · [Google app passwords](https://support.google.com/accounts/answer/185833)

## Rotating a secret

Add a new secret version, then redeploy so services read it. Disable the old version only after the new one works.

| Secret | What rotation affects |
|---|---|
| `GLUONS_VAULT_KEK_B64` (local) or the KMS key (hosted) | Every stored provider token and authenticator secret. Follow [Replacing the encryption key](#replacing-the-encryption-key). Never remove an old key before that check says it can go. |
| `GLUONS_SIGNING_KEY_B64` | Signed policies, approval decisions and Gmail intake grants stop verifying. Plan a re-signing pass with owners. Do not rotate casually. |
| `GLUONS_META_APP_SECRET` | WhatsApp webhook signatures. Rotate in Meta first, then deploy at once, because Meta signs with the new value straight away. |
| `GLUONS_META_WEBHOOK_VERIFY_TOKEN` | Only the initial webhook handshake. |
| `GLUONS_ELEVENLABS_WEBHOOK_SECRET` | Post-call signatures. A rotation can miss a call, and `POST /v1/phone-routes/{id}/reconcile/{conversation_id}` recovers it. |
| `GLUONS_ELEVENLABS_TOOL_SECRET` | Every route's derived tool header. Rebind each route with `gluons phone-bind` and update the header in ElevenLabs. |
| `GLUONS_SHOPIFY_CLIENT_SECRET` | OAuth and webhook signatures for every store. |
| `GLUONS_APNS_PRIVATE_KEY` | Alerts on Apple devices. Add the new key and its `GLUONS_APNS_KEY_ID` together, deploy, then revoke the old key. Email alerts carry on meanwhile. |
| Google OAuth client secret | New consents and token refresh. Existing refresh tokens survive if the client ID stays the same. |

## Replacing the encryption key

Each stored credential has its own data key, and only that small key is encrypted by Cloud KMS. Replacing the KMS key version means unwrapping and wrapping the data keys again. No credential is decrypted, and services keep working throughout.

Cloud KMS makes a new version every 90 days by itself, and the worker moves stored credentials to it once a day. To do it now, or to check:

```bash
gluons rotate-keys --check   # counts only, changes nothing
gluons rotate-keys           # moves up to 2,000 at a time and can be run again
```

1. Run `gluons rotate-keys` until `credentials_on_an_older_key` and `authenticators_on_an_older_key` are both 0.
2. `unreadable` must be 0. Anything counted there was left untouched. Find out which key it needs before you go on.
3. Wait one hour, so sign-ins and store installs under way can finish, and run `--check` again. It must say `"older_keys_can_be_retired": true`.
4. **Disable** the old KMS version. Don't destroy it yet. Open one connection, sign in once with an authenticator, and watch for a day.
5. Backups made before the rotation still need the old version. Destroy it only once every such backup has expired.

If a version may have leaked, make a new one first, then follow the same steps. Also replace the provider tokens themselves, because someone with the old key and a copy of the database could have read them.

**Local key.** Put the old value of `GLUONS_VAULT_KEK_B64` in `GLUONS_VAULT_PREVIOUS_KEKS_B64`, set the new one, restart, run the command, then clear the previous value.

This is tested with local keys and a stand-in for the KMS client. A drill against real Cloud KMS on staging is still to do.

## Webhook endpoints

Every one rejects an unsigned body before touching tenant data.

| Provider | Path | Proof |
|---|---|---|
| Meta | `/v1/webhooks/whatsapp` | `X-Hub-Signature-256` HMAC over the raw body |
| Meta data deletion | `/v1/webhooks/meta/data-deletion` | HMAC in Meta's `signed_request`. Put this address in the app dashboard under Data Deletion Request URL. The person gets a link to `/data-deletion/{code}` |
| ElevenLabs | `/v1/webhooks/elevenlabs` | `ElevenLabs-Signature` HMAC with a timestamp window |
| ElevenLabs tools | `/v1/voice/{route_id}/...` | Per-route `X-Gluons-Voice-Secret`, plus a read back of the conversation |
| Gmail | `/v1/webhooks/gmail` | Google-signed OIDC token for the configured audience and service account |
| Shopify | `/v1/commerce/shopify/webhooks/{connection_id}` | `X-Shopify-Hmac-SHA256` over the raw body |
| Paddle / Lemon Squeezy / Razorpay / Stripe Connect | `/v1/webhooks/providers/{provider}` | Raw-body HMAC (`Paddle-Signature`, `X-Signature`, `X-Razorpay-Signature`, `Stripe-Signature`) matching `gluons/providers/webhooks.py` |
| Cal.com / Klaviyo / Printful / Printify / Loop / Shiprocket / Shippo / Teachable / Circle / Beehiiv / Etsy / TikTok Shop / Skool bridge | `/v1/webhooks/providers/{provider}` | Provider-native HMAC / Svix / `Shippo-Auth-Signature` / `X-Pfy-Signature` / `Authorization` / `x-api-key` / `X-Gluons-Webhook-Token` before JSON parsing (Release 1 excludes live Amazon notifications; Amazon marketplace events simulate on GitHub Actions only) |

Subscribe the Meta app to `messages` and `account_update`. The second one tells Gluons when a business removes its access, or when Meta limits or turns off its account.

A signature proves who sent an event, not that its content is safe. Inbound content stays untrusted data.

ElevenLabs tool calls and initiation webhooks carry static secrets, not signatures (ADR-014). Meta and ElevenLabs do not retry forever, so a long outage needs reconciliation from the provider's records.
