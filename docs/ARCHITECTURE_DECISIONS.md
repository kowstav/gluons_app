# Architecture decisions

## ADR-080 A store preview, posts that carry a decision, and one public address for the demo

**Store preview.** `GET /v1/business-launch/plans/{id}/storefront` shows what a printed-shirt business would sell: three sample designs, a price for each and what the price is made of. Costs are labelled estimates, prices follow one margin rule in `archetypes/storefront.py`, and the preview publishes nothing. The price is saved on the launch plan, so the chat, the web and the native app show the same one.

**Posts with a decision.** A notification may carry facts: product pictures by name, whether it is sample data, and a short list of choices. The server writes the choices and their effect. `POST /v1/notifications/{id}/choose` accepts only an id from that list, once, and a second different answer is refused. The only effect today is a price in the preview. A choice never sends, buys or publishes anything, so it doesn't pass through the gateway. Anything that would must stay an approval (ADR-031).

**Three pages.** Gluons Web and the native app show Live, Feed and You. Approvals, problems and automations still have their own pages and links, one step further in. The figures on Live come from recorded orders. A business with none sees no sales card.

**One public address.** An assistant can only use an HTTPS address, so `scripts/public_demo.py` puts the labelled demo behind one: the website, the API paths it calls, `/mcp` and its sign-in. It runs `GLUONS_ENV=demo` with new keys and an empty database each time, takes nothing from the shell that starts it, gives each visitor their own business, listens only on this computer and deletes the data when it stops. API docs, webhooks and readiness are not passed on. `demo_gateway.py` is not used by any hosted environment. A lasting address still needs `infra/demo/deploy.sh`.

## ADR-079 One native app for iPhone, iPad and Mac, on the same API

Owners asked to approve and stop work from an iPhone and a Mac. `apps/apple` is one SwiftUI app for all three, with no third-party code.

- **Native, not the web page in a wrapper.** Apple rejects apps that only repackage a website, and a wrapper can't offer passkeys, alerts and Face ID on its own terms.
- **It decides nothing by itself.** It reads and writes the same routes as Gluons Web, under the same permissions, and a decision names its business as ADR-075 requires. The server never trusts a claim from the app.
- **The web keeps the serious setup.** Signing a permission, setting a budget and connecting an account open in the browser, so there is one place where authority is given.
- **One server per build.** The address is fixed when the app is built, must be https, and a release can't be pointed elsewhere. A test server can be chosen only in a debug build.
- **The sign-in is the browser's.** The session and its CSRF value live in the device's keychain, not in a cookie store or a backup. They end the same way, and the app adds no longer-lived token.
- **An alert carries a title and a page, never a body.** The body can quote a customer. When the sign-in has ended by itself, the alert names no business. Signing out, or ending that sign-in from elsewhere, stops its alerts at once. Email stays the way an alert is promised.
- **A push is an external send that isn't a business action.** Like account email, it goes from the worker directly to one fixed host, not through `gateway.execute`. It is off until configured, and the file transport is refused when hosted.
- **Offline, it shows what it last read and says so.** It never queues a decision, because an approval sent later could be for something the owner no longer wants.

## ADR-078 Wrong passwords and wrong codes are counted apart

One count for both let a stranger who only knew an email address keep a signed-in owner from using their authenticator, and let someone guessing codes block the password. Each now has its own count and its own fifteen-minute pause. A correct password never clears the count of wrong codes, and neither does a password reset, so knowing the password or reading the mailbox gives no more guesses at the second step. Passkeys and email codes work during either pause.

## ADR-077 Key rotation re-wraps data keys and never opens a credential

Each stored credential records the exact key version that wrapped its data key. A daily worker job, or `gluons rotate-keys`, moves data keys to the current version, one short locked transaction each. A credential that no key opens is left untouched and counted, because overwriting it would lose it for good. The command says when nothing needs an older version. Retiring a version stays a person's decision, because backups may still need it. The signing key is different: rotating it ends every signed policy and approval, so it needs a re-signing pass with owners and isn't automated.

## ADR-076 A language model may read order emails, and the fixed rules check every line it reads

The fixed order reader only reads lines written in shapes it knows, so many real emails went to a person. The owner chose to add a language model (December 25, 2026). Its answers are proposals, never decisions (`apps/api/src/gluons/order_model.py`).

- **Judged by meaning.** The held-out runner judges this purpose with `order_model.same_reading`: lines by quantity, unit and item in any order, each quote checked against the email, and the delivery day as the rules read it. A wrong quantity, unit or item, or a missing or extra line, still fails.
- **A short answer, priced in advance.** The product and the held-out runner both call with an output limit of 768 tokens and at most 20 lines. An answer cut off at the limit is refused, so a longer order goes to a person. No held-out run may be given more than `GLUONS_EVALUATION_MAX_USD` ($0.15 unless raised), and a run whose worst case is above its limit sends nothing. `docs/runbooks/GEMINI_STAGING.md` sets it up on staging.
- **Off until proven.** The model runs only for a business with a configured provider, a registered price and a passing held-out evaluation for the purpose `order_email_reading` (ADR-020). Each case's input is `order_model.user_message(text, subject)`, exactly what the product sends. Without all of that the fixed rules work alone, as before. An automation can also keep it out with `read_with_model: false`.
- **The rules check every line.** A line must quote the email word for word, and its quantity, unit and item must appear in that quote. Every line the rules read must be read the same way by the model. A line only the model read is accepted only for text the rules marked "could not read". Every other question the rules raise, such as an inexact quantity or a change to an earlier order, stays for a person.
- **The model never dates a delivery.** It may point at the words, and the rules read the day from them.
- **Doubt goes to a person.** A failed, refused or unavailable call, an over-long email, a disagreement, a quote that isn't in the email, or anything the model marks unclear makes the order a review, as before.
- **The owner approves each order it helped read.** Supervised mode already asks for approval. In live mode a model-read order goes to review even where the policy would let it write alone.
- **Untrusted data.** The email is data. The system prompt says so, the gateway adds its untrusted-content notice, and nothing the model returns can approve, write, send or change a permission.
- **Only the customer's own words leave Gluons.** The subject and the email body go to the provider. Quoted earlier mail and the text of attachments are removed first. A line the rules read from an attachment stands on the rules alone, as before, and an attachment they can't read still goes to a person. The provider, model, token counts, cost and request id are recorded in `usage_events`, never the text. A business can limit providers with `allowed_model_providers`.

## ADR-075 Owners read words first, and the stored record is one tap away

Requests, receipts, permissions, run history and the savings report were shown to owners as raw JSON. An owner cannot give informed approval to something they cannot read.

- **One module turns records into words** (`apps/web/src/components/readable.tsx`): amounts in their currency, dates in the reader's zone, items as a table, and only the fields that change. Empty fields are left out.
- **The exact record stays available** under a closed heading on the same card, unchanged, because it is what the approval covers. An unknown field is shown under its own name, never dropped.
- **A receipt says how Gluons knows.** Confirmed means the provider was read back. Anything else says it is not confirmed. Simulator, test account and live account are always named.
- **Measured, estimated and unchecked savings never share a line,** and a missing figure says what it needs instead of showing zero.
- **A decision names its business.** The approval page now sends the business it was opened for, so an old tab cannot decide after a switch, and says that nothing was decided.
- **Expected trial results are a form.** Each case has a name, and the same name can be given to a test input, so a labelled comparison can be made without writing JSON.

Skill configuration is still edited as structured text under its own tab. It is meant to be set by asking in chat.

## ADR-074 Every record is offered or named, and a person can close their own account

The export and the erasure each kept a list of tables by hand, and nothing noticed what was missing. Nine kinds of owner record, including invitations and signed permissions, were in no download. Four tables were in no erasure list. There was no way for a person to get a copy of their own account or to close it.

- **A new table forces a decision.** Tests compare both lists with the models and with the database catalog. A table is exported or excluded with a reason, and erased, cleared or kept with a reason. The page shows the owner those reasons.
- **Raw text stays out of the download, and the page now says so.** Message, document and order-line text was already excluded because it can hold anything a customer typed. Offering it needs its own review.
- **Closing an account is one transaction** and needs a recent sign-in. It is refused while the person is the only owner of an open business, so no business is left without anyone in charge. Businesses keep signed decisions under an account id that no longer leads to a name.
- **An invited address is no longer copied into the audit trail,** which can never be edited. The invitation keeps it until it is erased.

Two faults in closing a business were found and fixed. An owner of two businesses could not close either, because the step that ends memberships reached for both and row level security refused it. An erasure interrupted between its two database roles was marked finished with queued provider data still present; it is now marked finished last.

Kept history can still contain personal details inside receipts and audit entries. How long to keep it is a legal question per country and is not decided here.

## ADR-073 Google sign-in is a second key to an existing account, off by default

Gluons now has the browser routes for the Google identity protocol prepared under EX-06.

- **Off unless configured on purpose.** It needs `GLUONS_GOOGLE_SIGN_IN_ENABLED=true` and its own `GLUONS_GOOGLE_SIGN_IN_CLIENT_ID` and `GLUONS_GOOGLE_SIGN_IN_CLIENT_SECRET`. The Gmail client never switches it on, and signing in never grants mailbox access. It asks for `openid email profile` only.
- **It never creates or matches an account by email.** The owner signs in another way first and adds Google under Account security within ten minutes of that sign-in. The link is to Google's permanent subject. An unlinked Google account is told so and nothing is created.
- **It is one factor.** An enrolled authenticator is still asked for, and Google does not satisfy the owner second-factor rule.
- **The answer is bound to the browser that asked,** works once and expires after ten minutes. Where the web and API use different hosts, a sealed two-minute ticket carries the answer to the web host, as Gmail's return does.
- **Removing it** is allowed while a password, a passkey or a deliverable email address remains, and it works even after the feature is switched off. Adding and removing both send an email.
- **A login ignores a session cookie the browser still holds.** The earlier internal rule refused it, which would have stopped anyone whose old session had been revoked.

