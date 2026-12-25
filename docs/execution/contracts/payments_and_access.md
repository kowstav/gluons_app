# Payment and access contract

What counts as paid, refunded, disputed and settled, and what may rely on it. Plan items P2-03 and P2-05.

| Fact | Holds when | Receipt |
|---|---|---|
| Payment page | The provider shows the page the owner approved | The provider's own page action |
| Paid | The provider shows the full approved amount as received for that page | `payments.capture.observe` |
| Refunded | The provider says that one refund's money went back. A request or a review is not enough. | `payments.refund.observe`, one per refund |
| Disputed | The provider shows this dispute in this state | `payments.dispute.observe`, one per dispute and state |
| Settled | The money is in the merchant's balance at the provider | `payments.settlement.observe`, Stripe only |

Rules for money:

- Every check starts from the page's receipt, so nobody can supply an amount, a currency or an account.
- Each fact is read twice before it counts. The checks change nothing, but still need the owner's signed policy.
- A dispute state Gluons does not know counts as open.
- Gluons refuses a refund while a dispute is open or lost, because the bank may already be returning the same money.
- A balance at the provider is not a bank payout. Razorpay's settlements come from `razorpay.settlement.reconcile`. Paddle shows payouts only in its own reports.
- Receipts keep a hash of the buyer's email, never the email or name.

Rules for courses, community seats and appointments:

- An offer belongs to a launch plan. Its payment and delivery accounts are both real or both for testing.
- Access opens after the capture receipt, once per payment, for the email the payment names.
- A partial refund, a refund under review and an open dispute leave access as it is.
- Access ends when all the money went back or the dispute was lost, unless the buyer has another payment for the same thing. After that the same payment never opens it again.
- A signed payment event only makes Gluons read the provider. It may then open or end access through the gateway, which still asks the owner where the policy says so. An appointment waits for the buyer's time.

Known limits: Circle adds only people who already have a Circle login, so other buyers need an invitation from the owner. Teachable refuses a second enrolment in the same course, so a double purchase shows as a failed step to refund. Cal.com cannot restore a cancelled booking.

Routes: `POST /v1/payments/pages`, `/v1/payments/pages/{page}/check`, `/v1/payments/pages/{page}/refunds`, `GET` and `POST /v1/commerce/plans/{plan}/offers`, `POST .../offers/{offer}/pages`, `.../sales/{page}/access` and `.../sales/{page}/access/end`.

Evidence today is **simulator** only (`tests/test_payment_facts.py`, `tests/test_digital_sales.py`). The dispute, refund and balance states come from each provider's public documentation, read on 2026-12-25. Each provider's sandbox gate stays open until a test account is connected.
