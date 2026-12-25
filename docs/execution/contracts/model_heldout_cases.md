# Held-out model cases

A model may only be used for a purpose after it has passed private cases for that purpose. Order reading uses no model. Today one purpose exists: `native_chat_intent`, which picks what an owner meant when the fixed rules cannot tell.

## The file
One JSON file, kept outside this public repository. `docs/execution/fixtures/heldout.example.json` shows the shape. An example can never record a result.

| Field | Meaning |
|---|---|
| `format` | `gluons-heldout/1` |
| `purpose` | The exact purpose the product uses |
| `labelled_by_role`, `labelled_on` | Which kind of person decided the right answers, and when. A role, not a name |
| `minimum_score` | At least 0.8, set before the run |
| `cases[].input`, `cases[].expect` | The text, and the fields that must be exactly right |
| `cases[].kind` | `ordinary`, `ambiguous` or `hard_negative` |
| `cases[].critical` | One miss fails the whole run |

A real file needs at least 30 cases, 10 hard negatives and one critical hard negative. Use invented or cleaned text, never a customer's message without their agreement: every case is sent to the model provider.

## The run
```
python -m gluons.heldout --suite /private/intent.json --business org_x --provider NAME --model NAME
```
This shows the most the run can cost and calls nothing. Adding `--budget-usd 1.50 --yes` makes the paid calls. It refuses when:

- no key is configured, or the business does not allow that provider
- the model has no registered price with a source
- the most it could cost is over the limit given, or over the business's own monthly budget
- the file sits inside the repository

Every case is sent once, with the same words, shape and limit the product uses. Each call is recorded as spending. If the provider fails part way, nothing is recorded as a result. A later failure replaces an earlier pass, and routing stops at once. The result keeps how many times the same file was used before, because repeated use wears it out.

## Not done yet
No model has been run. That needs a key, the provider's data terms and a spending limit, all from the founder, and cases labelled by someone who knows the business.
