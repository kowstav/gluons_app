# Buying, contact and tracking contract

Plan items P1-08, P2-04, P2-06, PV-05, PV-06 and PV-09.

## Buying from a supplier

- The owner approves one exact purchase: supplier, lines, prices and shipping.
- A person records what arrived and what was billed, naming each document. Gluons compares the three.
- Any difference stops the whole payment and is named: more billed than arrived, another price, another currency, higher shipping, added tax, a wrong sum, or goods nobody ordered.
- A supplier's invoice number counts once, on any purchase.
- `payable_minor` says what the owner may pay. Gluons pays nothing, and no payout provider is part of this release.

Routes: `POST /v1/commerce/purchases`, `GET /v1/commerce/purchases/{id}`, `.../deliveries`, `.../invoices`.

## People who asked not to be contacted

- One list per business. Gmail messages, supplier inquiries and WhatsApp messages check it right before they send, whatever was approved.
- Before beehiiv or Ghost emails a post, Gluons checks that nobody on the list is still in that audience. If someone is, nothing goes out until the owner removes them there.
- Anyone who works in the business can record an opt-out. Only the owner can lift one, in Gluons Web, with a note of how the person gave permission. Channels stay off until the person opts in again.
- Klaviyo campaigns are drafts only. Klaviyo keeps its own consent, and Gluons never records consent there.

Routes: `POST /v1/contacts/opt-outs` and `/v1/contacts/opt-outs/lift`.

## Parcels in India

Shiprocket documents no webhook Gluons could verify. After a courier is assigned through `POST /v1/shipping/couriers`, Gluons looks every six hours for at most 30 days. It stops at delivery, at a return or loss, and when access ends, and tells the owner about the last two. The reply shape is unconfirmed, so only exact known words count.

## Systems of record

`connectors/business_records.py` is the one contract for an ERP, CRM or point of sale. `tests/business_records.py` holds the behaviour each must show. ERPNext is the only one, and others wait for a customer's choice.

## Printful and Amazon

- A Printful token that reaches several stores never picks one. The owner sees the list and enters one id.
- `connectors/amazon_sp_api.py` holds the one Amazon simulator. Pull request #79 brings a second one inside a test. When #79 is updated, its events should run against this one. Amazon stays simulator only in this release.

Evidence today is **simulator and local sandbox** only.
