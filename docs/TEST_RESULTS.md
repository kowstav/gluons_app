# Test results

Results are recorded from actual runs, newest first. Provider-double tests are labelled as such and prove Gluons' handling only, not the provider integration.

## Add to chat, the public demo's visitors, and the film (2026-12-31)

Claude, `claude/apple-apps`, on the same Intel Mac. **Demo data and offline simulators throughout. No assistant app, tunnel, provider, simulator or physical device was used on this computer.** GitHub's iPhone and iPad runs are listed by commit.

| Check | Result |
|---|---|
| GitHub's iPhone, iPad and Mac runs of `5d5c666` | **Failed, past sign-in this time.** One finding was the app's: the unread dot in a post was its own target, far too small for VoiceOver. It is now read with the post's title. The others were the checks: a page counted as open in a tab already left, a read not waited for, a sidebar icon tapped in place of its row, and the system's own title bar and tab bar reported as the app's text |
| GitHub's iPhone, iPad and Mac runs of `0fc6eb8`, now listing every finding of Apple's accessibility check at once | **Failed, and most of it was the app's.** Mac: closed sections VoiceOver couldn't open, an email and a note field with no name, facts and the sales chart with no role. iPhone: green words on a tinted card at 4.30 to 1, the system's grey headings and notes, a request's summary cut at three lines, lines of a record as targets too small to hit, and a table heading hidden from VoiceOver. iPad, as well: faint counts and a green-on-grey chosen row in the sidebar, and page names cut there at the largest text. All changed. The next row has the result |
| GitHub's runs of `51ed8a3` | **Mac: Apple's check passed.** iPhone: the price was settled from its post. Still failed on three counts. On the Mac, the outside test found the price already settled by the in-app test on the same server, so each now gets its own server. The amount on a request had a spoken name that didn't match the words on screen. The rest was the check: it enlarges the text, and reports what then slides off the screen. The recordings show those words whole, so the check now leaves out what sits below the top two fifths, and the tour takes three pictures at the largest text size for a person to look at |
| The same recordings, looked at frame by frame | **Two more faults no test reported, both at large text.** The initials on You turned into "…", and a badge in the Feed covered the title below it. The wrapping layout added its widths in two orders, and about 1 in 400 rows broke differently the second time. Fixed. A test of 20,000 random rows fails on the old code and passes on the new |
| GitHub's runs of `be00088` | **iPhone and Mac: everything passed**, Apple's accessibility check included. The iPhone's pictures at the largest text size were looked at: words wrap whole. iPad: the outside tests and Apple's check passed, but the tour **failed** because the test business couldn't be set up. The setup left a retry in the queue, and on a slow computer it came due after the simulated outage and settled the order. The same failure was produced here by adding pauses, in two of five places. All five pass with the retry cleared. The fault was in the test setup, not in Gluons |
| GitHub's runs of `0fd3127` | **All three failed in the tour, and one was the app's.** Mac: a sign-in right after signing out was dropped. A check that had begun before could come back late and clear the new sign-in, without a word to the person. Fixed: a reply now counts only for the sign-in it was sent with. Looking further found a second way: a check while someone was reading their email, from Siri for example, made the emailed code stop working. Fixed too. Four new tests fail on the old code and pass on the new, one of them over 300 quick sign-ins. iPhone and iPad: the computers were too slow for the tests' limits. Setting up the business took 80 seconds, and a colour check that takes 0.02 took 15. The run before had passed with 9 seconds to spare. Tests now wait up to a minute for something to appear. The outside tests and Apple's accessibility check passed on all three |
| GitHub's runs of `b2f6979` | **Mac and iPad: everything passed**, Apple's accessibility check included, and the iPad's pictures at the largest text size were looked at. iPhone: the outside tests passed, and the tour **crashed in the test's own code**. The new waiting helper asked what is on screen away from the main thread. The local phone-size tour had skipped the quick jumps where it happened. With them on it stopped in the same place, and it passes with the fix |
| The public demo on a temporary Cloudflare address, this Mac | **The whole plugin conversation passed through the public address**, from registering and signing in to a saved launch plan, and so did the official MCP client. No real assistant has been tried with this version. It showed three faults, all fixed. Two people who opened a just-started server together could find half the connectors missing, and one got an error instead of the demo; this was in `connectors.load_all`, so it wasn't limited to the demo. An assistant waiting for news got no answer through Cloudflare. And the address was announced before it existed, which a network then remembers for a minute. The new tests for the first two fail on the old code. Six first visitors at once then each got their own business. All backend tests: 2,631 passed, 0 skipped |
| The price settled from a post, in the runs of `0fc6eb8` | **Failed.** One name on the whole post replaced the name of each button in it. The test skipped the button it couldn't find and failed later. The name is gone and the test no longer skips |
| The pictures from GitHub's iPhone and iPad, looked at one by one | **Two faults no test reported.** With two businesses, You had a large empty gap under "Business". Three pictures showed a spinner in place of the page, so the tour hadn't proved those screens. The gap's control is replaced, and the tour now fails on a page still loading |
| New local checks for the same faults in the Mac app: names, roles, presses, and one name on several buttons. Also the contrast of every text colour on every ground, in light and dark | Failed on the old code for each fault, and passed on the new |
| Backend suite, real embedded PostgreSQL as the restricted role, in parts, then the device and data-rights files | **2666 passed**, 0 failed |
| The public demo's gateway with two visitors at once | **Failed before it was ever public.** The shared HTTP client kept cookies, so one visitor's session could go out with another's request. Each request now goes out on its own, and a test holds two visitors apart |
| `test_public_demo.py` (32), `test_assistant_oauth.py`, `test_account_connections.py` and `test_mcp_tools_contract.py` | 110 passed |
| A whole plugin conversation with the official protocol client, through the gateway behind a local stand-in HTTPS address: registration, sign-in, consent, token, 82 tools, eight questions, the decision split and the saved plan | Passed. No assistant app and no tunnel took part |
| `apps/apple/scripts/test.sh`: 54 shared tests and 14 inside the Mac app | Passed |
| The tour in a Mac Catalyst copy at 393×852, 31 pictures | Passed. Not an iPhone, and it doesn't draw larger text |
| iPhone app, its tests and its outside-in tests, compiled with the iPhone SDK | Compiled |
| Playwright, whole suite, installed Chrome 159 with `IsolateSandboxedIframes` off | 113 passed, 0 failed, in 14 minutes |
| The film, every frame compared with the one before | 2,618 frames. Chrome left grey blocks in 13 of them at 4K, and those were drawn again. The last check finds only the film's own 8 cuts and fast moves. Sound measured at −14.1 LUFS with a −0.7 dBFS peak. It was measured, not listened to |
| `tsc`, `ruff check apps/api`, `scripts/check_traceability.py` | Passed. 86 requirements, 0 problems |