Proof so far is local: real token checks against a local key and an HTTP double, and a drawn stand-in for Google's page in the browser. Turning it on needs a Google Web client whose redirect is the API address plus `/v1/auth/google/callback`, a check of Google's button branding rules, and one real sign-in on staging.

## ADR-072 A lost authenticator has a way back that does not hand the account to whoever has the mailbox

An owner could turn on an authenticator but never change it, renew the recovery codes or remove it. Someone who changed phones used up eight recovery codes and was then locked out for good, so the owner rule in ADR-044 could not be switched on safely.

- **Changing it:** a current code, or a passkey sign-in from the last ten minutes, starts a replacement. The old authenticator works until a code from the new one arrives. The pending secret travels in a sealed ticket tied to the account, the session and the authenticator it replaces, so nothing half-finished is stored.
- **Recovery codes** can be renewed with a current code. Sign-in protection can be set up only within ten minutes of signing in, so a browser left open or a stolen cookie is not enough.
- **Lost authenticator, passkey at hand:** a passkey sign-in with user verification already counts as a second factor (ADR-044), so it may remove the lost one at once. This narrows ADR-038, which asked for the lost code as well.
- **Only the mailbox left:** a fresh email code starts a wait of 72 hours. The account is told by email, with a link that stops it. Entering any valid code stops it too. When the wait ends, another fresh email code removes the authenticator. If the warning cannot be sent, the wait never starts. An unused recovery lapses after seven days.
- **Turning it off** is refused for owners who must have a second factor and have no passkey. Removing it signs other browsers out. Every change sends an email.
- **Lockout:** wrong passwords no longer block email-code and passkey sign-in, because anyone who knows the address could trigger that. The lockout still slows password and authenticator guesses.

When the owner rule is on, the web app now shows one page with both choices instead of a workspace full of errors. The setting stays off by default. Turn it on for a deployment only after a physical phone has completed setup, a code sign-in and a mailbox recovery there. Someone who loses the authenticator, the passkey and the mailbox has no self-service way back. Another owner of the business can invite them at a new address and remove the old membership.

## ADR-071 Invitations follow the authority and the role that sent them

A pending invitation used to stay valid for seven days whatever happened next. An owner who invited someone as an admin by mistake and invited them again as a viewer left both links working, and an administrator removed from a business could still bring people in through links sent earlier.

- The newest invitation to an address replaces earlier pending ones in the same business. An administrator's invitation never cancels one that only an owner may send.
- Removing a member cancels the invitations they sent. Changing their role cancels the ones the new role could not send.
- Someone already on the team is not invited again. Their role is changed in the team list.
- The invitation page opens before the business chooser, so a person with no business of their own can accept, and it names the address they are signed in with.

Only the owner sees the control for a member's approval limit. It shows the risk tiers as plain words and saves on the next decision, because authority is read again on every request (ADR-043).

## ADR-060 Loop Returns cash refunds have their own approval; dispositions are read back

Loop's docs do not say whether processing a return refunds the original payment, and Loop has no refund-only call. So Gluons cannot let the process approval decide whether money goes back to a customer.

- **Plain processing:** `loop_returns.return.process` now refuses a return whose cash refund is still outstanding, meaning Loop's `refund` amount is larger than what `refunds[]` records. It also refuses when recorded refunds are larger than the return's refund, or when either cannot be read. Its readback fails if Loop records any refund during processing.
- **Processing with a refund:** `loop_returns.return.process_with_refund` is a separate action with its own permission (`refund_return`), so a policy must allow it by name. It carries the exact total and cash refund the owner approved, and both must match Loop before anything is sent. A return that already has part of its refund recorded is refused, to be reconciled in Loop. One refunded in full before inspection goes through plain processing instead. Its spending cap counts the larger of the total and the refund.
- **Refund readback:** after Loop closes the return, readback waits until `refunds[]` records exactly the approved refund, and it fails if Loop records more. The receipt keeps Loop's provider refund ids. It does not claim the customer received the money.
- **Currency:** every read sends `currency_type=shop`, because Loop documents `refund` in the shopper's currency otherwise and states no default. A refund row in another currency is unreadable, which blocks the write.
- **Dispositions:** `loop_returns.items.assess` sends up to 30 dispositions (`back_to_stock`, `resale_hold`, `recycle`, `donate`, `missing`) for line items of one named return, and only for items that the return's details list. Readback compares each item's `disposition` in the return details. After a lost reply, Gluons reads the return before sending again. Loop's 403 on this call means an item is outside the shop, so it is treated as a refusal, not a broken key. Whether `back_to_stock` restocks the store is not stated, and the receipt says so.
- **Still to confirm with a real Loop shop:** whether `process` refunds the original payment, whether `refunds[]` is complete when the return closes, which currency `refunds[].amount` uses with `currency_type=shop`, and whether the assessment's `line_item_id` is the return details' `line_item_id`. Until then, this is simulator and provider-double evidence only.

## ADR-059 Etsy shops connect through the owner's own Etsy app; TikTok Shop waits for its auth facts

An Etsy app reaches shops beyond its developer's own only after Etsy's manual commercial access review. So the owner creates an Etsy app for their own shop and registers Gluons' exact callback URL on it (`/v1/oauth/etsy/callback`, shown on the setup page). They then paste the app's keystring and shared secret into the ADR-058 key page. Etsy is the one two-stage provider in that registry:

- **Consent:** the app key and a PKCE verifier go into one vault entry on the connection session. The owner is sent to `https://www.etsy.com/oauth/connect` with an S256 challenge, a single-use state and the scopes `listings_r listings_w shops_r`. The web page follows only that Etsy address.
- **Return:** the state must belong to this owner's browser session, to an Etsy session, and to a pending session that has not expired. Gmail's callback now also refuses a state from another provider's session. On Cloud Run hosts the return crosses to the web origin in a sealed ticket. Each provider's ticket has its own key purpose, so a Gmail ticket key cannot open an Etsy ticket.
- **Checks before storing:** the code is exchanged with the verifier, and every requested scope must be granted. The token's numeric user id must match `GET /users/me`, and `GET /users/{user_id}/shops` must return a shop owned by that user, which must also match the shop that `users/me` names. The shop id becomes the account id, so Etsy webhooks match on `shop_id`. The verifier entry is destroyed whether the return succeeds or fails, and a failed return ends the session with its reason shown.
- **Tokens:** Etsy access tokens last an hour. The gateway, health check and verification refresh them under a row lock, the way Gmail does, when less than a minute remains. A refused refresh marks the connection as needing reauthorization. Etsy's own pages do not say whether refresh tokens rotate, so Gluons keeps whichever refresh token Etsy returns.
- **Gating:** Etsy is offered only when `GLUONS_KEYED_PROVIDERS` lists `etsy`. Disconnecting forgets the tokens and the app key. Revoking the app's access is done by the owner in Etsy's developer portal.

TikTok Shop is not built. TikTok's partner pages return no content to automated reads. The only readable sources, a third-party SDK and its docs, name the hosts but not the authorization path, token or refresh endpoints, their parameters or the token lifetimes. Hard-coding those from memory would break the rule that provider values are checked. The TikTok connector stays simulator-only until the owner or operator records those facts from Partner Center (`gpt_task.md` Part F).

All of this is proven against an Etsy provider double built from Etsy's documented requests and replies. No Etsy app or seller has authorized Gluons yet.

## ADR-058 Owners connect key-based providers in Gluons Web, switched on per deployment

Fourteen connectors authenticate with an API key or API user: Paddle, Razorpay, Cal.com, Klaviyo, Ghost, CJdropshipping, Printify, Printful, Shippo, Shiprocket, Teachable, Circle, Loop Returns and beehiiv. ADR-050 kept them on simulators until an owner connection flow existed. This decision adds that flow, the key counterpart of the ERPNext service account flow.

