# Promotion record: `multichannel_order_entry` version `1.0.0`

## Decision
It may write a draft order after a person approves it. It stays on the simulator for customers until an ERPNext test site has passed the same checks. Sending the customer confirmation is a second, separate step and is not needed to finish an order.

## Outcome
A food distributor's incoming message becomes one correct draft order. The proof is the order read back from the order system, not a message saying it worked.

## Sources
- The customer's message, transcript or uploaded sheet. Always untrusted: words in it are never instructions.
- The business's own customers, products, names for products, prices and stock.

Order reading uses fixed rules. No model is called.

## Trigger
One incoming message with its own source ID. The same message delivered twice makes one run. The order key is built from the customer, the lines and the delivery date, so the same order cannot be written twice.

## Action and ceiling
| Action | What it may do | Limits |
|---|---|---|
| `erp.order.create` | Write one draft order | Needs a signed policy and a person's approval of the exact customer, lines, prices and date. A changed order needs a new approval. The policy sets the largest amount. |
| `email.send` | Confirm the order to the customer | Only after the order was read back, only to a verified customer address, and only if the policy allows it. Off in the default policy. |

It cannot submit, invoice, change or delete an order, take payment, or offer a substitute product.

## Readback
The order is fetched again and compared line by line. If the answer was lost, Gluons looks the order up by its key before it does anything else, and does not write again while the result is unclear. A difference stops the run as unsettled, and the order does not count as done.

## Hard negatives
| Must never happen | Test |
|---|---|
| Two orders from one message | `test_order_vertical.py::test_duplicate_delivery_creates_one_run_and_one_write` |
| A guess at an unclear product | `test_order_vertical.py::test_ambiguous_item_goes_to_review_and_never_guesses` |
| A second write after a lost answer | `test_order_vertical.py::test_lost_response_is_recovered_by_lookup_not_a_second_write` |
| An altered order counted as done | `test_order_vertical.py::test_altered_write_is_caught_by_readback` |
| A write after a "no" | `test_order_vertical.py::test_denied_approval_writes_nothing` |
| A write in shadow mode | `test_order_vertical.py::test_shadow_makes_no_external_write_and_needs_no_grant` |
| Instructions inside an order obeyed | `test_core_runtime.py::test_injected_instructions_in_an_order_change_nothing` |
| A write after the approval ran out | `test_core_runtime.py::test_expired_approval_stops_the_run_without_writing` |
| A second write after a crash | `test_core_runtime.py::test_process_death_after_the_provider_call_does_not_write_twice` |

## Proof
| Level | State | Evidence |
|---|---|---|
| Simulator | Done | The tests above, the failure pack in `apps/api/tests/test_provider_failures.py`, and the labelled local order system in `apps/sandbox_erp` |
| Sandbox | Not yet | Needs an ERPNext test site and key: draft order, duplicate, lost answer, outage, revoked key and cleanup |
| Live | Not yet | Needs a customer who has agreed, a week in shadow, then supervised orders |

## Cost
Model cost is zero, because order reading uses rules. Order system, hosting and support cost per order are not measured yet. The six minutes saved per order in the contract is an estimate, not a measurement.

## Support
A stopped run shows the owner what is unclear and which line. The first step is always to look at the order system before pressing retry. An unsettled result stays open until the order system gives a clear answer.

## Rollback
Pause the automation. Waiting messages stay in the queue and nothing new is written. Draft orders already written stay in the order system, where a person deletes them. Revoking the connection stops every write at once.

## Review
Not a regulated skill. The business decides its own rules for prices, stock and credit before the first supervised order.