## Three pages, the store preview and the public demo launcher (2026-12-31)

Claude, `claude/apple-apps` (ADR-080), on one Intel Mac with the substitutes listed in the next section. **Demo data and offline simulators throughout. No assistant app, provider, tunnel, simulator or physical device was used.**

| Check | Result |
|---|---|
| GitHub's first iPhone and iPad run of the app (`d2fb028`) | **Failed, and found a crash on sign-in.** iOS draws colours off the main thread, and the app's own colours insisted on the main one. Fixed. A test on the Mac asks for them off the main thread. It crashes with the old code and passes with the new |
| Backend suite, real embedded PostgreSQL as the restricted role, in parts | **2655 passed.** Two failed in the first run: a card rule that also forbade the card's own gradients, and a guide that quoted a field like a tool name. Both fixed and passed when run again |
| `test_public_demo.py` (30, inside that total): which paths are public, whose address the limits count, new keys each time, nothing taken from the owner's shell | Passed over real sockets |
| `apps/apple/scripts/test.sh`: 50 shared tests and 11 inside the Mac app, now with the demo store and a price settled from a post | Passed |
| The same tour in a Mac Catalyst copy at 393×852, 28 pictures reviewed | Passed. Not an iPhone: Catalyst has no bottom tab bar |
| iPhone app, its tests and its outside-in tests, compiled with the iPhone SDK | Compiled |
| Playwright, whole suite, installed Chrome 159 with one Chrome feature off (`IsolateSandboxedIframes`, which crashes it) | 109 tests. 106 passed. Two still looked for the old "All updates" label, and one lost its trace file to another run. All three passed when run again |
| `tsc`, `ruff check apps/api`, `scripts/check_traceability.py` | Passed. 86 requirements, 0 problems |

## iPhone, iPad and Mac app (2026-12-31)

Claude, `claude/apple-apps`: a native app on the real API, alerts on devices, and Apple's association file (ADR-079). Run on one Intel Mac with older versions of `onnxruntime`, `cbor2`, `cryptography` and `argon2-cffi-bindings` than `requirements.lock`, because the locked ones have no Intel Mac builds, and a local shim for `cbor2`. **No simulator, no physical device, no signed build and no Apple service was used.** Apple's push service is a labelled provider double.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, in four parts, then the device and data-rights files | **2608 passed**, 0 failed |
| `apps/apple/scripts/test.sh`, shared code: 46 tests, 13 of them against the live local API | Passed |
| `apps/apple/scripts/test.sh`, inside the Mac app: every screen, 196 page jumps, and each decision pressed in the app and then checked on the server and in the ERP simulator | 9 passed, 1 skipped (store pictures, which passed on their own) |
| The same tour in a Mac Catalyst copy at 393×852, 375×667 and 1024×768 | Passed. This is not an iPhone: Catalyst has no bottom tab bar and doesn't enlarge text |
| iPhone app, its tests and its outside-in tests, compiled with the iPhone SDK, and an optimised release without its icons | Compiled. The outside-in tests have never run |
| Release archive for the Mac, Apple silicon and Intel, unsigned | Built, with no test code inside |
| Playwright, whole suite, installed Chrome 159 | 87 passed, 20 failed. All 20 are `assistant-card.spec.ts`, where Chrome itself crashes (`Check failed: has_site_`). Two of them, run on an untouched copy of `main`, crash the same way. Playwright's own browser was not installed |
| `npm run build` and `npm run lint`. The association file was read from the production build with and without an app id | Passed. 200 and 404 |
| Migration `0024` to `0025` against a fresh install, and back | Matches |
| `ruff check apps/api`, `scripts/check_traceability.py` | Passed. 86 requirements, 0 problems |
| Terraform | Files parse. `fmt` and `validate` were not run, because Terraform isn't installed here |
| `.github/workflows/apple.yml` | Valid YAML. Never run |

## Loop Returns cash-refund approval and dispositions (2026-12-12)