- **Where the key is entered:** a connection session (`POST /v1/connections/sessions`, or MCP `connect_service`) returns a `/connect/{provider}/{session}` link. Only the owner, signed in to Gluons Web, can submit the key (`POST /v1/connections/sessions/{id}/credentials`). Assistants never take a key: the MCP tool returns the link and says so. Fields are declared per provider, unknown fields are refused, each value must match the form that provider issues, and simulator credentials are refused.
- **Identity read:** before anything is stored, Gluons makes read-only requests through the connector's own `ProviderAPI`, with the same host list, headers and guarded client as its actions. A refused key is `PROVIDER_CREDENTIALS_INVALID`, a reply that does not confirm the account is `PROVIDER_IDENTITY_UNVERIFIED`, and nothing is stored. Paddle, Cal.com, Klaviyo, Ghost, CJ, Printful, Circle and beehiiv return an account; CJ's openId is saved because it also verifies CJ webhooks. Paddle's `api.environment` must match the key's prefix, and its reported permissions become the connection's scopes. CJ sandbox accounts are refused.
- **No identity endpoint:** Printify, Shippo, Teachable and Loop Returns have no endpoint that names the account behind a key, and Shiprocket's login reply is not documented. Their account id is a hash of the credential (Shiprocket: of the API user's email), and the display says what was checked. Razorpay's key id is its public identifier and becomes the account id. Re-entering the same key is refused as a duplicate, but a second key for the same real account is not detected. The owner's confirmation is what binds such a connection to their account.
- **Webhooks:** Razorpay and Loop deliveries name an account (`account_id`, `shop_id`) that their keys cannot read, so these connections record `webhook_account_id: None` and the account match is skipped. The per-endpoint secret, which the owner sets for that one account, is what binds those deliveries. This replaces ADR-057's expectation that the Loop connection records its shop id.
- **Environment:** a key's prefix decides sandbox or production where the provider has one (Paddle, Razorpay, Cal.com, Shippo). The others are production. A Klaviyo test account is recorded as such in the connection metadata. No label is ever inferred from a response alone.
- **After connecting:** connecting grants nothing (ADR-005): the owner confirms the account, and actions still need a signed policy. Verify and the health check repeat the identity read; a different account or environment is `PROVIDER_IDENTITY_MISMATCH` and the connection needs a new key. Disconnecting destroys the vault entry and tells the owner where to revoke the key at the provider, because Gluons cannot revoke it.
- **Switched on per deployment:** `GLUONS_KEYED_PROVIDERS` lists the providers offered. It is empty by default, so every provider stays simulator-only until an operator lists it after its first sandbox or test-account proof. `live_connection` in the catalog is true only for listed providers.

The identity requests and replies are checked against provider doubles built from the documented shapes. No provider has accepted a real key in Gluons yet. Etsy and TikTok Shop use OAuth and Stripe needs Connect, so they keep simulators until their flows are built.

## ADR-057 Signed webhooks for Printify, Shippo and Loop Returns; none for Shiprocket yet

The Tier 2 connectors from ADR-053 now have webhook contracts on the ADR-046 ingress, with the same rules as ADR-056. Each delivery's signature is checked against the raw body before parsing. The event id, type and account come from signed content only. Summaries keep ids, statuses, amounts and tracking numbers, and never names, emails, addresses or label links.

- **Printify:** the webhook's secret is chosen when the webhook is created, so Gluons issues it and the owner sends it with the create call. The event id is the delivery's `id`. One Printify token can reach several shops, and the shop is an action input rather than the connection's account, so `resource.data.shop_id` is recorded but not matched. Printify retries three times, then blocks the webhook for an hour.
- **Shippo:** the HMAC secret is issued by Shippo's solutions team on request, so the owner pastes it. Shippo's docs show the signature only as a sample variable, `HTTP_SHIPPO_AUTH_SIGNATURE`, so the `Shippo-Auth-Signature` header name is inferred and must be confirmed. Shippo sends no event id. Automated label results use the `request_id` that Shippo says to deduplicate on, and other events use the body hash. Each summary records Shippo's `test` flag, as Stripe's records `livemode`. Shippo retries only twice and states no timestamp tolerance. Gluons allows 300 seconds, so missed tracking is read back from Shippo's API.
- **Loop Returns:** the owner pastes the secret shown in Loop Admin. The event name is the `trigger`, or the `topic` when no trigger is sent. Loop sends no event id and delivers at least once, so the body hash deduplicates retries. A Loop API key belongs to one shop, so a delivery whose `shop_id` differs from the connection's account is refused. The production connection flow (ADR-050) must record the shop id as the account id. After Loop's secret is rotated, Loop keeps signing with the older secret until it expires. Before then, the owner adds a new endpoint with the new secret and points Loop's webhooks at it. Loop's two pages disagree on whether the body is normalised before hashing, and Gluons verifies the raw body.

Shiprocket gets no contract. Its API docs page did not render, and Shiprocket's support site and the third-party guides found document no payload, token header or URL rule. The `shiprocket_token` scheme stays registered but unused, and endpoint creation answers `PROVIDER_UNSUPPORTED`. Shipment status comes from reading Shiprocket's tracking API until a source documents the webhook.

## ADR-056 Signed webhooks for CJdropshipping, beehiiv, Ghost, Etsy and TikTok Shop

The connectors from ADR-054 now have webhook contracts on the same ingress as ADR-046's. Each delivery's signature is checked against the raw body before parsing. The event id, type and account come from signed content only, and the stored summary keeps ids, statuses and amounts, never names, emails or addresses. Every contract has a provider-shaped sample, so each can be exercised against a simulator connection.

A new secret source, `connection`, covers providers that sign with a key the connected account already holds. CJdropshipping signs with the account's openId from its access-token response, and TikTok Shop signs with the app key and secret. The owner pastes nothing. When the endpoint is created, Gluons copies the key from the connection's vault entry into the endpoint's own entry, so a rotated key needs a new endpoint. A connection without the key gets `CONFIGURATION_REQUIRED`, never a guessed secret.

- CJdropshipping signs with `sign`, the base64 HMAC-SHA256 of the raw body keyed by the openId. This is official and replaces the earlier "unconfirmed" entry. The event type is `type.messageType` in lower case, and the id is `messageId`. CJ does not resend failed deliveries and may deliver out of order, so missed changes come from reading CJ's orders.
- beehiiv delivers through Svix. The owner pastes the endpoint's secret, with or without `whsec_`, because beehiiv's docs do not show its format. The event id is `uid`.
- Ghost does not send the event name. Gluons reads it from the body: an added, deleted, published, unpublished, scheduled or unscheduled change, otherwise edited, and `site.changed` when no resource is present. The event id is the body hash. Gluons issues the secret, and the owner sets it on each Ghost webhook. The signature scheme still rests on Ghost's code and forum, because Ghost's docs do not describe it.
- Etsy uses Standard Webhooks with a `whsec_` secret that the owner pastes from their own app's Webhook portal. The Etsy connection holds that app's keystring. The event id is the signed `webhook-id`, which Etsy calls the call's id "even on retries". Order events carry the receipt only inside `resource_url`.
- TikTok Shop's numeric event types are named, and unknown ones are kept as `type_<n>`. Nothing time-bound is signed, so replays are caught only by the unique notification id. The rule still comes from a third-party description of TikTok's spec and must be confirmed in Partner Center.

Etsy and TikTok Shop name the shop in every delivery, and one app secret can sign deliveries for several shops. A delivery whose shop differs from the connection's account id is therefore refused as `WEBHOOK_ACCOUNT_MISMATCH`. The production connection flows that ADR-050 still needs must record the shop id as the account id. Simulator connections skip this check, as before. Gluons-issued and simulator secrets now take the shape each scheme verifies: `whsec_` for Svix and Standard Webhooks, and a key pair for TikTok Shop.

Lemon Squeezy stops taking payments on March 31, 2027 (ADR-052), and three skills still listed it:
- `digital_product_mor_and_license_ops` now reads orders and refunds from Paddle, Stripe or Razorpay. Its planned licence operation names `owner_licence_system`, because Gluons has no other licence-key connector. The operation stays `not_executed`.
- The course and export-compliance skills drop it from their payment providers.
- Archetype risks and discovery messages now recommend Paddle.

The labelled "(closing)" discovery choice, the webhook scheme and the spec remain for sellers already on Lemon Squeezy until it shuts down.

## ADR-055 Subscription changes, settlement reconciliation, reschedules, profile consent and the Amazon stock simulator

These actions extend connectors from ADR-052 and add one simulator-only connector. Like the others, they run only on offline simulators until each provider's owner connection flow exists (ADR-050).

Paddle subscriptions can be paused (R2), cancelled (R3, irreversible) or have a scheduled pause, cancel or resume removed (R2). Changes default to the next billing date. Gluons refuses before sending within 30 minutes of the next billing date and while another change is scheduled, as Paddle does, and a paused subscription can only be cancelled immediately. Resuming and changing items are not offered, because both can charge the customer at once; the owner does those in Paddle. Pauses and removals use the `manage_subscription` permission and cancellations use `cancel_subscription`, so an owner can allow one without the other. Paddle has no idempotency key here either. After a lost response the lookup reads the subscription and resends only when it is still in its earlier state.

Razorpay settlement reconciliation only reads (R0, no approval). For one day or one month it reads Razorpay's settled transactions (at most 10,000) and each settlement they belong to (at most 40). It reports Razorpay's amount, fees and tax beside Gluons' own sum of credits minus debits. A difference is reported as `unexplained_difference` and never corrected. A second read must agree on every processed settlement. It declares no scope, because scopes match exactly and both of Razorpay's OAuth scopes allow reads. The arithmetic assumes each payment's credit is already net of its fee, as the simulator models; the first real run must confirm that.

A Cal.com reschedule (R2, `reschedule_booking`) carries the start the owner saw and is refused if the booking has moved since. Cal.com makes a new booking with a new uid. Readback checks the new start, `rescheduledFromUid`, the same event type and attendees (compared by hash), and that the old booking is cancelled. A lookup after a lost response follows the old booking's `rescheduledToUid` instead of moving it again.

Gluons never grants email consent. A Klaviyo profile write (R2, `update_contacts`) goes through profile import, which creates or updates by email, has no consent field and is safe to resend. Custom property names that look like consent are refused. An unsubscribe (R2, irreversible, `unsubscribe_contact`) removes email marketing consent across the account through Klaviyo's bulk unsubscribe job. It names the profile by id, so the address never appears in a URL, and checks that id and email belong together. It sends nothing when the profile is already unsubscribed. Readback stays pending until the profile reads `UNSUBSCRIBED`. List-only unsubscribes are not offered, because Klaviyo unsubscribes a profile that is not in the named list from everything. There is no subscribe action.

