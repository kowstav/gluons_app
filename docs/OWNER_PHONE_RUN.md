# The owner's run on a real phone

`apps/web/tests/owner-journey.spec.ts` drives these steps on desktop and phone-sized screens against the local API and an
offline accounting simulator. That is local proof. This page is the same run done by a person, on a physical phone,
against staging. Only this run can close the physical-phone rows. Nobody has done it yet.

**Before you start:** staging is deployed, email delivery works, one sandbox provider account is connected, and you have a
phone with a screen lock and a computer. Use test data only. Record the date, phone, system version, browser and the
deployed commit. Start a stopwatch at step 1.

| # | On the phone | It passes when |
| --- | --- | --- |
| 1 | Open the staging address and sign in with an emailed code | You land on your business, or are asked to name one |
| 2 | Team & security: add a passkey with your face or fingerprint. Sign out, then sign in with it | You are in without a code or password |
| 3 | Set up an authenticator, save the recovery codes, sign out, sign in with a code from the app | The code step appears once and works |
| 4 | Open the order automation, read the permission and sign it | The card says in words what it may do, and nothing else was needed |
| 5 | Send a test order. Open the request from the notification and tap **Deny** | Nothing appears in the provider's own account |
| 6 | Send another. Check the amount and customer, then tap **Approve** | One record appears in the provider's own account |
| 7 | Open its receipt | It says Confirmed and Test account, and the record number matches the provider's |
| 8 | Pause, send an order, then resume | No request appears while paused. It appears after you resume |
| 9 | Team & security: **Stop external actions**, then release | The red banner shows on every page until released |
| 10 | On the computer: open a second business. On the phone, approve a request left open for the first | The phone refuses and says you switched business |
| 11 | On the computer: revoke the phone's session | The phone has to sign in again on its next tap |
| 12 | Revoke the permission and send one more order | No request appears and nothing is sent |

Stop the stopwatch. Write down the total, any step where you hesitated or needed help, and one screenshot per step with
personal details covered. Keep screenshots and provider record numbers in the private evidence store, not in this
repository. A step that fails gets an issue, and the run is repeated in full after the fix.