Claude, `claude/business-engine`: Loop Returns processing that includes a cash refund is a separate action with its own permission, verified only when Loop records the approved refund, and item dispositions are sent and read back (ADR-060). This is simulator and provider-double evidence only: no Loop shop or key was used. The web app did not change in this round, so Playwright was not rerun.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1558 passed**, 0 failed, 0 skipped |
| `test_loop_returns_connector.py` (13 new tests, offline simulator; 2 provider doubles). Coverage: <ul><li>Plain processing refuses a return with an outstanding cash refund, and a policy without the refund action denies it.</li><li>An approved refund is verified only after Loop closes the return and records exactly the approved amount; one more is a readback mismatch.</li><li>A changed refund, a partly recorded refund, a refund already recorded and an unreadable amount are refused before sending.</li><li>A refund issued before inspection lets plain processing finish, and plain processing flags any refund Loop records without approval.</li><li>Dispositions go only to the named return's line items and are read back; a lost reply is recovered by reading, not resending.</li><li>Provider double: every read sends `currency_type=shop`, the assessment body is Loop's shape, and Loop's 403 is a refusal rather than a broken key.</li></ul> | Passed |
| `test_loop_returns_connector.py`, `test_keyed_connections.py` and the provider webhook files together | 121 passed |
| `ruff check apps/api` | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

## Etsy shops through the owner's own Etsy app (2026-12-12)

Claude, `claude/business-engine`: Etsy connects through the owner's own Etsy app and Etsy's OAuth consent with PKCE (ADR-059). TikTok Shop is not built because its authorization endpoints could not be confirmed. Etsy's token, `users/me` and shop endpoints are answered by a labelled provider double (`httpx.MockTransport`) that asserts the form fields, PKCE verifier and `x-api-key` Gluons sends. These tests prove Gluons' OAuth handling, not that Etsy accepted a real app or seller. No provider account, app, cloud resource or paid action was used.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1545 passed**, 0 failed, 0 skipped |
| `test_etsy_oauth.py` (12 tests, Etsy provider double). Coverage: <ul><li>The owner's app key starts consent at Etsy's documented address with an S256 challenge that matches the verifier sent at exchange.</li><li>The shop is stored only after the user and shop checks, with the shop id as the account id. The app key and tokens stay in the vault, the verifier entry is destroyed, and the owner confirms the shop.</li><li>A replayed state is refused. A state from another browser, or one presented to Gmail's callback, is refused without contacting Etsy.</li><li>A declined consent, a missing scope, a token naming another user, a missing shop or a shop owned by someone else each store nothing, end the session and show the reason.</li><li>The access token is refreshed under a lock before it expires; a refused refresh marks the connection as needing reconnection.</li><li>Health and verify re-read the shop and flag a different one.</li><li>On Cloud Run hosts the return crosses to the web origin in a sealed ticket that a Gmail ticket key cannot open, bound to the owner's browser.</li><li>Etsy is offered only when switched on.</li><li>Starting again forgets an abandoned consent's app key.</li></ul> | 12 passed |
| `test_etsy_oauth.py`, `test_keyed_connections.py` and `test_connections.py` together | 52 passed |
| Playwright, whole suite (desktop and mobile), real API and Next dev server | 28 passed |
| `npm run lint` (tsc) and `npm run build` | Passed |
| `ruff check apps/api` | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

## Owner key connections for 14 providers (2026-12-12)

Claude, `claude/business-engine`: owners connect Paddle, Razorpay, Cal.com, Klaviyo, Ghost, CJdropshipping, Printify, Printful, Shippo, Shiprocket, Teachable, Circle, Loop Returns and beehiiv with their own key in Gluons Web (ADR-058). Every identity request is answered by a labelled provider double (`httpx.MockTransport`) built from the documented reply, which also asserts the host, path and auth header Gluons sends. These tests prove Gluons' flow, not that any provider accepted a real key. No provider account, key, cloud resource or paid action was used.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1533 passed**, 0 failed, 0 skipped. The first run had 1 failure: `test_neon_production_readiness.py` pinned the MCP provider list to the five native providers. It now checks the list against the providers a connection session accepts. |
| `test_keyed_connections.py` (28 tests, provider doubles). Coverage: <ul><li>For each of the 14 providers, the owner's key is checked by the documented identity request, stored only in the vault, kept out of the reply and the audit record, and confirmed by the owner. The environment is labelled honestly.</li><li>Paddle's scopes come from the key's own permissions; a sandbox key uses the sandbox host, and a reply naming the other environment is refused.</li><li>A refused key stores nothing, and the owner can retry in the same session.</li><li>Malformed, missing, unexpected and simulator credentials are refused before any request.</li><li>Only the owner, in Gluons Web, can submit a key.</li><li>A provider not listed in `GLUONS_KEYED_PROVIDERS` offers only its simulator.</li><li>The same account cannot be connected twice.</li><li>Printful asks for a store id when a token reaches several stores.</li><li>A CJ sandbox account is refused; a live one's openId verifies a signed CJ webhook.</li><li>A Razorpay webhook naming a merchant account is accepted on the per-account secret.</li><li>Health checks re-read the identity and ask for a new key when the account changes.</li><li>Disconnecting forgets the key and says where to revoke it.</li></ul> | 28 passed |
| Key connection and webhook files together (`test_keyed_connections.py`, `test_provider_webhooks*.py`) | 98 passed |
| Playwright, whole suite (desktop and mobile), real API and Next dev server. The discovery walk-through now opens `/connect/paddle` with no provider switched on and checks that no key is asked for | 28 passed |
| `npm run lint` (tsc) and `npm run build` | Passed |
| `ruff check apps/api` | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

## Webhooks for Printify, Shippo and Loop Returns (2026-12-12)