Amazon gains a connector that runs only in the offline simulator. It sets one SKU's merchant-fulfilled (`DEFAULT`) quantity with the JSON Patch `merge` that Listings Items 2021-08-01 documents, so restock dates, lead times and every other attribute stay as they are. It refuses every environment but `simulator` before any request, its host is a reserved `.invalid` name, and it carries no Amazon authorization, so Release 1 still has no AWS, LWA or SigV4 (gpt_task A.5). It refuses listings that Amazon fulfils and quantities that moved since approval. Amazon answers `ACCEPTED` before applying a change, so readback stays pending until the listing shows the quantity, and a fingerprint of the other attributes must not change. The catalog now reports `connector_available` and `simulator_available` for Amazon, with `live_connection: false`, so an owner can connect the Amazon simulator. Safety buffers and the stock-out pause stay in the marketplace skill's server-side guardrails; to the connector a pause is quantity 0. The GitHub Actions marketplace event simulation on `neon/business-infra-ci` is separate and was not changed.

## ADR-054 CJdropshipping and Tier 3 connectors: supplier orders, publishing and quantity-only marketplace stock

Five more connectors use the shared adapter (ADR-046) and run only on offline simulators until each provider's owner connection flow exists (ADR-050). CJdropshipping saves an unpaid order after reading stock and a freight quote (R1) and pays one order from the CJ balance (R3). beehiiv and Ghost save a draft post (R1) and publish a reviewed draft (R3). Etsy sets one listing's quantity (R2) and TikTok Shop sets one SKU's quantity in one warehouse (R2).

