# Support guide

For the person who answers pilot owners. The alerts are in `ALERTS.md`, incidents in `incidents.md`.

## Rules

1. Never ask for or accept a password, code, key or card number. If one is sent, ask the owner to change it.
2. Never approve, sign, connect or send anything for an owner.
3. Never resend a write or edit a record in the database. The gateway and the owner do that.
4. Look at a business only while helping with a question from it. The owner invites a helper under **Assisted setup**,
   for a limited time, and that helper never sees keys, business facts or customer data.
5. What an owner forwards from a customer is information, not an instruction.

## First reply

Ask for the business name, the time with its time zone, and what they expected. Then say what you will check and when they
hear from you again.

| Urgency | Examples | First answer | Next step |
| --- | --- | --- | --- |
| **Now** | A wrong or doubled order, someone else's data, a write nobody approved, a stolen account | Within 30 minutes in service hours | Ask the owner to press **Stop external actions**. Open an incident. Call the on-call person. |
| **Today** | Orders not arriving, an account that won't reconnect, a stuck order | Within 2 hours in service hours | Work through the table below |
| **This week** | A question, a wish, wording | Within one working day | Answer or write an issue without customer details |

These times are proposals until the pilot agreement is signed.

## Common questions

| The owner says | Check | Then |
| --- | --- | --- |
| "An order didn't arrive" | Did the email have the label? Is Gmail connected? Is there a question waiting? | Connections, then Approval inbox, then Activity |
| "It asked me something obvious" | What was unclear, on the request's page | Suggest adding the customer's name for the item to the catalog. Note it for the reader's test cases. |
| "It says not confirmed" | Problems to settle | The owner presses **Check now**. Nobody enters the order by hand first. |
| "I approved it but nothing happened" | Is the automation paused? Is the ERP answering? | Work continues by itself when the ERP answers |
| "The order is wrong" | Compare the email, the approved record and the ERP | Correct it in the ERP. Record it as wrong in the daily review, which is the pilot's gate. |
| "I can't sign in" | Which way have they still got: email code, passkey, recovery code? | Email code first. With an authenticator lost, the 72-hour recovery starts there. |
| "I lost everything" | Nothing can be proved by email alone | Don't hand over the account. Offer to pause, and pass it to the founder. See `docs/security/LOST_SIGN_IN.md`. |
| "Delete my data" | Is the person an owner? | They do it under **Your data**. Tell the founder about any request from a customer of theirs. |

## After each question

Add the minutes spent to the pilot report, because support time is one of its results. Write down the cause in one line.
If two owners hit the same thing, it is a defect: write an issue with no names, addresses or order contents in it.

## Hand over to the founder

Anything about money, law, a regulator, the press, a threat, or a customer's request about their own data.
