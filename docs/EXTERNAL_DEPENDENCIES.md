# External configuration and verification

Never paste a secret into chat. Put local values in the git-ignored `.env`, copied from `.env.example`. Use Secret Manager versions and scoped service accounts when hosted. Setting a value here never spends money by itself, except where the table says so.

Nothing below has been tested against the real provider. Provider-double tests prove Gluons' handling only.

## Worth doing first

Google is the cheapest real proof: one OAuth client gives a live Gmail test at no cost. A model key comes next, because evaluation runs unlock model-backed skills.

## What each service needs

| Service | Where to get it | Settings | Then verify |
|---|---|---|---|
| Google Gmail | Google Cloud Console, APIs & Services: enable Gmail API, add consent test users, create a Web OAuth client with the exact `/v1/oauth/gmail/callback` URL | `GLUONS_GOOGLE_*` | Consent, refresh, revoke, send with Sent readback |
| Gmail push (optional) | Pub/Sub topic with Gmail's publisher granted, plus an authenticated push subscription | `GLUONS_GMAIL_PUBSUB_TOPIC`, `GLUONS_GMAIL_PUSH_AUDIENCE`, `GLUONS_GMAIL_PUSH_SERVICE_ACCOUNT` | Watch renewal and a real notification. Polling works without this. |
| Models | Provider consoles, or Gemini through ADC on a Google Cloud project (Terraform `enable_vertex_ai`) | `.env.example` model section | Live calls, then a held-out run per purpose. Reading order emails (`order_email_reading`, ADR-076) sends the email's subject and body to the chosen provider, without quoted earlier mail or attachments |
| WhatsApp | Meta for Developers: app, WhatsApp product, Embedded Signup configuration. Business verification is needed for real use. | `GLUONS_META_APP_ID`, `GLUONS_META_APP_SECRET`, `GLUONS_META_CONFIG_ID`, `GLUONS_META_WEBHOOK_VERIFY_TOKEN` | Signup popup, signed webhook, service window, template send |
| Voice | ElevenLabs workspace with an agent, and a number it can receive on. Twilio sells no India numbers (ADR-012), so use Exotel or SIP there. | `GLUONS_ELEVENLABS_API_KEY`, `GLUONS_ELEVENLABS_WEBHOOK_SECRET`, `GLUONS_ELEVENLABS_TOOL_SECRET` | One real inbound call, a signed post-call event, a shared order |
| Shopify | Shopify Dev Dashboard: an app set up from `infra/shopify/shopify.app.toml.example`, a development store, and protected customer data access for order webhooks | `GLUONS_SHOPIFY_CLIENT_ID`, `GLUONS_SHOPIFY_CLIENT_SECRET`, `GLUONS_SHOPIFY_INSTALL_URL`, optional `GLUONS_SHOPIFY_PILOT_SHOPS` | Install from Shopify, claim in Gluons, draft, webhooks, uninstall, payment status |
| Carrier tracking | Shippo API token | `GLUONS_SHIPPO_API_TOKEN` | Only for dispatch receipts that did not come from a connected Shippo account. Parcels bought through Gluons are tracked with the owner's own Shippo connection |
| ERPNext | An authorized site and a restricted API user | `GLUONS_ERPNEXT_BASE_URL` and `GLUONS_ERPNEXT_ENVIRONMENT` (`sandbox` or `production`), then the secure owner handoff | Identity and Sales Order read check before owner confirmation. An approved draft write and independent readback remain separate. |
| Email delivery | An SMTP provider and a verified domain | `GLUONS_SMTP_URL` | Deliverability. Local file mail proves nothing about this. |
| iPhone, iPad and Mac app | Apple Developer Program membership, an app identifier with Associated Domains and Push Notifications, an APNs key, and an App Store Connect record. **The membership costs money each year.** Steps are in `docs/runbooks/apple_apps.md` | `GLUONS_APPLE_APP_IDS` on Gluons Web; `GLUONS_PUSH_TRANSPORT`, `GLUONS_APPLE_TEAM_ID`, `GLUONS_APPLE_BUNDLE_ID`, `GLUONS_APNS_KEY_ID`, `GLUONS_APNS_PRIVATE_KEY`; the app's own `Local-Release.xcconfig` | A signed build on a real iPhone and Mac: passkey, a link that opens the app, one alert, approve and deny. TestFlight, then App Review |
| GitHub | Create the remote, then push | None in this app | CI runs for the first time. Deploy stays manual. |
| Docker | Open Docker Desktop once on this machine. It did not start unattended. | None | Build the three images and run `docker compose up`, then a real ERPNext for the order skill |
| Legal pages | A privacy policy and a data deletion instructions page on your domain | Links in the Google consent screen and the Meta app | Required for Google verification and Meta App Review |
| Google Cloud | Separate projects, billing, region, domains | `terraform.tfvars` per environment | **Chargeable.** Needs explicit owner approval before any apply. |

Prefer Application Default Credentials and scoped service accounts over downloaded keys.

The ERPNext pilot uses one operator-configured HTTPS origin per Gluons deployment. Set the environment to the actual provider account's classification. In Terraform, use the existing `plain_env` map for these two non-secret settings. The business owner enters the restricted service account key and secret only on the setup page opened from Gluons chat. The page shows the provider user for confirmation and Gluons stores the credentials in its vault. Reuse a confirmed account for subsequent workflows. To retire an ERPNext key, disconnect in Gluons and revoke the key at ERPNext. [Frappe token authentication](https://docs.frappe.io/framework/user/en/guides/integration/rest_api/token_based_authentication)

## Approvals only a business or person can give

- **Google:** restricted-scope verification and an annual CASA assessment before public Gmail use (ADR-021).
- **Meta:** business verification, app review, and legal review of WhatsApp terms section 4.7, which bars AI-primary providers at Meta's discretion. Meta also charges for service messages after a free tier.
- **Shopify:** public app review. Until then, pilot shops only (ADR-015).
- **Professional review:** legal, tax, health, insurance, appraisal and title skills stay administrative drafts until a qualified person reviews them.
- **KYC, banking and store ownership** stay with the merchant and provider. Gluons records status and never completes them.

Do not connect production customer data until privacy, retention and these approvals are settled.

## Business Engine Tier 1–3 Providers (GCP Staging/Prod Secrets)

Terraform (`infra/terraform/modules/security/main.tf`) provisions empty Secret Manager containers for the non-AWS business connectors (`stripe-connect-*`, `paddle-*`, `lemon-squeezy-*`, `razorpay-*`, `calcom-*`, `klaviyo-*`, `printful-*`, `printify-*`, `cjdropshipping-*`, `loop-returns-*`, `shiprocket-webhook-secret`, `shippo-*`, `teachable-*`, `circle-*`, `skool-bridge-webhook-secret`, `beehiiv-*`, `etsy-*`, `tiktok-shop-*`). Add versions with `gcloud secrets versions add` and list only populated names in `populated_secrets` before deploying Cloud Run revisions that reference them.

### Release 1 Scope Note on Amazon Marketplace
AWS resources and live Amazon SP-API notifications are **excluded from Release 1**. Amazon marketplace events are simulated deterministically on GitHub Actions (`.github/workflows/simulation.yml`) and labelled strictly as `simulator` evidence — separate from real provider sandbox proofs (`scripts/evidence_gate.py`). If live Amazon notifications are enabled later, revisit SQS or EventBridge requirements specifically for the events needed then.

Sources: [OAuth web-server flow](https://developers.google.com/identity/protocols/oauth2/web-server), [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes). Provider facts are in `docs/research/`.
