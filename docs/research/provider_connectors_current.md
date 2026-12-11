# Provider transport and webhook signatures — checked 2026-12-10

Web sources were read on December 10, 2026 for the shared provider adapter and webhook
signature registry (`apps/api/src/gluons/providers/http.py`, `providers/webhooks.py`). No real
provider account, key or delivery was used. Tests in `apps/api/tests/test_provider_transport.py`
compute each expected signature from the published formula below and use labelled provider
doubles and a test-only offline simulator. They establish adapter and verifier behaviour, not
provider acceptance. Confirm each scheme against a real test delivery before relying on it.

Evidence strength: **official** = the provider's own documentation; **third-party** = a
reputable integration guide (mostly Hookdeck) where the official page was not retrievable;
**unconfirmed** = no reliable source found, so no scheme is registered yet.

## Signature schemes

| Scheme key | Provider | Header and signed content | Evidence |
|---|---|---|---|
| `stripe` | Stripe | `Stripe-Signature: t=<s>,v1=<hex>`; hex HMAC-SHA256 of `t.` + raw body; any `v1` may match | Long-standing official scheme; spot-check on first test delivery |
| `paddle` | Paddle Billing | `Paddle-Signature: ts=<s>;h1=<hex>`; hex HMAC of `ts:` + raw body; several `h1` during secret rotation | Official ([signature verification](https://developer.paddle.com/webhooks/about/signature-verification)) |
| `lemon_squeezy` | Lemon Squeezy | `X-Signature`: hex HMAC of raw body with the webhook signing secret | Long-standing official scheme; spot-check |
| `razorpay` | Razorpay | `X-Razorpay-Signature`: hex HMAC of raw body with the webhook secret | Long-standing official scheme; spot-check |
| `calcom` | Cal.com | `X-Cal-Signature-256`: hex HMAC of raw body; literal `no-secret-provided` when no secret is set, which Gluons rejects | Third-party ([Hookdeck](https://hookdeck.com/webhooks/platforms/guide-to-cal-com-webhooks-features-and-best-practices)); Cal.com docs mirror shows JSON re-serialisation, so the raw-body reading must be confirmed |
| `klaviyo` | Klaviyo system webhooks | `Klaviyo-Signature`: hex HMAC of raw body followed by the `Klaviyo-Timestamp` value | Official prose ([system webhooks](https://developers.klaviyo.com/en/docs/working_with_system_webhooks)); its Python sample omits the timestamp, so **confirm with a real delivery**. Webhooks API is limited to Advanced KDP customers and app partners |
| `printify` | Printify | `X-Pfy-Signature: sha256=<hex>`; hex HMAC of raw body; no timestamp | Third-party ([Hookdeck](https://hookdeck.com/webhooks/platforms/guide-to-printify-webhooks-features-and-best-practices)) |
| `loop_returns` | Loop Returns | `X-Loop-Signature`: base64 HMAC of raw body; no timestamp | Official ([validation](https://docs.loopreturns.com/webhook-reference/validation)) |
| `shippo` | Shippo | `Shippo-Auth-Signature: t=<s>,v1=<hex>`; hex HMAC of `t.` + raw body, once HMAC is enabled | Official ([webhook security](https://docs.goshippo.com/docs/Tracking/WebhookSecurity)); no tolerance documented, Gluons applies 300 s |
| `svix` | beehiiv | `svix-id`, `svix-timestamp`, `svix-signature: v1,<b64> …`; base64 HMAC of `id.timestamp.body`, key = base64-decoded `whsec_` secret | Third-party ([Hookdeck](https://hookdeck.com/webhooks/platforms/guide-to-beehiiv-webhooks-features-and-best-practices)); beehiiv webhooks need a paid plan |
| `standard_webhooks` | Etsy | `webhook-id`, `webhook-timestamp`, `webhook-signature` (Standard Webhooks) | Official page heading only ([Etsy webhooks](https://developers.etsy.com/documentation/essentials/webhooks)); details third-party; confirm the secret format |
| `ghost` | Ghost | `X-Ghost-Signature: sha256=<hex>, t=<ms>`; hex HMAC of raw body + timestamp | Ghost forum only ([forum](https://forum.ghost.org/t/calculating-sha256-for-ghost-webhook/44438)); **confirm on the chosen Ghost version** |
| `tiktok_shop` | TikTok Shop | `Authorization`: hex HMAC(app secret, app key + raw body); no timestamp | Third-party ([Hookdeck](https://hookdeck.com/webhooks/tiktok-shop/verify)); distinct from TikTok for Developers' `TikTok-Signature` |
| `shared_token` | Zapier bridges (Skool) | `X-Gluons-Webhook-Token`: long random token the owner sets as a custom header | Gluons-defined; does not bind the body, so events are bridge records only |
| `shiprocket_token` | Shiprocket | `x-api-key`: token configured in the Shiprocket webhook | Spot-check in the Shiprocket panel before use |

**Unconfirmed, not registered:** Printful v2 (no published signature header found), Teachable
(no signature documentation found), CJdropshipping (`sign` scheme not found). Their connectors
must re-read every event from the provider API, or stay unavailable, until a source confirms a
scheme.

Replay handling: timestamped schemes reject deliveries more than 300 seconds old or ahead.
Schemes without a signed timestamp rely on the database unique key on provider event id (or
body hash), and on re-reading provider state before acting.

## Credentials and environments

- Paddle API keys created since May 6, 2025 encode the environment: `pdl_live_apikey_…` for
  production and `pdl_sdbx_apikey_…` for sandbox, on `api.paddle.com` and
  `sandbox-api.paddle.com`. Older keys have no prefix, so the owner must choose the environment.
  ([API keys](https://developer.paddle.com/api-reference/about/api-keys),
  [2025 change](https://developer.paddle.com/changelog/2025/api-key-improvements))
- Klaviyo OAuth: authorize at `https://www.klaviyo.com/oauth/authorize` with PKCE S256, token
  exchange and refresh at `https://a.klaviyo.com/oauth/token` with Basic client authentication.
  `www.klaviyo.com` token traffic has been blocked since March 31, 2025. Unused refresh tokens
  are revoked after 90 days. API calls send `Authorization: Bearer` plus a `revision` header.
  ([Set up OAuth](https://developers.klaviyo.com/en/docs/set_up_oauth))
- Cal.com OAuth: authorize at `https://app.cal.com/v2/auth/oauth2/authorize` (PKCE optional),
  token and refresh at `https://api.cal.com/v2/auth/oauth2/token`. Access tokens last 60 minutes
  and refresh tokens one year. ([OAuth](https://cal.com/docs/api-reference/v2/oauth))

## Webhook event identity (checked 2026-12-10)

Gluons reads an event's id and type only from the signed body. Headers outside the signature are
not trusted for identity or routing.

| Provider | Event id | Event type | Notes |
|---|---|---|---|
| Stripe | body `id` (`evt_…`) | body `type` | Event objects carry `pending_webhooks`, which can change between deliveries, so a redelivery may differ byte for byte |
| Paddle | body `event_id` | body `event_type` | |
| Lemon Squeezy | none: body hash | body `meta.event_name` | `X-Event-Name` repeats the name but is not signed ([webhook requests](https://docs.lemonsqueezy.com/help/webhooks/webhook-requests)) |
| Razorpay | none used: body hash | body `event` | `x-razorpay-event-id` is unique per event but not signed; at-least-once delivery, retries for 24 hours ([best practices](https://razorpay.com/docs/webhooks/best-practices)) |
| Cal.com | none: body hash | body `triggerEvent` | |
| Klaviyo | none: body hash | `data[0].type` | `Klaviyo-Webhook-Id` identifies the webhook subscription, not a delivery, and should match the body's webhook id ([system webhooks](https://developers.klaviyo.com/en/docs/working_with_system_webhooks)) |

Schemes without a signed timestamp (Lemon Squeezy, Razorpay, Cal.com, Klaviyo as implemented) rely
on the stored event key for replay protection, which lasts as long as the event is retained
(180 days).

## Adapter rules implemented

HTTPS base URLs only; relative paths matching a strict pattern with no `..`, `//`, query or
fragment; host allowlist and write permit via `GuardedClient`; no redirects followed; response
bodies capped at 2 MiB while streaming, with `Accept-Encoding: identity`; no in-adapter retries
(the gateway and job queue own retries, with `Retry-After` preserved); errors carry status and a
short provider code only, never the provider's message text; simulator connections always use
the offline simulator and it accepts only `sim_` credentials.

## Stripe API facts used by the connector (checked 2026-12-11)

- `GET /v1/checkout/sessions` filters by `created`, `status` (`open`, `complete`, `expired`), `payment_intent`, `payment_link`, `customer` and `customer_details`; `limit` is 1 to 100 (default 10), with `starting_after` and `ending_before` cursors. There is no metadata or `client_reference_id` filter, so lookup scans newest-first pages for a hashed marker in metadata. ([List Checkout Sessions](https://docs.stripe.com/api/checkout/sessions/list))
- `GET /v1/refunds` filters by `charge`, `payment_intent` and `created`, newest first, `limit` 1 to 100. A non-existent charge id returns an error. ([List refunds](https://docs.stripe.com/api/refunds/list))
- Reusing an idempotency key with different parameters is an error; keys last at least 24 hours on API v1, after which a reused key creates a new request. ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests), [Advanced error handling](https://docs.stripe.com/error-low-level))
- Test and live mode share `api.stripe.com`; the key decides the mode and objects carry `livemode`. Connect platforms address a connected account with the `Stripe-Account` header. Long-standing; spot-check on the first sandbox run.

## ERPNext stock bins (checked 2026-12-11)

Frappe keeps one `Bin` per item and warehouse with `actual_qty`, `ordered_qty` (open purchase orders), `reserved_qty` (undelivered sales orders) and `projected_qty`, among other reservation fields. Bins are a current-state cache, not a history. Gluons reads them with `GET /api/resource/Bin` and `fields` and `filters` parameters. ([Projected quantity](https://docs.frappe.io/erpnext/user/manual/en/projected-quantity); field list from a secondary source, [DeepWiki](https://deepwiki.com/frappe/erpnext/5-inventory-management); confirm on the chosen ERPNext version.)

## Paddle, Razorpay, Cal.com and Klaviyo facts used by the connectors (checked 2026-12-11)

No account, key or request was used; these are the documented contracts the simulators follow. Confirm each on the first sandbox run.

- **Paddle Billing.** `POST /transactions` takes catalog `items[]` (`price_id`, `quantity`), `custom_data` and `collection_mode`; a transaction without customer and address is created as `draft`. The checkout link is `checkout.url`. `GET /transactions` allows `per_page` up to 30, `order_by` and the `after` cursor, and cannot filter on custom data. Refunds are `POST /adjustments` with `action: refund`, a required `reason`, adjustment `type` `full` or `partial` (partial needs `items[]` of `txnitm_` ids with string amounts, tax included by default). Refunds need a `completed` transaction, start as `pending_approval` (sandbox auto-approves about every ten minutes), and a new adjustment is refused while a refund awaits approval. Adjustments take no custom data and have no single-get path, so readback lists with `id`. `GET /prices/{id}` returns `unit_price.amount` as an integer string and `status` `active` or `archived`. `Paddle-Version: 1` is current and optional. Errors are `error.type`/`error.code` (`not_found`, `invalid_field`). No idempotency mechanism is documented. ([create transaction](https://developer.paddle.com/api-reference/transactions/create-transaction), [list transactions](https://developer.paddle.com/api-reference/transactions/list-transactions), [create adjustment](https://developer.paddle.com/api-reference/adjustments/create-adjustment), [list adjustments](https://developer.paddle.com/api-reference/adjustments/list-adjustments), [get price](https://developer.paddle.com/api-reference/prices/get-price), [versioning](https://developer.paddle.com/api-reference/about/versioning), [errors](https://developer.paddle.com/api-reference/about/errors))
- **Razorpay.** Basic auth with key id and secret; test keys start `rzp_test_`, live keys `rzp_live_`, on `api.razorpay.com`. `POST /v1/payment_links` takes `amount` (smallest unit), `currency`, `accept_partial`, `description` (up to 2048), `reference_id` (unique per link, up to 40), `notes` (up to 15 pairs of 256 characters), `notify`, `reminder_enable`, and `callback_method: get` with a `callback_url`. A reused reference is refused with 400. `GET /v1/payment_links?reference_id=` returns `payment_links[]`. An id this account does not hold returns 400, not 404. `POST /v1/payments/{id}/refund` needs a `captured` payment, takes `amount`, `speed`, `notes` and `receipt` (a duplicate receipt on a payment is refused), and honours `X-Refund-Idempotency` (at least 10 characters, letters, digits, `_` and `-`; a different body under a used key is refused). Refund statuses are `pending`, `processed` and `failed`; `GET /v1/payments/{id}/refunds` takes `count` 1 to 100 and `skip`. Errors are `error.code` `BAD_REQUEST_ERROR`. The docs disagree on whether `upi_link` and `first_min_partial_amount` are required; Gluons sends neither. ([payment links](https://razorpay.com/docs/api/payments/payment-links/create-standard/), [fetch links](https://razorpay.com/docs/api/payments/payment-links/fetch-all-standard/), [normal refund](https://razorpay.com/docs/api/refunds/create-normal/), [refunds for a payment](https://razorpay.com/docs/api/refunds/fetch-multiple-refund-payment/), [fetch payment](https://razorpay.com/docs/api/payments/fetch-with-id/), [API keys](https://razorpay.com/docs/payments/dashboard/account-settings/api-keys))
- **Cal.com API v2.** Bearer auth; live keys start `cal_live_`, test keys `cal_`. Each endpoint needs its own `cal-api-version`, and a wrong or missing value falls back to an older contract: bookings create, get and cancel `2026-02-25`, list bookings `2026-05-01`, get event type `2026-06-12`. Create takes `start` (UTC ISO 8601), `eventTypeId`, `attendee` (`name`, `timeZone` required, `email`) and `metadata` (up to 50 keys of 40 characters with string values up to 500). Statuses are `accepted`, `pending`, `cancelled`, `rejected` and `awaiting_host`. Listing is cursor-based (`cursor`, `limit` up to 100, `pagination.nextCursor`/`hasMore`) with `eventTypeId`, `afterStart` and `beforeEnd` filters. Cancel takes `cancellationReason`. No idempotency key or general error shape is documented; OAuth scope names (`BOOKING_READ`, `BOOKING_WRITE`, `EVENT_TYPE_READ`) need confirming with a real client, and the API host `api.cal.com` is taken from the OAuth token endpoint. ([introduction](https://cal.com/docs/api-reference/v2/introduction), [create booking](https://cal.com/docs/api-reference/v2/bookings/create-a-booking), [list bookings](https://cal.com/docs/api-reference/v2/bookings/get-all-bookings), [cancel booking](https://cal.com/docs/api-reference/v2/bookings/cancel-a-booking), [get event type](https://cal.com/docs/api-reference/v2/event-types/get-an-event-type))
- **Klaviyo campaigns, revision 2026-10-15.** `POST /api/campaigns` requires only `data.attributes.definition` (`name`, `builder`, `send_settings` and others, all nullable). `audiences[]` (up to 10, each with a required `temporary_id` and `included`/`excluded` group ids) and `messages[]` are optional in the schema, though the prose says at least one audience is required. Status lives on each campaign message (`draft`, `scheduled`, `sending`, `sent`, `cancelled`), not on the campaign. `GET /api/campaigns` filters `name` with `contains`, plus `id`, `archived`, `builder` and dates, and pages with `page[cursor]` and `links.next`. `GET /api/campaigns/{id}` can include `campaign-audiences` and `campaign-messages`. Scopes are `campaigns:read` and `campaigns:write`. No idempotency mechanism is documented. Whether the API accepts a campaign with an audience and no message must be confirmed on the first sandbox run. ([create campaign](https://developers.klaviyo.com/en/reference/create_campaign), [get campaigns](https://developers.klaviyo.com/en/reference/get_campaigns), [get campaign](https://developers.klaviyo.com/en/reference/get_campaign), [OpenAPI 2026-10-15](https://github.com/klaviyo/openapi))
- **Lemon Squeezy.** The docs banner and press coverage say sign-ups are closed and the service shuts down on March 31, 2027, with sellers pointed to Stripe Managed Payments. No connector is built. ([docs](https://docs.lemonsqueezy.com/api/getting-started/requests), [coverage](https://techstartups.com/2026/11/16/stripe-shuts-down-lemon-squeezy-just-two-years-after-acquisition-giving-businesses-until-march-2027-to-migrate))