Claude, `claude/business-engine` at `8e778a1`: webhook contracts for Printify, Shippo and Loop Returns, and an explicit refusal for Shiprocket. Deliveries are built from each contract's sample or by hand and signed with the documented scheme. They prove Gluons' verification and handling, not that a provider sent anything. No provider account, key, cloud resource or paid action was used.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1505 passed**, 0 failed, 0 skipped |
| `test_provider_webhooks_tier2.py` (14 tests). Coverage: <ul><li>Simulated deliveries are verified, named, summarised without names, emails, addresses or label links, and deduplicated: Printify order and shipment, Shippo tracking, transaction and batch, and Loop return.</li><li>Tampered and unsigned deliveries are refused for all three providers.</li><li>Printify takes only a Gluons secret, verifies with the documented `sha256=` header and records each shop.</li><li>Shippo refuses a short secret, verifies the documented `t=…,v1=…` header, labels live events and refuses a stale timestamp.</li><li>Shippo label automation deduplicates on `request_id`.</li><li>Loop verifies the documented base64 header, deduplicates a retry by body hash, falls back to the topic and refuses another shop.</li><li>Shiprocket answers `PROVIDER_UNSUPPORTED`.</li></ul> | 14 passed (signed deliveries through the real ingress) |
| Webhook and transport files together (`test_provider_webhooks*.py`, `test_provider_transport.py`) | 160 passed |
| `ruff check apps/api` | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

## Webhooks for CJdropshipping, beehiiv, Ghost, Etsy and TikTok Shop, and the Lemon Squeezy clean-up (2026-12-11)

Claude, `claude/business-engine` at `b374f7a`: webhook contracts, the CJdropshipping scheme and the `connection` secret source (`3fc0882`), and no Lemon Squeezy recommendations in skills, archetypes or discovery messages (`b374f7a`). Deliveries are built from each contract's sample or by hand and signed with the documented scheme. They prove Gluons' verification and handling, not that a provider sent anything. No provider account, key, cloud resource or paid action was used.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1491 passed**, 0 failed, 0 skipped |
| `test_provider_webhooks_tier3.py`: issued secrets match each scheme. Simulated CJ order and stock, beehiiv subscription, Ghost post and member, Etsy order and inventory, and TikTok order deliveries are verified, named, summarised without emails or addresses, and deduplicated. All ten Ghost event names are read from the body. Tampered and unsigned deliveries are refused for all five providers. CJ is keyed by the stored openId, and a connection without it is refused. TikTok uses the shop's app keys, refuses another shop and keeps unknown types as `type_<n>`. Etsy refuses a malformed secret, uses the signed `webhook-id` and refuses another shop. beehiiv uses the signed `uid`. | 29 passed (signed deliveries through the real ingress) |
| `test_provider_transport.py`: CJdropshipping's `sign` header built from CJ's published formula verifies and matches the simulator signer; a changed body or wrong key is refused | 90 passed (all schemes) |
| `test_expert_skills.py`, `test_archetype_catalog.py`, `test_discovery_sessions.py`, `test_recommender.py` after the Lemon Squeezy removal | 95 passed |
| `ruff check apps/api` | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

The first full run had 2 failures: the transport test builds each scheme's expected signature by hand and had no CJdropshipping case yet. The case was added and the suite was rerun on a fresh cluster.

## Subscriptions, settlements, reschedules, Klaviyo profiles and the Amazon stock simulator (2026-12-11)

Claude, `claude/business-engine` at `e2aa1ca`: Paddle subscription pause, cancel and scheduled-change removal (`56889a2`), Razorpay settlement reconciliation (`25c6a1c`), Cal.com reschedule (`905b68a`), Klaviyo profile updates and email unsubscribes (`c0aceef`), and a simulator-only Amazon listing quantity connector (`e2aa1ca`). Every test uses the offline simulators; no provider account, key, AWS resource or network call was involved. The Amazon connector refuses every other environment by design.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1460 passed**, 0 failed, 0 skipped |
| `test_paddle_subscriptions.py`: scheduled pause then withdrawn, immediate pause with a resume date, scheduled cancel taking effect at billing, paused subscription cancels only immediately, refusals near billing, on top of a scheduled change and for the wrong change to remove, resume date before the pause, shadow, lost pause response read back and not resent, scopes | 9 passed (offline simulator) |
| `test_razorpay_settlements.py`: a day of payments and a refund reconciled to the paisa without approval or writes, month and quiet-day reads, a short settlement reported as `unexplained_difference`, settled figures that move between reads stop for review, shadow labels the report unverified, invalid and future periods refused | 6 passed (offline simulator) |
| `test_calcom_reschedule.py`: new booking linked to the cancelled original with attendee emails kept out of the receipt, pending stays pending, moved and cancelled bookings refused before sending, taken slot moves nothing, shadow, lost response followed to the new booking without a second move | 6 passed (offline simulator) |
| `test_klaviyo_profiles.py`: profile created then updated by email without touching consent, consent-like properties and fields refused, conflicting external id fails, lost profile response resent to the same profile, unsubscribe pending until Klaviyo's job runs and no email in any URL, already unsubscribed sends nothing, mismatched email refused, shadow | 8 passed (offline simulator) |
| `test_amazon_sp_api_connector.py`: catalog offers the simulator only, production and sandbox refused before any request, quantity-only merge keeps lead time, offer and title, quantity 0 pauses, sold-since-approval and Amazon-fulfilled listings refused, readback waits for an accepted change, other attribute edits are a mismatch, lost response found by reading, lost response during processing resends the same quantity, unchanged quantity sends nothing, shadow, simulator refuses merge outside stock and offer and answers validation previews | 13 passed (offline simulator) |
| Updated pins: Paddle and Klaviyo simulator scopes, Amazon catalog availability | passed in the suite |
| Ruff (`apps/api`) | All checks passed |
| `scripts/check_traceability.py` | 86 requirements, 0 problems |

