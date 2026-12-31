# What this release supports

What an owner can count on, and what is not there yet. **No connection has been proven with a real customer's account.**
Everything below was tested against simulators or a provider's published test cases, apart from a Gmail message that the
founder sent to themselves. The release decisions are in `packages/skills/releases.yaml`.

## Work

| Work | This release |
| --- | --- |
| Customer orders from email into ERPNext as draft sales orders | **The pilot workflow.** Acts after approval. |
| Reading stock to suggest what to reorder | Reads and suggests. Buys nothing. |
| Shipping and returns | Drafts only. Next to be promoted. |
| The other 41 skills | Drafts and checklists from what you give them. They reach no other system. |

Order emails work best in English, as text, with item codes or names from your catalog. Attachments, pictures and unclear
lines go to a person. Amounts are recorded in the currency you set for the automation. Gluons doesn't convert currencies.

## Services

The table is made from the code and a test fails if the two differ. "Real account: no" means the actions exist and are
tested, and only the practice simulator can be used.

<!-- supported:start -->
| Service | Where | Real account | Actions behind a permission | Practice simulator |
| --- | --- | --- | --- | --- |
| Gmail | Wherever the service works | Yes, once this deployment has the app's settings | `commerce.supplier.inquiry`, `email.send` | No |
| WhatsApp Business Platform | Wherever the service works | Yes, once this deployment has the app's settings | `whatsapp.message.send` | No |
| Shopify | Wherever the service works | Yes, once this deployment has the app's settings | `shopify.fulfillment.create`, `shopify.product.create_draft`, `shopify.product.publish` | Yes |
| ElevenLabs voice | Wherever the service works | Yes, once this deployment has the app's settings | None | No |
| ERPNext | Wherever the service works | Yes, once this deployment has the app's settings | `erp.order.create`, reads `erp.stock.read` | Yes |
| Stripe (Connect) | Wherever the service works | No | reads `payments.capture.observe`, reads `payments.dispute.observe`, reads `payments.refund.observe`, reads `payments.settlement.observe`, `stripe.checkout.create_session`, `stripe.refund.create` | Yes |
| Paddle (merchant of record) | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `paddle.checkout.create_transaction`, `paddle.refund.request`, `paddle.subscription.cancel`, `paddle.subscription.pause`, `paddle.subscription.remove_scheduled_change`, reads `payments.capture.observe`, reads `payments.dispute.observe`, reads `payments.refund.observe` | Yes |
| Razorpay | India | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | reads `payments.capture.observe`, reads `payments.dispute.observe`, reads `payments.refund.observe`, `razorpay.payment_link.create`, `razorpay.refund.create`, reads `razorpay.settlement.reconcile` | Yes |
| Cal.com | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `calcom.booking.cancel`, `calcom.booking.create`, `calcom.booking.reschedule` | Yes |
| Klaviyo | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `klaviyo.campaign.create_draft`, `klaviyo.profile.unsubscribe_email`, `klaviyo.profile.upsert` | Yes |
| Printful | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `printful.order.create_draft`, `printful.order.submit` | Yes |
| Printify | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `printify.order.create`, `printify.order.send_to_production` | Yes |
| CJdropshipping | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `cjdropshipping.order.create`, `cjdropshipping.order.pay` | Yes |
| Loop Returns | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `loop_returns.items.assess`, `loop_returns.return.close`, `loop_returns.return.process`, `loop_returns.return.process_with_refund` | Yes |
| Shiprocket | India | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `shiprocket.awb.assign`, `shiprocket.order.create`, reads `shiprocket.shipment.track` | Yes |
| Shippo | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | reads `shipping.delivery.observe`, reads `shipping.shipment.dispatch`, `shippo.label.purchase`, `shippo.label.refund`, `shippo.shipment.create` | Yes |
| Teachable | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `teachable.enrollment.grant`, `teachable.enrollment.revoke` | Yes |
| Circle | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `circle.space_member.add`, `circle.space_member.remove` | Yes |
| Skool (Zapier bridge) | Wherever the service works | Events only, through Zapier | None | No |
| beehiiv | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `beehiiv.post.create_draft`, `beehiiv.post.publish` | Yes |
| Ghost | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `ghost.post.create_draft`, `ghost.post.publish` | Yes |
| Etsy | Wherever the service works | Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS` | `etsy.listing.set_quantity` | Yes |
| TikTok Shop | Wherever the service works | No | `tiktok_shop.sku.set_inventory` | Yes |
| Amazon (simulation only) | Wherever the service works | No | `amazon_sp_api.listing.set_quantity` | Yes |
<!-- supported:end -->

A plan can name these tools, but Gluons can't act on them: Lemon Squeezy (closing), Resend, Twilio SMS, Slack, Telegram, Notion, Google Drive, Recharge subscriptions, Zendesk, Local courier or self-delivery.

An action in this table still needs a skill that uses it, a permission that you signed and, unless you allowed less, your
approval each time.

## Places

- **Where Gluons runs:** Google Cloud, `us-central1` in the United States. Data is stored there. A business that must keep
  its data elsewhere can't use this release.
- **Schedules:** follow the time zone you set for the business.
- **Payments and tax:** Gluons doesn't take payments for you, work out sales tax or file anything.

## Assistants and devices

| Where | State |
| --- | --- |
| ChatGPT on the web | Connected to staging by the founder on November 27, 2026 |
| ChatGPT on iPhone, Claude, Gemini | Built to the same standard. Not yet checked by a person. |
| Web app: current Chrome, Edge, Safari and Firefox | Tested automatically in Chromium, at phone and desktop sizes. Others not yet checked. |
| iPhone, iPad and Mac app | Built and tested on a Mac against the local API. Not yet signed, run on a physical iPhone or offered in the App Store. |
| Phone app from the browser's Add to Home Screen | Works in Chromium. Not yet checked on a physical phone. |

`docs/ASSISTANT_SETUP.md` says how to connect each one and what each plan allows.