CJ creates the order with `payType` 3, "create only", so nothing is charged until the separate payment. Payment is refused before sending unless the order is unpaid, its CJ total fits the approval, the approval is in USD (CJ's billing currency) and the balance covers it. Gluons pays with `payBalance` by order id, which CJ documents for one order; CJ's create page also points "create only" orders at `payBalanceV2` by shipment order id, so the first real run must confirm which one CJ expects. CJ answers refusals as HTTP 200 with its own code, so the connector reads that envelope; the vault holds the API key and each step exchanges it for an access token that is not kept. Private suppliers have no connector; they stay with the existing supplier-email skills.

Publishing is gated twice. The draft actions send an explicit draft status, so nothing goes live or out by email. Publishing needs its own approval, refuses a post that is no longer a draft or whose title changed since approval, and reads the post back. The owner reviews the body in the provider before approving, because Gluons does not compare it. Ghost emails a post only when the publish request names an active newsletter, so Gluons names one only when the approval says to email, and readback fails if an email exists that was not approved. Each Ghost site has its own admin URL, checked like any customer URL (https only, no internal address); its Admin API key signs a JWT valid for at most four minutes for each step. A Ghost site the owner keeps for testing can be connected as `sandbox`. beehiiv posts have no hidden field for a marker, so after a lost create Gluons adopts only one draft with the same title and subtitle from the last day, and stops when there are several. Ghost drafts carry an internal `#gluons-` tag, which themes do not show.

Marketplace stock changes are quantity-only and stale-safe. Etsy has no quantity-only write: Gluons reads the whole inventory, changes only the chosen offerings' quantity and sends every other field back as Etsy returned it. TikTok Shop's update must list all of a SKU's warehouses, so the other warehouses are resent unchanged. Both refuse when the current quantity differs from the quantity the owner saw (`expected_quantity`). Both read back the new quantity and a fingerprint of everything else taken just before the write, so a price, SKU, variation or other warehouse that changed shows as a mismatch. Setting an absolute quantity is safe to repeat, so a lost response is settled by reading the quantity. Automatic pausing of a listing when stock runs out is not built.

TikTok Shop's documentation could not be read on 2026-12-11, because the pages are rendered in the browser. Its signing rule, paths and request shapes come from a third-party OpenAPI description and SDK generated from those docs, which say the signing is unverified against the live API. The connector and simulator follow it and say so; Partner Center must confirm it before activation. The shared adapter can now send exact body bytes, because TikTok signs the body. Etsy's app key pair and TikTok's app key and secret travel with each shop's token in the vault, so no new setting is needed. Amazon stays simulation-only (catalog entry `simulator_only`); nothing changed there.

## ADR-053 Tier 2 connectors: print on demand, shipping, returns and course access

Seven more connectors use the shared adapter (ADR-046) and run only on offline simulators until each provider's owner connection flow exists (ADR-050). Printful saves a draft order (R1) and submits a draft for fulfilment (R3). Printify places an order (R3) and sends a waiting order to production (R3). Shippo creates a shipment to get rates (R1) and buys one label for a rate (R3). Shiprocket creates an order (R2) and assigns a courier, which generates the AWB (R3). Loop Returns processes an open return (R3) or closes one without fulfilling it (R2). Teachable enrols one student, creating them if needed, or removes an enrolment (R2 each). Circle adds one person to a space or removes them from it (R2 each).

Money is checked against what the provider itself reports, before sending: a Printful draft's calculated total, a Printify order's cost, a Shippo rate, a Shiprocket serviceability quote and a Loop return's total must fit the approved amount and currency, or the request is refused without a write. Placing a Printify order is the exception, because Printify prices an order only after it exists. Placing is therefore R3, and readback fails if the cost exceeds the approval, since a shop with automatic approval sends the order to production after 24 hours. Printify totals carry no currency, so they are taken to be in the approved currency. Shiprocket does not document when the wallet is charged, so courier assignment is treated as the purchase.

None of these providers offers an idempotency key. Where an object can carry a reference, each write carries a hash of the gateway key and a bounded lookup finds it after a lost response: Printful and Printify `external_id`, Shippo `metadata`, Shiprocket's channel `order_id`. Where it cannot (Printful submit, Printify send, Shiprocket AWB, Loop process and close, Teachable enrolments, Circle space membership), the lookup reads the object's state, and the connector refuses a change that is already in place, so a success always means Gluons made it. Loop queues processing and does not say what a repeated call does meanwhile, so after a lost response Gluons waits for the return to close instead of resending. A Shippo label still queued at readback is read again, never bought again.

Readbacks keep claims narrow: none proves that a charge settled, that a refund or gift card reached a customer, that a parcel was picked up or delivered, or that a student signed in. Shippo's signed label URL stays out of receipts. Teachable and Circle address people by email in query strings, as their APIs require; HTTP client request logging stays off, and receipts hold ids and a hash of the address.

Printful, Printify, Shiprocket, Loop, Teachable and Circle document no sandbox, so their connections are production or simulator only; Shippo test and live tokens share one host and are told apart by prefix. Shiprocket stores an API user's email and password in the vault; each step logs in and drops the token, so no token is kept anywhere else. Teachable's school API takes an API key, so its catalog entry now says `api_key`; its OAuth API acts for a signed-in student. Circle's docs disagree on `Bearer` versus `Token`; Gluons sends `Bearer`, to be confirmed with a real community. CJdropshipping is the one Tier 2 catalog provider still without a connector.

## ADR-052 Paddle, Razorpay, Cal.com and Klaviyo connectors; Lemon Squeezy is not built

Four more connectors use the shared adapter (ADR-046) and run only on offline simulators until each provider's owner connection flow exists (ADR-050). Paddle creates a checkout transaction for one catalog price (R2) and requests a refund adjustment (R3). Razorpay creates a fixed-amount payment link (R2) and refunds a captured payment (R3). Cal.com books one slot on an event type (R2) and cancels an upcoming booking (R2, irreversible). Klaviyo creates a campaign shell for chosen lists or segments with no message (R1), so it cannot send.

Each connector refuses a credential from the wrong mode before any request: Paddle and Razorpay key prefixes, Cal.com `cal_live_` keys and OAuth tokens only on production connections, and simulator credentials only on simulator connections. None of these providers documents an idempotency key except Razorpay refunds, so each write carries a hash of the gateway key where the provider can be searched for it: Paddle `custom_data` and the end of a refund's `reason`, Razorpay's unique link `reference_id` and refund `receipt` (sent also as `X-Refund-Idempotency`), Cal.com booking `metadata`, and the end of a Klaviyo campaign name. Lookups after a lost response are bounded and fail as ambiguous when inconclusive. The Cal.com lookup searches by event type and time window, never by the attendee's email.

Readbacks keep claims narrow. A checkout transaction or payment link proves a page with the approved price exists, never that a customer paid. A Paddle refund is verified while Paddle still reviews it and is reported as `awaiting_paddle_review`, not as money returned. A Cal.com booking that needs the host's confirmation is reported as `pending`. A Klaviyo draft fails readback if any message on it is scheduled, sending or sent. Paddle refunds and Razorpay refunds re-read the payment and earlier refunds first and refuse anything above what is still refundable; Paddle refuses a second refund while one awaits review, as Paddle does. Provider API versions are pinned where the provider requires one (`Paddle-Version: 1`, Cal.com `cal-api-version` per endpoint, Klaviyo revision `2026-10-15`), and the simulators refuse requests without them.

Lemon Squeezy closed new sign-ups in November 2026 and stops processing payments on March 31, 2027. Gluons does not build its connector. The catalog marks it `recommendation_only` with that notice, no plan recommends it, discovery keeps it as a last, labelled choice for sellers already there, and its signed webhook scheme stays registered for existing sellers until the shutdown. The digital products archetype now recommends Paddle. Paddle does not issue licence keys, so that archetype's licence step stays a planned, unexecuted operation.

## ADR-051 Read-only provider actions inside skills, and compatible skill versions

A skill may read a provider through the gateway with an action whose `is_write` is false. The read is policy-checked, receipted and tied to the automation's own connection like any action, but needs no approval and opens no write permit. Its readback is a second independent read: if the two disagree, the result is a mismatch for the owner to review, never a silently chosen value. In replay and shadow only the first read runs, through the connector's `prepare`, and the skill labels the result unverified. The `action` primitive keeps a read's data in run state only when the node asks for it (`keep_read`) and the action is a read; a write's preview is never stored as if it were a result. A linked trial handoff requires its source to write nothing, so a skill with only read actions still qualifies.

`inventory_reorder` 1.1.0 is the first user: when its rules name the connected ERPNext as the stock source, it reads Frappe `Bin` records (on hand less reserved, plus open purchase orders) with `erp.stock.read`. It still creates no purchase order, supplier message or payment. A contract may list `replaces_versions`, earlier versions whose saved automations and runs behave identically on it, so an additive upgrade does not strand drafts saved on the old version. A data migration was rejected because forced row level security would make a table-owner update match nothing. Any non-additive change still needs a new skill or a migration.

## ADR-050 Provider connectors run on simulators until a real connection flow exists

The Stripe connector is the first on the shared adapter (ADR-046): a hosted checkout page (R2) and an approved refund (R3, irreversible). Stripe's test and live modes share one host, so the key's prefix must match the connection's environment before any request leaves, and every readback checks `livemode`. Writes carry the gateway key as `Idempotency-Key` plus a hashed marker in metadata, so recovery after a lost response lists recent objects instead of writing again; the scan is bounded and an inconclusive scan is ambiguous. A checkout readback proves the page exists with the approved amount, never that anyone paid. Refunds re-read the payment and earlier refunds and refuse anything above what is still refundable. The required scope is Connect's `read_write`.

Having actions and a simulator does not make a provider connectable. The catalog reports `live_connection` separately; for every provider without an owner connection flow it is false, and Gluons Web says real accounts cannot be connected yet. The offline simulator answers Stripe's paths with its response shapes and error codes, replays a reused idempotency key and refuses one reused with different parameters. Its ids carry `sim`, its pages point at a reserved `.invalid` host, and it accepts only credentials it issued. The Connect OAuth flow and platform key (already listed in `gpt_task.md`) are what remain before a real account can be used.

## ADR-049 Owner discovery, answer changes and blueprint pages

Gluons Web renders discovery from the server's state: one question at a time, the server's cursor, acknowledgement gates and the top three recommendations with their estimate labels. The pages live under the Advanced menu (`/discover`, `/blueprint`, `/setup`, `/providers`) so Feed, Live and Insights stay primary. Any version conflict reloads the current question rather than guessing.

An owner may change an earlier answer (`POST /v1/discovery/sessions/{id}/revise`, MCP `revise_business_discovery_answer`). That answer and every later one are cleared and asked again in order, acknowledgements tied to cleared answers are dropped, and changing a profile answer clears the recommendations and returns the session to Stage 0. Prefilled answers, unanswered questions, expired or materialized sessions and stale versions are refused. Only the owner with `launch:write` may change answers or materialize. A blueprint shows its automations paused for approval; the only action offered before approval is a shadow test in the simulator.

## ADR-048 Expert skill packages as draft-only rule graphs

The thirteen expert packages under `packages/skills/` share one graph so each can be reviewed the same way. `expert.screen` runs the shared draft checks (input schema, source evidence, the untrusted-text scan and the skill's hard constraints from ADR-047). One rule node per case part follows. A node reads only its part of `facts` (`facts_from`) and is skipped when the part is absent, so one skill can judge a tech pack, a bulk order or a return. `expert.decide` merges every finding: any block ends at an `escalate` stop, any review at `human_review`, and otherwise the case is ready for the owner's approval. Allergen and owner-approval stops go to a person rather than stopping the case.

The packages stay `draft_only` in replay and shadow. The action allowlist has no Stripe, Paddle, Lemon Squeezy, Teachable, Circle, beehiiv, Etsy, Printful or CJdropshipping actions yet, and declaring an unregistered action would be refused at registration. Each decision therefore lists its planned provider operations with `action_registered: false` and status `not_executed`. Each contract names the connectors a later authorised graph needs, its blocker, a zero model and provider budget, and the guardrails source. Promoting a package needs registered actions, a signed policy and sandbox readback evidence (towards_prod P2).

Evaluations run through `evaluations.rule_suite`, which follows the graph without a database or provider and branches as the engine does. Fixture times are relative (`@now-5m`) so freshness rules stay testable. A parity test runs every fixture through the durable runtime in shadow and requires the same outcome and reason codes. Each archetype's bundle carries its expert package, so a materialized blueprint creates it with the merged guardrails. The India package applies across archetypes and is added by the owner.

Seven rules were added for acceptance items the first 21 did not cover: payment-risk and tracking review, listing release after a pause, course access grant from the payment readback, sponsored issue release, booking-deposit reconciliation, service quote arithmetic with field evidence, and box-cycle payment and fulfilment reconciliation. Local service packages reuse the verified OR-Tools dispatcher through the draft calculator.

## ADR-047 Deterministic business rules and server-held guardrails

The business engine's domain logic lives in five modules under `skills/domain/`: `apparel`, `creator_ops`, `marketplaces`, `compliance_regions` and `growth_retention`. Each of their 21 rules takes strict structured facts (unknown fields are refused) and returns one verdict, `pass`, `needs_review` or `blocked`, with reasons and the checks it ran. The rule also registers as a `domain` graph step that branches on that verdict. Rules perform no external action and propose what the gateway may be asked to do next: a quantity-only stock update, a revocation, a dunning restriction.

Every case-specific decision repeats its own source checks. Facts older than the rule's limit, dated in the future, or synthetic never produce a pass for a live decision. A rule that depends on provider state (stock for a channel sync, refund and access for a revocation, subscription and access for dunning) passes only on a provider readback, and a stale stock count blocks a sync instead of flagging it. Estimates (pre-order reserves, sponsor income, retainer ROI and health) are labelled `measured: false`. Regional rules prepare drafts and paperwork lists marked `qualified_review_required` and never call anything compliant. The India rail reuses the recommender's `payment_rail`, so discovery and the compliance rule cannot disagree. The legal and Stripe references are recorded in `docs/research/regional_rules_current.md`.

Guardrails come from the automation's server-side `config.guardrails`, which the blueprint materializer writes from the one-way merge of archetype defaults and owner answers (ADR-045). A step validates them with the same `DomainConstraints` model the catalog uses and refuses a case that tries to carry its own. `guardrails` is a reserved configuration key: creating or configuring an automation with it is refused, so no owner edit, assistant call or event can loosen a limit after the blueprint set it. Changing a guardrail later needs a dedicated owner path, which does not exist yet.

Five hard rules join `constraints.CHECKS` for the thirteen planned expert skills: no bulk purchase order without an approved sample, no publication or supplier order below the margin floor or with an unknown margin, quantity-only inventory updates that keep the safety buffer, owner approval for refunds above the threshold, live campaign sends, bulk price edits and live orders above the budget cap, and access revocation that counts only after a provider readback. They apply to draft packets whatever a model or the input claims.

## ADR-046 Shared provider transport and signed provider webhooks

New connectors share one adapter, `providers.http.ProviderAPI`. It fixes each provider's HTTPS origins, sends every request through `net.GuardedClient` (host allowlist, write permit, no redirects), caps response bodies while they stream, rejects unsafe paths, and maps failures to the gateway's retryable, ambiguous, auth and permanent kinds. A timeout, a lost response, an oversized body or a redirect on a write is ambiguous, so the gateway reconciles by readback instead of retrying blindly. Only short machine error codes are kept from provider errors; messages never reach logs, receipts or models. A connection in the `simulator` environment always uses the provider's offline simulator, whatever transport the caller passes, and the simulator refuses any credential it did not issue. Simulator state is per business.

Each provider's webhook contract (`providers.webhooks.WebhookSpec`) names its signature scheme, where its secret comes from (provider-issued and pasted, or Gluons-issued and shown once), and how to read the event id, type and account. Verification runs on the raw bytes with constant-time comparison and a 300-second replay window where the scheme has a timestamp. Unconfirmed schemes stay out of the registry; `docs/research/provider_connectors_current.md` records the evidence for each one.

Deliveries arrive at `POST /v1/webhooks/providers/{provider}/{endpoint_id}`. The endpoint id is a routing hint read under the system role; it proves nothing. Ingress verifies against that endpoint's vaulted secret before it parses the body, refuses disabled endpoints and disconnected accounts with 410, and refuses an event for a different provider account than the connection's. A verified event is stored once under the unique key (business, provider, external event id). The event id and type come only from the signed body; a header outside the signature never names or keys an event, so a replayed body with a fresh header is still a duplicate. Without a signed event id, the body hash is the key. A redelivery, even one whose body changed, is acknowledged as a duplicate and never processed twice, because refusing it would make the provider retry for days. Setting up an endpoint needs `connections:manage` in the owner's browser, so a signing secret never passes through an assistant.

The worker hands an event only to automations that are live or in a shadow or replay trial and subscribe to that provider and event type (`trigger.kind = provider_event`). Blueprint automations paused pending approval receive nothing. A run sees the event's minimal summary (object, id, status, amount, currency, mode), never names, emails or message content, and is marked as not yet read back: an event is a signal to read the provider, not proof of a payment. Each run is keyed by the provider event id, so a retried job cannot start a second run. After six failed attempts the event becomes a dead letter, the owner gets an alert, and the owner can retry it. A `provider_event` trigger, whether an owner writes it or a blueprint creates it, may name any catalog provider that sends webhooks; `GET /v1/providers` shows per provider whether Gluons verifies its webhooks yet (`webhook_ingress`). Shopify checkout events still arrive on the Shopify route, which does not yet hand them to `provider_event` automations, so the cart-recovery automations in two commerce blueprints stay quiet until that bridge exists. Database engines hide bound parameters, so a failed insert cannot copy a webhook payload into a traceback or log.

Both tables (`provider_webhook_endpoints`, `provider_webhook_events`, migration `0023`) are tenant data under forced RLS. `gluons_system` may only read them, to route deliveries and find events past retention. Payloads are dropped when an event reaches a terminal state and after 30 days at the latest; events are deleted after 180 days. Business export includes both tables without secrets, and business deletion removes them before connections and vault secrets. The Shopify, WhatsApp, Gmail and voice webhook routes keep their own paths.

## ADR-045 Server-controlled discovery and atomic blueprints

Business discovery is a sequence of versioned question chains in `packages/question_chains/`: one Stage 0 chain for every owner and one Stage 1 chain per archetype in `packages/business_archetypes/`. The server owns the cursor. It issues one question at a time, accepts an answer only for the current question and version, and holds an answer that raises a risk callout until the owner acknowledges exactly those callouts. Branches read only closed-choice, boolean, number or closed-format answers through the same closed condition language as the archetype catalog; free text never selects a path. A chain can set only declared plan fields, archetype guardrails within `DomainConstraints` bounds, and providers that serve the named setup area. The loader rejects anything else when the catalog loads.

Answers live in the new tenant table `discovery_sessions` (migration `0022`, forced RLS, `gluons_app` grants only). Sessions expire after 30 days. Expired unmaterialized sessions are pruned when the owner starts another, materialized sessions stay with their launch plan, and both are covered by business export and deletion. Migrations `0002` and `0007` now read a frozen `INITIAL_TENANT_TABLES` list, so a fresh install secures only the tables that exist at those revisions; each later table takes its own grants and policies in its own migration.

Materialization runs in one tenant transaction. It writes a launch plan at stage `BLUEPRINT_MATERIALIZED`, a scoped setup session and the archetype's automations, and marks the discovery session materialized. A failure anywhere rolls all of it back, and a repeated call returns the first result. Typed references that the API filters or joins on live in `launch_plans` columns: `archetype_id` and the indexed `discovery_session_id`. The answers-derived preferences, guardrails, providers, setup areas and warnings live in the plan's versioned `state`, as other launch facts already do. Guardrails merge one way only: owner answers can raise a floor or lower a ceiling, never loosen an archetype default. Automations are created in the existing `ready` status with `trigger.initial_state = paused_pending_owner_approval`, so no new status is needed and the scheduler never fires them. The owner starts a shadow or replay trial, and live operation still needs the existing signed policy and approvals. The commerce `launch.start` refuses blueprint plans.

Amazon is `simulator_only` in Release 1. The catalog, marketplace archetype, chain and blueprint label it as simulation, and the owner acknowledges `amazon_simulation_only`. Gluons has no LWA, SigV4, EventBridge or SQS code or secrets in this release, which matches the no-AWS hosting scope.

## ADR-044 Optional second factor for owners

`GLUONS_MFA_REQUIRED_FOR_OWNERS` was listed in `.env.example` but nothing read it. When it is on, an owner's browser session must come from a passkey sign-in or carry a verified authenticator code before any route that needs the business principal, including assistant consent, will act for the owner. Password and email-code sessions alone answer `403 SECOND_FACTOR_REQUIRED`. Passkey and authenticator enrollment use the plain session dependency, so the owner can still satisfy the rule. `/v1/auth/session` reports `second_factor` and `owner_second_factor_required` so the web app can route there first. Other roles are unaffected. Assistant tokens issued before the setting was turned on keep their existing binding until revoked; the check applies at consent. The default stays off until the web app handles the error.

## ADR-043 Approval authority is granted only by an owner

Blueprint doc 08 lets an admin manage technical integrations "within delegated limits" but not override owner legal or spend limits. The approver role carries `approvals:decide`, so an admin who could invite or promote an approver (including a second account of their own) could approve spend the owner never delegated. Only an owner may now grant, change or remove the `owner` and `approver` roles. Admins keep invitations and role changes among admin, operator, viewer, field representative and support. Member ids are resolved inside the current business only: the memberships policy also shows a caller's own rows in other businesses, which previously surfaced as a database policy error instead of `404`.

## ADR-042 Owner rules for operational email alerts

Expose versioned routing for supported operational email events to owners with the separately granted alert settings scope. Each rule chooses an active member role, optional quiet hours in a named timezone, and an acknowledgement deadline with owner fallback. Apply the rule when a new alert is created so a later preference change preserves the routing of alerts already emitted. Existing mandatory safety and security alerts retain their defaults.

The rules contain roles and timing. They are exported with the business and cleared on purge. Team webhook delivery requires a separate channel and provider proof.

## ADR-041 Select an existing ERPNext account within order setup

An authenticated owner can select a confirmed ERPNext connection already held by the same business. Bind it to the linked order-intake draft in the setup transaction and check both versions before changing the configuration. The draft must be ready and unsigned. The setup view resolves the current status of the selected connection, including revocation. Account reuse leaves order writing under its separate policy and approval.

## ADR-040 Session-bound CSRF for separate web and API hosts

New sessions derive their CSRF token from the opaque session token and the server signing key. The API returns the matching CSRF token in the authenticated session response and marks that response as private to the request with `Cache-Control: no-store`. The web client keeps the token in memory and uses it for writes. Older same-origin sessions retain their existing cookie token. The session bearer stays HTTP-only.

Authenticator verification also requires session CSRF. Store the last accepted authenticator time step under the account lock and reject replay across browser sessions. The browser that proves enrollment can continue in that session. Prior sessions need to complete the enrolled second step. These changes forward-port the session and authenticator work from [PR #14](https://github.com/kowstav/gluons_app/pull/14).

## ADR-039 Reusable chat guidance and an order-to-shipping trial

Serve versioned instructions for common assistant tasks through a read-only MCP tool. The guides explain the existing tool sequence and authority boundaries. The setup state and each action's policy remain authoritative.

An authenticated operator can link a multichannel order trial to an outbound shipping trial in the same business and mode. A clean order trial forwards its source run ID, item references, quantities, currency and requested delivery date. The transfer uses the existing transactional handoff and deduplication. A review exception stays with the source. The destination prepares its shipping draft and keeps carrier and warehouse evidence pending.

## ADR-038 Device passkeys for sign-in and email-code recovery

Discoverable passkeys open a standard Gluons browser session. Verify the credential for its registered account, the configured relying party and origin, user verification, and a single-use challenge bound to the requesting browser. Existing two-step verification and workspace selection still apply. Signing a spending allowance requires its own session- and policy-bound challenge. [WebAuthn authentication procedure](https://www.w3.org/TR/webauthn-3/#sctn-verifying-assertion)

Remove a lost passkey only in a recent mailbox-verified session with any enrolled two-step verification complete. Remove the credential and revoke other browser sessions in the same transaction. The verified recovery session can enroll a replacement. Challenge secrets are short-lived and are cleaned up by the worker.

## ADR-037 Role-targeted alerts with owner fallback

The existing tenant notification table carries an optional recipient role, scheduled delivery, escalation deadline and acknowledgement. Legacy alerts retain owner email delivery. A role-targeted alert is visible to that role and owners. The worker checks active membership, verified email and the environment's recipient allowlist before attempting mail. It records confirmed recipients so a definite failure for another address can be retried without replaying recorded sends. SMTP acceptance can remain uncertain if a worker stops during the call.

Explicit acknowledgement is idempotent, permission-scoped and audited. It stops outstanding escalation while preserving incident and business-record state. Gmail attachment review sends to operators and falls back to owners after twenty minutes or when the primary role has no confirmed recipients. The simulation uses the file outbox and a logical clock. Configurable routing and team webhook delivery require separate acceptance.

## ADR-036 Link two existing trial automations

An authorized assistant or operator can link an inventory reorder trial to a hardware procurement trial in the same business. Keep each automation's own lifecycle and trigger. The destination must be running in the same trial mode when the source completes. Ambiguous inventory results and results with no reorder draft leave a visible skip reason.

Create the downstream run and queue entry in the source completion transaction. Deduplicate on the downstream automation and the source run. Map eligible lines to the purchasing needs in the procurement draft, retaining the currency, estimate basis and source run. This link confers no provider or spending authority. The procurement contract stays draft-only. General runtime composition and live purchase orders require separately verified contracts and policy gates.

## ADR-035 Passkey verification for unattended spending

An owner grants an unattended spending allowance by reviewing one exact policy and verifying a passkey on the Gluons web origin. Require an eligible amount-bearing action, an explicit connection, and per-action and monthly limits. The gateway checks currency as well as the limits. The WebAuthn challenge binds the user's session to the policy fingerprint. Gluons consumes it in the same transaction as the signed policy. The assistant can request a change and link the owner to review. Policy approval and activation remain separate actions.

Hosted passkeys require an explicitly configured HTTPS origin equal to the owner web URL. Initial enrollment requires recent sign-in and completed TOTP where enrolled. A second enrollment cannot replace a registered credential. An owner can still revoke a policy after losing their passkey. Device recovery and real-device hosted acceptance remain open.

## ADR-034 Owner sign-in by email code

The owner page defaults to a short-lived email code. The code works in the browser that requested it and has five verification attempts. PostgreSQL stores keyed proofs with forced row access and purges expired challenges through existing housekeeping. New accounts are created after mailbox verification, and existing accounts keep their memberships and enrolled TOTP. The browser uses the standard session issuer. A code provides account sign-in. Spending and policy approvals keep their separate authorization requirements.

## ADR-033 Credit-limited staging

An opt-in staging profile uses zonal shared-core Cloud SQL with a fixed 10 GiB disk and native Cloud Run HTTPS origins. Run a short validation window and verify teardown of disposable resources. Keep the private database, forced tenant RLS, worker IAM, and staging-only GitHub federation. Production retains its existing infrastructure settings. Verify client address attribution on the direct HTTPS route before testing sign-in limits. [Deployment runbook](runbooks/deployment.md)

## ADR-022 Cloud SQL-compatible worker authority (supersedes ADR-003 role attribute)
Cloud SQL does not expose PostgreSQL superusers, and PostgreSQL requires a superuser
to grant BYPASSRLS. Fresh migration 0002 creates the system role without this
attribute; migration 0007 grants explicit system_access RLS policies to that separate
role and removes legacy local BYPASSRLS. The app role remains forced through tenant
RLS. Append-only grants/triggers are unchanged. Hosted Cloud SQL execution remains
untested until an authorized staging deployment.

## ADR-023 Cross-process action exclusion
An action-scoped PostgreSQL session advisory lock covers authorization, provider
execution and readback, including the gap between write-ahead receipt transactions.
It uses an independent NullPool connection so holders cannot exhaust the app pool.
Contenders return retry. Process death releases the lock; durable receipts still
require provider lookup before recovery. Gmail missing search results never prove
that an ambiguous send failed, so they require human reconciliation.

Each entry records a decision and, where it departs from the blueprint, why. Provider facts were checked on 2026-11-02 and are detailed in `docs/research/`.

## ADR-001 Modular monolith plus workers
The API, MCP server and connectors share one Python package (`gluons`), with separately deployed worker and webhook services. Follows doc 02 ("begin as modular monolith"). Next.js serves the web app.

## ADR-002 Postgres is the durable execution authority
**Blueprint:** Cloud Workflows and Cloud Tasks for orchestration.
**Decision:** a Postgres job table with leases and `FOR UPDATE SKIP LOCKED` is the single execution authority. Cloud Tasks only wakes workers. Doc 10 requires "one execution authority per task", and business state must live in Gluons regardless of the orchestrator.
**Why:** runs locally and in tests with no cloud dependency, keeps state changes and enqueues in one transaction, and survives lost wake-ups. Cloud Workflows can be added behind `BackendAdapter` if proven necessary.

## ADR-003 Isolation enforced by the database
`gluons_app` runs under `FORCE ROW LEVEL SECURITY`. `gluons_system` has no `BYPASSRLS` attribute: Cloud SQL customers cannot grant it, so migration `0007_system_policies` gives this one role explicit `system_access` policies instead. It is limited to queue claims and webhook routing. Both roles are created by migration SQL, never through the Cloud SQL Admin API, which would add them to `cloudsqlsuperuser`. History tables are append-only by trigger and by missing grants. Tests connect as the restricted role.

## ADR-004 Opaque OAuth tokens for assistants
Gluons is both authorization server and MCP resource server, so tokens are opaque and hashed at rest, giving immediate revocation by database lookup. Refresh tokens rotate with reuse detection.

## ADR-005 Two independent locks on shadow mode
`gateway` never reaches a provider write in shadow or replay, and `net.GuardedClient` separately refuses any state-changing HTTP request without a write permit. A connector bug fails loudly rather than touching a live system.

## ADR-006 Write-ahead receipts for exactly-once effects
A pending receipt commits before the provider call. A retry finds it and calls `lookup` instead of writing again. Only a matching independent readback sets `verified`.

## ADR-007 Skill contracts are a separate authority layer
Blueprint `workflow.yaml` and `SKILL.md` are treated as untrusted specifications. `packages/skills/<slug>/contract.yaml` is the executable graph, and the registry rejects any contract that leaves a blueprint step, failure branch or metric uncovered. Domain logic is Python, not a rule DSL.

## ADR-008 Capability status is derived from evidence
A skill's status comes from `skill_evidence` rows, not from a label in a file. `implemented` means it runs in shadow and passes its evals. `sandbox_verified` and `live_verified` need real provider receipts.

## ADR-009 Sandbox ERP implements a Frappe REST subset
Real ERPNext needs Docker and several GB. `apps/sandbox_erp` is a separate process with its own datastore, and one connector talks to both. Doc 12 explicitly allows a labelled simulator. Receipts carry `environment=simulator`. The connector is **not** verified against real ERPNext until that test is run.

A Sales Order receipt requires an independent read of the same draft and a match on customer, reference, currency, line counts, quantities and unit rates. Explicit delivery dates must also match. The provider total is reported separately because it may include taxes and discounts outside the approved line subtotal. Lookup requests up to two results. Multiple matches, a failed lookup, or an empty result from a real account after an ambiguous response leave the earlier write unresolved. The controlled simulator can prove an empty result in its own datastore. [Frappe REST listing](https://docs.frappe.io/framework/user/en/guides/integration/rest_api/listing_documents) · [Sales Order definition](https://github.com/frappe/erpnext/blob/version-16/erpnext/selling/doctype/sales_order/sales_order.json) · [Sales Order Item definition](https://github.com/frappe/erpnext/blob/version-16/erpnext/selling/doctype/sales_order_item/sales_order_item.json)

## ADR-010 Embedded Postgres for local development and tests
`pixeltable-pgserver` provides real PostgreSQL with pgvector and no Docker. `pgserver` itself has no Python 3.13 wheel. `docker-compose.yml` remains the equivalent path.

## ADR-011 MCP uses SDK 2.x and serves both protocol eras
**Blueprint:** `FastMCP`, session-based Streamable HTTP, DCR, core Tasks.
**Current:** `mcp` 2.3 renamed it `MCPServer`. Revision 2026-07-28 removed `Mcp-Session-Id` and `initialize`, deprecated DCR in favour of CIMD, and moved Tasks to an extension the Python SDK does not implement.
**Decision:** one endpoint serves both eras because Claude and ChatGPT docs still describe 2025-era auth. The authorization server supports CIMD and DCR, returns `iss`, and advertises `none` plus `S256`. Long-running work uses polling tools (`get_task_status`) rather than the Tasks extension.

## ADR-012 Telephony is provider-neutral; India cannot use Twilio numbers
**Blueprint:** doc 13 options A and B assume a Twilio inbound number.
**Current:** Twilio states it sells no Local or Mobile India numbers. India toll-free takes domestic callers only, and at least Jio will not forward to international numbers. Exotel has been a first-class ElevenLabs provider since 2026-06-01.
**Decision:** `PhoneRouteProvider` is an interface with Twilio (US, UK) and Exotel or SIP (India) implementations. Route setup selects by country and refuses unsupported combinations rather than promising them. A forwarding test proves routing only through an observed call from a known test caller in a time window; a missing `ForwardedFrom` proves nothing.

## ADR-013 WhatsApp builds on Embedded Signup v5
**Blueprint:** "unified onboarding" (v4), WABA ids, no popups.
**Current:** v5 shipped 2026-10-20 and uses `messaging_account_ids`. The exchange code lives 30 seconds. The flow requires a popup window, so the mobile page opens it from a direct tap and offers desktop fallback. Graph API default is `v26.0`.
**Decision:** model Messaging account id, phone number id and a nullable WAAC id. Key customers on BSUID as well as phone. Track "client payment method added" as an onboarding state, because service messages are charged since 2026-10-01 and stop without one. Dedupe on message id for at least 7 days, since Meta signatures carry no timestamp.
**Risk to surface:** WhatsApp terms section 4.7 bars providers whose AI is the primary functionality, at Meta's discretion. Needs legal review before launch; recorded in `EXTERNAL_DEPENDENCIES.md`.

## ADR-014 ElevenLabs tool and initiation webhooks use static secrets
**Current:** only post-call webhooks are signed. Tool calls and the initiation webhook authenticate with static headers. Post-call retries are off by default.
**Decision:** per-tenant secrets, compared in constant time, plus reconciliation against the conversations API so a lost post-call webhook is recovered. The initiation webhook is on the live call path, so it stays fast and fails open to a safe default greeting rather than dropping the call.

## ADR-015 Shopify: one reviewed public app, dev store for the demo
**Blueprint:** doc 14 Route A assumes one app serving many merchants, and Route B configures a transfer store through Admin APIs.
**Current:** API Terms 2.3.20 limit custom apps to one merchant. Public distribution needs app review, Shopify Billing for app charges, and no manual store-domain field. Transfer stores block custom and draft apps. Fulfillment scopes need Shopify approval.
**Decision:** code targets the authorization code grant with expiring offline tokens and refresh. Until the app is reviewed, Gluons connects one pilot merchant or dev stores only, and the UI says so. The store-domain field exists only in non-App-Store pilot mode. The YC demo uses a dev store, labelled as one. Route B stays a manual, Dev Dashboard handoff.

## ADR-016 Stripe is not a Shopify checkout route
Shopify states Stripe is not a separate third-party gateway and cannot be activated where Shopify Payments is supported. Gluons models Stripe only for Gluons' own billing and for standalone Connect merchants, and returns Gluons setup URLs, since Account Links must not leave the platform.

## ADR-017 Gluons billing starts ledger-first
**Blueprint:** subscription plus metered billing through a payment provider.
**Current:** Stripe marks the Billing Meters guide "Not Recommended" for new integrations in favour of Metronome, which lacks Connect support.
**Decision:** the append-only `usage_events` ledger is authoritative. Export to a billing provider stays behind an interface and is a business decision, recorded in `EXTERNAL_DEPENDENCIES.md`.

## ADR-018 Activepieces is a sidecar option, not an embedded library
**Blueprint:** selectively embed pieces.
**Current:** pieces are TypeScript packages needing Node. Direct connectors in Python are simpler, so `ActivepiecesAdapter` is an optional webhook backend. n8n and Windmill stay excluded, as the blueprint says.

## ADR-019 Heavy optional dependencies are isolated
Docling pulls torch (about 3.4 GB compressed on Linux), and Browser Use pins conflict with current SDKs. MarkItDown is the default document extractor. Docling runs as an optional extractor behind the same interface, and Browser Use is not installed.

## ADR-020 Model routing requires evaluated quality first
Routing filters by capability, data-provider allowance and passing `model_eval_results` for the skill, then chooses on price and latency. A model with no passing evaluation cannot be selected for a skill that requires one. Prices are effective-dated. Provider notes: Anthropic `anthropic-version: 2026-10-21` rejects `temperature`, `top_p` and `top_k`. Gemini goes through `genai.Client(enterprise=True)`.

## ADR-021 Gmail watch needs a restricted scope
`gmail.send` is sensitive, but `users.watch` and `history.list` need a restricted scope, so public launch requires Google verification and an annual CASA assessment. Test users work until then, and refresh tokens expire after 7 days while the OAuth app is in Testing status. The UI surfaces both limits.

## ADR-024 Owner account consent sits outside the action gateway
The gateway governs business actions taken for a tenant. Provider calls that only link or maintain the owner's own account are different: the Google and Meta token exchanges, Embedded Signup webhook subscription and number registration, and the Gmail watch. They run under a named `write_permit`, reachable only from an owner's browser session or a signed intake grant, and no skill, assistant or model can reach them. Shadow never creates a watch: it polls read-only.

## ADR-025 One implementation for each capability
Two lines of work built the same features. Kept: the stricter assist session (a representative's only write is a consented shadow trial), with per-representative trial scoping added; `chat.py` with sealed confirmations over the fixed-command assistant; the paged data export with an explicit column allowlist over the single-document export; `whatsapp/service.py` with Embedded Signup moved into it; `ci.yml` over `verify.yml`; and `scripts/dev.py` over the shell runners. A channel-specific intake also replaced the generic webhook inbox module, because each provider's proof and routing differ.

## ADR-026 Attempt limits live in the database as well as at the edge
Cloud Armor limits are configured but do not exist locally or before an edge is deployed. Password and second-factor failures share one per-account count, cleared for two-step accounts only by a correct code, so signing in again between guesses gains nothing. Pending consent is capped per client, and abandoned registrations are purged hourly. Per-IP limits remain the edge's job.

## ADR-027 Shopify installs start in Shopify and bind after sign-in
**Blueprint:** owners connect a store from Gluons by naming it.
**Current:** Shopify requires a public or unlisted app to start from a Shopify surface, run OAuth first, and never ask for a store domain (ADR-015).
**Decision:** the app URL verifies Shopify's signature, gives that browser a short-lived cookie, and runs OAuth before Gluons knows the owner. Only the browser holding that cookie can finish the callback, which stops a lured owner from completing someone else's install. The token is sealed against a 30-minute install record, and that browser alone holds a one-time HttpOnly claim cookie. A signed-in owner then binds the store to their current business. A store binds to one business, and reopening the app never mints a token that would retire the live one. Typing a shop domain stays for operator-approved pilots only. Uninstall and the three compliance topics arrive at one app-level endpoint, routed by the signed body, and each body must match its topic exactly so none can be replayed as another.

## ADR-028 Lapsing access is found before an automation needs it
Google refresh tokens can be revoked, or expire weekly while a consent screen is in testing. Shopify refresh tokens lapse 90 days after issue, and Meta business tokens may expire with no renewal API. A health check every 6 hours renews or verifies each connection. A refused grant becomes `needs_reauth` with one urgent email, and an expiring Meta token gets a warning 7 days ahead. Refreshing a Shopify token is serialized per store and classified as retryable on timeouts, because Shopify keeps a presented refresh token valid until its successor is used.

## ADR-029 Deletion purges after a grace period and keeps signed history
A deletion request closes access at once. After `GLUONS_DELETION_GRACE_DAYS` (default 30), the purge deletes leaf business records and clears the content of rows that kept history points to: runs, approvals, automations, plans and business facts. Audit events, approval decisions, run events, usage and action receipts stay as the accountability record, and the audit chain still verifies afterwards. How long that record is kept needs legal review per jurisdiction.

## ADR-030 Isolated Gmail self-proof

The first provider proof uses a test-only skill and action in an explicitly enabled local environment with a loopback database and isolated skill catalog. It follows the existing gateway, signed policy, owner approval, receipt, and Gmail readback boundaries. The fixed synthetic message can go only to the confirmed account, with a narrowly scoped policy expiring within 24 hours and a stable automation-wide idempotency key. Authority and connection state are rechecked under database locks immediately before the write; an uncertain outcome is reconciled instead of blindly resent. The test fixture does not change the historical blueprint or establish production readiness, delivery, or a real-provider result. Real execution requires separate owner authorization and private evidence.

## ADR-031 Chat-first workflow setup

Use the existing MCP tools for independent capabilities and the existing setup session for conversation progress. Gluons returns the next question, allowed answers, relevant Passport suggestions, and existing tool names to the assistant. A new business and an existing process use different questions. Decision preferences are planning input. Connection grants, signed policies, and payment approvals remain separate.

Guided sessions use the current tenant, creating owner, 30-day deadline, version checks, and setup session export and purge paths. An assistant with the same authenticated owner and business can reopen the session within its OAuth scopes. The projection discloses only confirmed selling-region suggestions from the Passport. Contact information, full transcripts, credentials, and raw provider responses are outside this intake. Typed questions and bounded answers are revisable before linking a draft. Audit events name the question without the answer.

The first executable handoff uses the existing order-entry graph. Gmail setup reuses the existing confirmed-account and OAuth handoffs with read-only intake scopes. The owner reviews mailbox ingestion separately. Launch setup links the existing launch plan. Unsupported requests can be retained as planning notes with an explicit execution blocker. A synthetic order case can enter the existing queue only while the order automation is in replay or shadow mode, checked under the automation's row lock. General composition, passwordless sign-in, and hosted provider acceptance are separate work.

The Gmail intake review binds the setup version to the confirmed mailbox, linked order task and exact label IDs. An authenticated owner reviews that version in a targeted page. Approval saves the signed polling grant and schedules sync in the same tenant transaction. The mailbox consent leaves order and email actions governed by their existing policies and approvals. Setup data follows the existing session export, expiry and deletion paths.

## ADR-032 Inventory reorder trials

Register the generic reorder review as a first-party playbook beside its contract. The historical catalog and its 31 entries remain intact. Use the existing trial and run queue, with a stock evaluation step followed by supplier grouping. Rules use one stock location and currency per automation. The run captures a copy of the rules at submission so delayed execution and retries use the same inputs.

The contract is draft-only and declares zero provider actions. The report identifies supplied stock and configured cost estimates. Business details live in the run and its owner export. The retained completion event records status without copying the report. Deletion uses the existing automation and run scrubbing rules. A future purchase workflow requires a chosen source and purchasing system, scoped access, owner approval and a matching provider readback.

## ADR-033 Versioned chat intake and decision review

Version the question sequence within the existing durable setup session. Earlier sessions keep their saved progress and question contract. New sessions ask about the type of offer or the state of the existing process before collecting delegated decisions. A delegation within rules requires a recorded rule before intake is complete. Changing an offer invalidates choices tied to that offer. Digital and service setups retain their answers without linking to the physical-goods launch plan. Continue using the existing edit, version, expiry, export and deletion paths for the stored answers.

The decision summary and setup-area prerequisites are derived from the answers. They help the owner see what can be reused and which decisions need review. They do not create provider grants, edit workflow policies or elevate an assistant's authority. Sending payments, receiving payments and alerts have distinct prerequisites even when accounts can be reused.

## ADR-034 ERPNext owner connection for one configured site

Bind the ERPNext setup session to a deployment-configured HTTPS origin and an explicit provider environment. The assistant can start the existing connection session and read its status. The authenticated owner submits the service account credentials on a targeted browser page. The app checks the account identity and Sales Order read access before vaulting the credentials, then requires the owner to confirm the account. It reuses the existing tenant and actor checks, expiry, audit and disconnect behavior. The account check and confirmation do not authorize order writes. A signed policy and any payload-bound approval still govern the gateway.