## CJdropshipping and Tier 3 connectors: CJdropshipping, beehiiv, Ghost, Etsy and TikTok Shop (2026-12-11)

Claude, `claude/business-engine` at `95d2376`: CJdropshipping order and balance payment (`def9155`), Etsy and TikTok Shop quantity-only stock updates (`e9aba1c`), beehiiv and Ghost draft and publish (`95d2376`). Every connector test uses the offline simulators; tests that check the request Gluons would send to a production host use labelled provider doubles. No provider account, key or network call was involved. TikTok Shop's signing rule and shapes come from a third-party spec, so its simulator proves Gluons follows that description, not TikTok's.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1418 passed**, 0 failed, 0 skipped |
| `test_cjdropshipping_connector.py`: unpaid order then balance payment read back, shadow reads stock and freight only, short stock and unquoted carrier refused before sending, lost create found by order number, payment refused above the approval, above the balance and in another currency, lost payment not repeated, simulator key refused on production, API key exchanged for a step-only token (provider double), auth code inside a 200 reply | 10 passed (offline simulator) |
| `test_beehiiv_connector.py`: draft saved unsent then published under its own approval, shadow, changed title and already published refused, scheduled publish read back, readback waits while beehiiv builds the post, lost create adopts the one matching draft and stops when two match, plan below Pro refused, Bearer key (provider double) | 10 passed (offline simulator) |
| `test_ghost_connector.py`: draft with a hidden marker tag published without email, approved email to the named newsletter and segment, email and newsletter named together, shadow, changed title and published post refused, stale `updated_at` refused by Ghost, lost create found by marker, lost publish not resent, signed admin JWT for the stored site (provider double), site URL must be plain https | 11 passed (offline simulator) |
| `test_etsy_connector.py`: one variation's quantity changed with prices, SKUs and property lists sent back, shadow, stale quantity and unclear target refused, listing-wide quantity set for every variation, other change found on readback is a mismatch, lost write not resent, simulator key refused on production, key pair and decimal price without read-only ids (provider double) | 9 passed (offline simulator) |
| `test_tiktok_shop_connector.py`: one warehouse changed with other stock resent, single and split warehouses, shadow, stale quantity and frozen product refused, per-SKU errors in a code-0 reply read back before resending, lost update not resent, simulator key refused on production, signature vector, exact signed bytes and query (provider double) | 10 passed (offline simulator) |
| Ruff, traceability (86 requirements) | Clean, 0 problems |
| Alembic | No new migration; single head `0023_provider_webhooks` |

## Tier 2 connectors: Printful, Printify, Shippo, Shiprocket, Loop Returns, Teachable and Circle (2026-12-11)

Claude, `claude/business-engine` at `564e682`: Printful and Printify order connectors (`6079097`), Shippo label and Shiprocket courier connectors (`889322e`), Loop Returns process and close (`741a724`), Teachable enrolment and Circle space membership (`564e682`). Every connector test uses the offline simulators; tests that check the request Gluons would send to a production host use labelled provider doubles. No provider account, key or network call was involved.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1368 passed**, 0 failed, 0 skipped |
| `test_printful_connector.py`: uncharged draft read back and not duplicated, shadow, lost draft found by external id, submission refused above the approved total and sent once, lost submission not resent, edited order fails readback, simulator token refused on production, account-token store header (provider double), no sandbox host, simulator external-id and draft rules | 11 passed (offline simulator) |
| `test_printify_connector.py`: order placed once without customer notification, shadow, lost order found by external id, cost above approval fails readback, send to production checks cost and status and is sent once, lost send not resent, payment failure fails readback, simulator token refused on production, reused external id (409, 8503) and default user agent refused | 10 passed (offline simulator) |
| `test_shippo_connector.py`: shipment rates with nothing bought, shadow, label above the approved amount or in another currency refused before sending, label bought once with the signed URL kept out of the receipt, lost label found by marker, queued label read again not bought again, live token refused on a test connection, pinned version and token scheme (provider double), rate sold once | 10 passed (offline simulator) |
| `test_shiprocket_connector.py`: order created once without a courier, shadow, lost order found by channel order id, part-rupee price refused, courier quote checked and AWB assigned once, lost assignment recovered from the order, simulator credential refused on production, login exchange with the token used only for that step (provider double), order id never reused and unknown pickup location refused | 10 passed (offline simulator) |
| `test_loop_returns_connector.py`: queued processing read back once the return closes, shadow, changed total and flagged return refused, refusal inside a 200 reply fails, lost response waits for the close instead of resending, close read back without fulfilment, simulator key refused on production, pinned version and `X-Authorization` (provider double), unpinned version refused | 10 passed (offline simulator) |
| `test_teachable_connector.py`: new student created once and enrolled, existing student reused, shadow, already enrolled refused, lost enrolment and lost new-student responses settled without resending, unenrolment checked and read back, simulator key refused on production, `apiKey` header (provider double) | 10 passed (offline simulator) |
| `test_circle_connector.py`: member added once and read back with no email in the object id, invitation for someone outside the community, lost add and lost removal settled by reading the membership, removal keeps community membership, reactivated membership fails readback, simulator token refused on production, Bearer token on the Admin API (provider double) | 9 passed (offline simulator) |
| Ruff, traceability (86 requirements) | Clean, 0 problems |
| Alembic | No new migration; single head `0023_provider_webhooks` |

