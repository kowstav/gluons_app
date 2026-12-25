# Store launch contract

What has to be true before Gluons publishes a store's products for a launch plan. Plan item P2-01.

| Step | Who | What Gluons keeps |
|---|---|---|
| Drafts | Gluons makes them, the owner approves each | A verified `shopify.product.create_draft` receipt |
| Manifest | The owner picks the drafts, the sales channel, who ships, and whether the store collects tax | `launch_manifest` evidence with one hash |
| Store check | Gluons reads the store and one paid test order | `go_live_check` evidence, pass or fail, good for 24 hours |
| Go-ahead | The owner, signed in to Gluons Web | An R3 `launch_go_live` approval for that hash |
| Publication | Gluons, one product at a time, each with its own approval | A verified `shopify.product.publish` receipt |

Rules:

- The manifest's product details come from the drafts' receipts. A caller cannot supply them.
- A new manifest, a changed plan, another store or a new confirmation of the store ends the old go-ahead.
- The test order must be marked as a test by Shopify, be paid, be placed after the manifest was fixed, hold only products from it, and have a shipping method. Its tax must fit what the owner decided.
- Gluons never activates a product by itself. The owner does that in Shopify.
- The store and the account that ships must both be real or both be for testing.
- A real store always needs all of this. A test store may publish single products until its plan has a manifest. Leaving out the plan is not a way around it.
- `store_live` becomes true only when every check is verified on a production store. On a test store or simulator the same state is `rehearsal_complete`.
- Nothing here is tax advice, an identity check, or proof that live payments settle.

Routes: `POST /v1/commerce/plans/{plan_id}/launch-manifest`, `/go-live-check` and `/go-live-approval`. The result shows in the plan's one readiness view, which the API, the assistant tools and the web share.

Losing access:

- `app/uninstalled` closes the connection and every check. After a new install the owner confirms and binds the store again, fixes the manifest again and approves again. The drafts still in the store are reused.
- `app/scopes_update` only makes Gluons ask the store what it grants. A lost permission stops the actions that need it and tells the owner.

Evidence today is **simulator** only (`tests/test_store_launch.py`, on `gluons.commerce.shopify_simulator`). A Shopify development store can prove the reads and the test order. The sandbox gate stays open until one is connected.
