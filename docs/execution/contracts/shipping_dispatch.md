# Shipping evidence contract

How Gluons decides that a parcel shipped, and what may rely on it. Plan item P2-02.

| Fact | Source | Gluons record |
|---|---|---|
| Label | The owner approves one label for one order. Shippo confirms it is still valid. | `shippo.label.purchase` receipt with `order_id` |
| Handover | The carrier's first `TRANSIT` or `DELIVERED` scan | `shipping.shipment.dispatch` receipt |
| Movement | The carrier's latest scan | Kept inside the two receipts |
| Delivery | The carrier's latest scan is `DELIVERED` | `shipping.delivery.observe` receipt |

Rules:

- The order comes from the label the owner approved. A caller cannot supply another one through the shipping routes, and the gateway action checks it again.
- Both reads go through the Shippo connection that bought the label, in the same business and environment, under the signed policy of that automation.
- A refunded label, a returned or undeliverable parcel, a different carrier or a changed tracking number never counts.
- Scans are used once each, in the order they happened. Scans dated before the label are ignored, because carriers reuse numbers.
- `shopify.fulfillment.create` needs the dispatch receipt and reads the carrier again before it writes. It still says nothing about delivery.
- A signed Shippo `track_updated` event only makes Gluons look. It is never evidence. If the carrier does not show the update yet, the job tries again later.
- An order in several parcels has one label and one dispatch receipt per parcel, and each fulfilment names its own lines.
- `shippo.label.refund` gives an unused label back after approval, for a cancelled order or a corrected address. `credit_confirmed` stays false until Shippo says the credit is final.

Routes: `POST /v1/shipping/rates`, `/labels`, `/labels/refunds`, `/dispatches`, `/deliveries` and `GET /v1/shipping/parcels?order_id=`.

Evidence today is **simulator** only (`tests/test_shipping_dispatch.py`). Shippo's test mode can prove the reads but not a handover, because its mock carrier moves nothing. The sandbox gate stays open until a real test account exists, and a true handover needs a live label.