Problems found and fixed during this round: Printful returns both variant ids on every order item, so readback first compared the wrong one and now matches on whichever id the order named; Teachable's catalog entry said OAuth, but its school API takes an API key, so the entry now says `api_key`; a repeated identical removal request is stopped by the gateway as an already-used approval, which the Circle test now avoids by changing the reference. Not yet proven: any real provider account; Printful's handling of a reused external id; the initial status of a Printify API order and when it is charged; Shiprocket's login token field, order show and assign-AWB responses, and when its wallet is charged; whether Loop's process issues refunds or what a second process call does while one is queued; Teachable's replies for an already enrolled or not enrolled student; and Circle's auth scheme (`Bearer` or `Token`). The Playwright suite was not rerun; no web code changed.

## Paddle, Razorpay, Cal.com and Klaviyo connectors (2026-12-11)

Claude, `claude/business-engine` at `f046f03`: Paddle and Razorpay payment connectors (`a68cc2f`), Cal.com booking and Klaviyo draft campaign connectors (`386ef7e`), and Lemon Squeezy no longer recommended (`f046f03`). Every connector test uses the offline simulators; no provider account, key or network call was involved.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1298 passed**, 0 failed, 0 skipped |
| `test_paddle_connector.py`: approval, readback without a payment claim, shadow with zero writes, changed price refused before sending, lost checkout and refund responses recovered by marker, cancelled transaction fails readback, refunds awaiting Paddle review, full and partial refunds, wrong-environment key refused before any request, version header required | 11 passed (offline simulator only) |
| `test_razorpay_connector.py`: link without Razorpay notifications or partial payments, shadow, lost link and refund responses recovered by reference and receipt, expired link fails readback, capture and refundable-amount checks, live key on a test connection refused, reused reference and changed refund body refused | 10 passed (offline simulator only) |
| `test_calcom_connector.py`: booking approval and readback, shadow reads the event type, host-confirmation bookings reported as pending, past slot refused, lost response recovered without the attendee's email in any URL, moved booking fails readback, cancellation read back and not repeated, live key and OAuth token refused on a test connection, per-endpoint API versions | 11 passed (offline simulator only) |
| `test_klaviyo_connector.py`: draft with no message, shadow, unknown audience rejected, lost response recovered by name marker, scheduled message fails readback, simulator credential refused on a production connection | 7 passed (offline simulator only) |
| Discovery, catalog, recommender, materializer, provider webhook and transport, skill catalog and setup tests after the Lemon Squeezy change | 295 passed |
| Ruff, traceability (86 requirements) | Clean, 0 problems |
| Alembic | No new migration; single head `0023_provider_webhooks` |
| Playwright `discovery-flow.spec.ts` | 2 passed on desktop, 2 passed on mobile |

Problems found and fixed during this round: Lemon Squeezy closed sign-ups and shuts down on March 31, 2027, so it was the primary payment recommendation for digital products and is now replaced by Paddle; a repeated identical cancellation is stopped by the gateway as an already-used approval before it reaches Cal.com, which the test now asserts; a lookup by attendee email would have put the email in a URL, so Cal.com lookups use the event type and a time window. Not yet proven: any real provider account, Klaviyo accepting a campaign with no message, the Cal.com OAuth scope names, and Paddle's checkout link when a seller has no default payment link.

## Owner pages, Stripe simulator and inventory stock reads (2026-12-11)

Claude, `claude/business-engine` at `b962ce1` (after merging `main` at `94141d4` as `9b4ba73`): discovery answer changes and the `/discover`, `/blueprint`, `/setup` and `/providers` pages (`e7f7ca5`), the Stripe connector and offline simulator (`2b55e2c`), and `inventory_reorder` 1.1.0 ERPNext stock reads (`b962ce1`).

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator, fresh cluster | **1259 passed**, 0 failed, 0 skipped |
| `test_discovery_verification.py`: answer changes, superseded and simultaneous answers, parallel and retried materialization, expiry, owner-only and cross-business refusal, resume and change from another chat over MCP | 10 passed |
| `test_stripe_connector.py`: approval, readback without a payment claim, shadow with zero writes, lost-response recovery by lookup, tampered readback, refundable-amount and policy-limit refusals, wrong-mode key refused before any request, idempotency replay and mismatch | 10 passed (offline simulator only) |
| `test_inventory_reorder.py`: 13 eval cases, shadow single read labelled unverified, supervised read confirmed by a second read, stock moving between reads stops the run, 1.0.0 drafts still run | 19 passed (labelled sandbox ERP only) |
| Ruff, traceability (86 requirements) | Clean, 0 problems |
| Alembic | No new migration; single head `0023_provider_webhooks` |
| `npm run lint` (`tsc --noEmit`) and `npm run build` in `apps/web` | Passed |
| Playwright `discovery-flow.spec.ts` | 2 passed on desktop, 2 passed on mobile |
| Playwright, whole suite (discovery, feed-race, owner-flow) | **28 passed** on desktop and mobile |

No real Stripe account, ERPNext site or assistant host was used. Simulator and sandbox-ERP results show Gluons' handling, not provider acceptance.

## Business rules and expert packages (2026-12-11)

