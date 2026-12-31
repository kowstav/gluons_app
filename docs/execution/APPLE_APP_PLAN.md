# iPhone, iPad and Mac app: plan and state

Written December 31, 2026. ADR-079 holds the decisions and [the runbook](../runbooks/apple_apps.md) holds the steps.

**The outcome:** an owner can sign in on an iPhone, iPad or Mac, hear that something waits, decide it with the facts in view,
see whether it really happened, and stop everything. Apple accepts the app, and nothing in it weakens a rule in `CLAUDE.md`.

## What was missing, and where it stands

"Mac" means the check ran on a Mac in this work. "GitHub" means the check is written and waits for its first run there.
"Person" means only someone with the account or the device can do it.

| # | Needed for a real release | State | Proof |
|---|---|---|---|
| 1 | A native app with every owner screen | Built | Mac: every screen, 196 jumps between pages, light and dark |
| 2 | Sign-in by code, password, authenticator and passkey, with the session in the keychain | Built | Mac, except the passkey. A passkey needs a signed build: Person |
| 3 | Approve, deny, correct an order, check an unclear write, pause, stop everything | Built | Mac: each control pressed in the app, then checked on the server and in the ERP simulator |
| 4 | Alerts on devices, beside the email | Built, off by default | Provider double and file transport. Apple's own service: Person |
| 5 | Links from email open the app | Built | The address file is checked over HTTP. Opening the app: Person |
| 6 | Lock with Face ID, Touch ID or the passcode | Built | Unit checks. The sensor itself: Person |
| 7 | Account deletion and data export in the app, as Apple requires | Built | Mac, against the API |
| 8 | Clear behaviour with no connection | Built | Mac |
| 9 | Accessible: VoiceOver names, keyboard, large text, contrast | Built | Names and narrow layouts on Mac. Apple's audit: GitHub. Largest text on a real phone screen: GitHub |
| 10 | iPhone and iPad layouts | Built | A Mac Catalyst copy at phone and tablet sizes. A simulator: GitHub. A device: Person |
| 11 | Privacy manifest, encryption answer, store text, review notes | Written | `scripts/check_store_text.py` |
| 12 | Store pictures | Mac set made | iPhone and iPad sets: GitHub, on request |
| 13 | Signed, notarized and uploaded builds | Script written | Unsigned Mac archive on Mac. Unsigned iPhone archive: GitHub. Signing and upload: Person |
| 14 | Checks on every change | Workflow written | GitHub |
| 15 | Privacy policy, help page, reviewer's account | Not started | Person |

## What is left, in order

1. **Push the branch and get `Apple app` green on GitHub.** This is the first time the app runs on an iPhone simulator, and
   the first run of the outside-in tests and Apple's accessibility audit. Expect to fix something.
2. **The account holder** joins the Apple Developer Program and does the one-time setup in the runbook.
3. **Staging:** apply migration `0025`, `apple_app_ids` and the APNs settings in an approved window. Terraform for this was
   written without Terraform at hand, so `terraform validate` in CI is its first check.
4. **TestFlight, then the run below** on one iPhone and one Mac.
5. **Publish** the privacy policy and help page, prepare the reviewer's account, take the iPhone and iPad pictures, submit.

## The run on real devices

Use test data on staging. Record the date, device, system version and build number. Nobody has done this yet.

| # | Do this | It passes when |
|---|---|---|
| 1 | Install from TestFlight on the iPhone and sign in with an emailed code | You land on your business |
| 2 | Account security: add a passkey, sign out, sign in with it | You are in without a code |
| 3 | Turn on the lock, leave the app, come back | It asks for your face or finger and shows nothing of the business before that, also in the app switcher |
| 4 | Turn on alerts, lock the phone, send a test order | One alert arrives, with the business's name and no customer text |
| 5 | Open the alert | The app opens on that exact request |
| 6 | Deny it, then send and approve another | Only the approved one exists at the provider, and its receipt says Confirmed |
| 7 | Open an approval link from an email | The app opens on it, not Safari |
| 8 | Airplane mode, then open the app | It says there is no connection and shows how old the figures are. Approving says you're offline, and nothing is decided, also after the connection returns |
| 9 | On the Mac, end the phone's sign-in | The phone asks to sign in on its next request, and gets no more alerts |
| 10 | Stop everything on the phone | The Mac shows the banner too. Releasing it works from either |
| 11 | Largest accessibility text size, then VoiceOver | Every request can be read and decided |
| 12 | Close a test account from inside the app | Its address no longer signs in to the old account |

## Known limits

- The app doesn't sign permissions, set budgets or connect services. It opens the web for those.
- English only.
- No widget, Apple Watch app or Live Activity.
- Gluons Web counts a request and the post about it as two things that need you. The app counts them once.
