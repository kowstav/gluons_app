# Promotion record: `inventory_reorder` version `1.1.0`

## Decision
Read-only. It reads stock and prepares a suggestion. It cannot buy. That changes only with a chosen purchasing system, a purchase action and a new version.

## Outcome
A list of what to reorder, by supplier and in whole packs, for a person to check.

## Sources
The owner's item rules, and either counts they typed in or stock read from the connected order system. Stock text is untrusted.

## Trigger
A person asks, or a schedule runs. A repeat reads again and changes nothing.

## Action and ceiling
`erp.stock.read` only. It reads. There is no purchase order, supplier message or payment.

## Readback
A supervised run reads stock twice. If the two reads differ, the run stops for a person.

## Hard negatives
Stock that moved between reads stops the run. Threshold, quantity and price exceptions stay visible for a person. See `apps/api/tests/test_inventory_reorder.py`.

## Proof
| Level | State | Evidence |
|---|---|---|
| Simulator | Done | `apps/api/tests/test_inventory_reorder.py` against the labelled local order system |
| Sandbox | Not yet | Needs an ERPNext test site and key |
| Live | Not yet | Needs a customer who has agreed |

## Cost
No model is used. Other costs are not measured yet.

## Support
The suggestion shows the count, the rule and the arithmetic for each line, so a person can check it without help.

## Rollback
Pause it. It has written nothing, so there is nothing to undo.

## Review
Not a regulated skill.