Claude, `claude/business-engine` after `826c0d1`: 28 deterministic business rules in five domain modules, guardrails held in server-side automation config, and 13 draft-only expert packages under `packages/skills/`.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator | **1224 passed**, 0 failed, 0 skipped |
| `test_business_rules.py`: every rule's pass, review and block paths, stale, future-dated and synthetic facts, and the graph step reading guardrails from config only | 49 passed |
| `test_expert_skills.py`: 13 eval suites (68 fixture cases) through the graphs, then the same cases through the durable worker in shadow with matching outcome and reason codes and no provider receipts | Passed |
| Ruff, traceability (86 requirements) | Clean, 0 problems |

These are local, provider-free decisions over supplied facts. No provider was called and no package can act.

## Business engine integration (2026-12-10)

Claude, `claude/business-engine` at `7d3ae12`: discovery and blueprint slices, Amazon in simulation only, the shared provider adapter, signed provider webhook ingress (migration `0023`), merged with PR #77 at `0607d31`, PR #76 at `3179eae` and `main` at `e5df384`.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator | **1144 passed**, 0 failed, 0 skipped |
| PR #77 branch backend suite after the atomic membership fix | Passed, 0 failed |
| Ruff across `apps/api` | Passed |
| Traceability | 86 requirements, 0 problems |
| Alembic | Single head `0023_provider_webhooks`; the migration test installs fresh, downgrades to `0021` and upgrades again |
| `tsc --noEmit` in `apps/web` | Passed (no web files changed by this work) |
| Playwright | Not run: this round changed no web files |

Provider webhook and adapter tests are **provider-double** tests: deliveries are signed locally with each provider's documented scheme and served by the offline simulators. They prove Gluons' verification, routing, deduplication, dispatch, retention and redaction, not any provider integration. No provider account was contacted.

Problems found and fixed during this round: Klaviyo's `Klaviyo-Webhook-Id` names the subscription, so using it as the event key would have merged every delivery; Razorpay's event id and Lemon Squeezy's event name headers are unsigned, so events are keyed only on signed content; refusing a changed redelivery would have made providers retry for days, so it is acknowledged as a duplicate; SQL errors carried bound parameters (webhook payloads) into tracebacks, so engines now hide them; owner-written and blueprint provider triggers used different validation. Known gap: Shopify checkout events still arrive on the Shopify route, which does not yet hand them to `provider_event` automations (ADR-046).

## Backend production-readiness audit (2026-12-10)

Claude, uncommitted work on `claude/production-readiness` based on `main` at `4c1b226`. Details: [CLAUDE_PROGRESS.md](execution/CLAUDE_PROGRESS.md).

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator | **939 passed**, 0 failed, 0 skipped |
| Playwright against the real API and PostgreSQL, desktop Chromium and Pixel 7 | **17 passed, 1 failed** (5.2 min). The failure was desktop `Feed groups updates, Live pauses work and Insights shows recorded progress`: after Refresh the Feed still showed "Your feed is quiet". The test then passed 4 of 4 repeats on desktop and passed on mobile. Recorded as an intermittent Feed race, below |
| Ruff across `apps/api` | Passed |
| Traceability | 86 requirements, 0 problems |
| `tsc --noEmit` in `apps/web` | Passed (no web files changed) |

New coverage in `test_platform_hardening.py`: UTC database sessions; tenant-bound member ids; owner-only grant of owner and approver roles and of approval limits; approval limits enforced on decisions; organization country and time zone validation; the optional owner second factor (password, email code, authenticator and passkey sessions); trusted-proxy client addresses on sign-in sessions; purging ended sign-ins; hosted boot refusing file mail; `smtp://` STARTTLS and `smtps://` implicit TLS (**provider double**, no mail server contacted); stale invitations; listing and cancelling invitations; and recovery after an expired verification link.

Problems found and fixed during this round:

- **Time zones:** database sessions read timestamps in the server's local zone, so one instant serialised as `+00:00` or `+05:30`. This failed `test_alert_simulation.py` on an IST machine. Every engine now pins `timezone=UTC`.
- **Authority:** an admin could grant, change or remove the approver role (ADR-043). Another business's membership id gave a 500 instead of 404, and an unknown role gave a 500 instead of 422. Accepting an older invitation could demote an active member, including the last owner.
- **Validation:** `timezone: null` or an unknown zone on organization update gave a 500 or was stored; lower-case countries from onboarding later failed Passport confirmation.
- **Flaky tests:** a TOTP 30-second boundary in `test_security_hardening.py`, and a load-dependent retry window in `test_business_rehearsal.py`. Both now hold under the timing that made them fail.

Environment: the first Playwright start timed out because `.pgdata/web-e2e` (36 databases, 421 MB) was recovering from an unclean shutdown on November 21 and spent over 90 seconds syncing the data directory, longer than `pg_ctl`'s 60-second start limit. The Playwright results above are from the rerun after recovery finished.

Not run: Docker image build, Terraform, any staging or provider sandbox step.

## Account connections and remaining work (2026-11-07)

All runs are from the final commit of this round.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator | **694 passed**, 0 failed, 0 skipped, 420 s |
| Playwright against the real API and PostgreSQL, desktop Chromium and Pixel 7 | **2 passed**, 72 s |
| `next build` and `tsc --noEmit` | Passed |
| Ruff across `apps/api` | Passed |
| Traceability | 83 requirements, 0 problems: 13 done, 58 partial, 12 blocked, 0 not started |
| `terraform validate` with provider locks for dev, staging and prod | Passed |

New coverage, all against labelled provider doubles:

- **Shopify-initiated installs:** signature, timestamp and browser binding; a single-use claim; one store per business; no token minted on reopen; expiry and purge.
- **Shopify webhooks:** uninstall, the three privacy topics with replay-proof body shapes, and app-level order routing.
- **Refresh and health:** Shopify refresh classification, and the health check for Gmail, Shopify and WhatsApp.
- **Redirects:** provider failures land back in Gluons Web instead of a raw JSON page.
- **Per-address limits:** a spoofed `X-Forwarded-For` entry is ignored.
- **Deletion purge:** grace period, erasure, kept history and an intact audit chain.

Problems found and fixed during this round:

- **Security:** the install flow did not bind OAuth to the browser that opened the app, so a lured owner could finish someone else's install. Fixed, with a test.
- **Test isolation:** Shopify tests reused one shop domain across businesses, which the new one-store-one-business rule correctly refuses. Each test now has its own store.
- **Test selector:** a new browser assertion matched Next.js's route announcer as well as the notice. It now targets the notice text.

Docker Desktop did not start unattended, so no image was built and no real ERPNext test ran.

## Integrated build (2026-11-02)

All runs are from one commit after merging the agent branches with the GPT checkpoint.

| Check | Result |
|---|---|
| Backend suite, real embedded PostgreSQL as the restricted role, real HTTP ERP simulator | **674 passed**, 0 failed, 0 skipped, 488 s |
| Playwright against the real API and PostgreSQL, desktop Chromium and Pixel 7 | **2 passed**, 72 s |
| `next build` and `tsc --noEmit` | Passed |
| Ruff across `apps/api` | Passed |
| Traceability | 83 requirements, 0 problems: 10 done, 63 partial, 10 blocked, 0 not started |
| `terraform fmt -check` and `validate` for dev, staging and prod | Passed offline |
| `docker compose config --quiet` | Passed. No image was built. |

The browser tests now also cover the orders and messages panels, a real paged data download and the assistant over `/v1/chat`.

Before merging, GPT's tree passed 382 tests alone. The first merged run had 2 failures, and later runs found more. None were hidden or skipped:

- **Real defect:** the gas hazard pattern missed the plain phrase "smell gas". Fixed.
- **Real defect:** owner consent to an assist session accepted a principal with no browser session. It now requires one.
- **Stale expectations:** tests that assumed a representative could create automations, and tests that called consent without a session, were updated to the stricter rules.
- **Test isolation:** WhatsApp signup tests shared one phone number, which links globally. Each now has its own.
- **Missing settings:** two new settings were absent from `.env.example`, caught by `test_every_setting_is_documented`.

A shared test cluster left dirty by an earlier interrupted run failed to start in time, so runs used fresh clusters through `GLUONS_TEST_CLUSTER`.

Provider tests use labelled doubles. No real Gmail, Meta, ElevenLabs, ERPNext, Shopify, payment or model provider has been exercised.

## Continuation checkpoint (2026-11-02)

- Integrated backend suite: **269 passed**, exit 0. Real embedded PostgreSQL,
  restricted tenant role and independent HTTP ERP simulator. Includes identity,
  policy, concurrency, restart recovery, OAuth/MCP, catalog, launch and model tests.
- Added Gmail HTTP adapter contracts: **2 passed**, exit 0. These pure provider-double
  tests require no database. They prove guarded writes, independent Sent readback,
  recipient mismatch rejection and no blind resend after ambiguous lookup.
- **271 backend tests collected** after adding those two contracts.
- Next.js production compilation, TypeScript and standalone output: passed.
- Playwright against isolated real API/PostgreSQL: **2 passed** (desktop Chromium
  and Pixel 7 mobile), 46.5 seconds. Real registration/file-mail verification,
  organization creation, skill discovery, shadow trial, pause/resume/cancel,
  knowledge, budget, connection configuration status and audit flows. No mocked UI.
- Ruff across `apps/api`: passed.
- Traceability: **83 requirements, 0 validation problems**. Partial status is retained
  where full blueprint functionality or provider evidence is missing.
- `docker compose config --quiet`: passed. Containers were not built/run.
- Terraform **1.14.0**, checksum verified against HashiCorp's release manifest;
  Google provider **7.46.2**, signed and locked: `fmt`, `init -backend=false`,
  and `validate` passed. No plan/apply or cloud deployment performed.

Initial continuation runs found an expired-approval gate bug and same-key
receipt/audit lock inversion; both were fixed and covered by the passing backend
suite. Two inherited tests were repaired: the persistent-outage test now injects
its single-use failure before each execution path, and maker-checker uses an
approver role so it reaches that check instead of failing earlier on permissions.

The desktop sandbox denies loopback for PostgreSQL and Terraform's local provider
plugin. Database/browser/schema tests were run with local process/network access.
A redundant later PostgreSQL startup collided in the shared test cluster; the
two pure Gmail adapter tests were isolated from that unnecessary database fixture
and passed. No failed database startup is counted as an integration pass.

No real Gmail, Meta, ElevenLabs, ERPNext, Shopify, payment or model-provider sandbox
verification is claimed. Model/Google HTTP doubles validate Gluons contracts only.

## Baseline before any implementation (2026-11-02)
Blueprint package, Python 3.13.3 on Windows:

- `pytest` in `gluons_blueprint/`: 10 passed, 1 failed. The failure is `test_permission_spec_has_all_four_layers`, caused by the test reading a UTF-8 file with the Windows default encoding, not by the specification.
- `validate_pack.py`: passed (31 skills, 31 x 6 scenario manifests).
- `scripts/audit_repo_registry.py`: passed (24 candidates, 31 mappings; no upstream code audited).
- The reference API and demo were simulations with no real authentication, persistence or integrations.
