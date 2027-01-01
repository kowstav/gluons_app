# The iPhone, iPad and Mac app

One native app in `apps/apple/` serves all three. It uses the same API, sign-in, permissions and approvals as Gluons Web, and
opens the web for setting up automations, connecting services and signing permissions. ADR-079 says why it is built this way.
What is proven and what isn't is in the [plan](../execution/APPLE_APP_PLAN.md).

## Run it on your Mac

You need Xcode 26.5 and the API from the README. No Apple account is needed for the Mac app or a simulator.

```bash
.venv/bin/python apps/apple/scripts/test_server.py --demo
open apps/apple/Gluons.xcodeproj
```

Choose **My Mac** or a simulator in Xcode and press Run. A debug build talks to `http://localhost:8000`. The screen offers the
labelled demo business. Links, passkeys and alerts need an Apple team, so a build without one leaves them out and says so.

## Test it

```bash
apps/apple/scripts/test.sh                       # shared code, then every screen inside the Mac app
apps/apple/scripts/test.sh --ui                  # also uses the Mac app from outside, with Apple's accessibility audit
apps/apple/scripts/test.sh --iphone "iPhone 17"  # the same screens and outside-in tests on a simulator, or name an iPad
```

Every test uses the real API, a throwaway PostgreSQL and the ERP simulator. `--ui` makes macOS ask for your password once,
to let Xcode control other apps. GitHub runs all of it in `.github/workflows/apple.yml`.

**On an Intel Mac** the versions in `requirements.lock` don't install, because `onnxruntime` and others stopped publishing
Intel Mac builds. Apple silicon and Linux are not affected. Tests ran on an Intel Mac with older versions of
`onnxruntime` (<1.24), `cbor2` (<6), `cryptography` (<49) and `argon2-cffi-bindings` (<26), so results from there are not
results for the locked versions.

## Set it up once

Do these in order. Steps 1 to 4 need the account holder.

1. **Join the Apple Developer Program** as a company if the store should show the company's name. Note the ten-character
   team ID.
2. **Register the app identifier**, such as `com.yourcompany.gluons`, for iOS and macOS, with Associated Domains and Push
   Notifications. It can't change after the first release.
3. **Create an APNs key** under Keys, limited to Push Notifications. Download the `.p8` file once and keep it out of the
   repository.
4. **Create the app in App Store Connect** with that identifier and both platforms.
5. **Copy** `apps/apple/Config/Local.xcconfig.example` to `Local-Release.xcconfig` and fill it in. Git ignores the copy.
   A release refuses to build without https addresses, a team and a privacy policy.
6. **Publish the privacy policy and help pages.** Both links appear inside the app. `apps/apple/store/privacy_answers.md`
   lists what the policy has to cover.

### Tell the servers about the app

| Where | Setting | Value |
|---|---|---|
| Gluons Web | `GLUONS_APPLE_APP_IDS` (Terraform `apple_app_ids`) | `TEAMID.com.yourcompany.gluons` |
| API | `GLUONS_PASSKEY_ORIGIN` | The address of Gluons Web, if passkeys aren't on already |
| API and worker (Terraform `plain_env`) | `GLUONS_PUSH_TRANSPORT` | `apns` |
| | `GLUONS_APPLE_TEAM_ID`, `GLUONS_APPLE_BUNDLE_ID`, `GLUONS_APNS_KEY_ID` | From steps 1 to 3 |
| Secret Manager, worker only | `gluons-apns-private-key` | The text of the `.p8` file. Then add `apns-private-key` to `populated_secrets` |

Migration `0025` adds the table of devices. Applying any of this to a cloud project needs the owner's approval, as always.

Then check what Apple will read. It must answer 200 with JSON, without a redirect:

```bash
curl -si https://app.example.com/.well-known/apple-app-site-association
```

Apple keeps its own copy of that file and can take a day to notice a change. Set it before you install a build.

## Release

```bash
apps/apple/scripts/release.sh check              # both releases compile, and the store text fits
apps/apple/scripts/release.sh iphone --upload    # iPhone and iPad, to App Store Connect
apps/apple/scripts/release.sh mac --upload       # Mac, to App Store Connect
apps/apple/scripts/release.sh mac-direct         # a notarized disk image for your own site
```

Leave out `--upload` to look at the signed app first. Signing uses the Apple account in Xcode, or an App Store Connect key
named by `GLUONS_ASC_KEY_PATH`, `GLUONS_ASC_KEY_ID` and `GLUONS_ASC_ISSUER_ID`. Change `MARKETING_VERSION` in
`Config/Base.xcconfig` for a new version. The build number is the time, so it always rises.

An uploaded build reaches nobody until you add it to TestFlight or submit it. **Start with TestFlight, and finish the
physical-device run in the plan before you submit.**

### The store page

`apps/apple/store/` holds the text, the notes for Apple's reviewer and the privacy answers. `release.sh` stops when a field is
too long, or when the privacy answers and the app's privacy manifest differ. Take the pictures again when the screens change:

```bash
apps/apple/scripts/test.sh --pictures
apps/apple/scripts/test.sh --pictures --iphone "iPhone 17 Pro Max"
apps/apple/scripts/test.sh --pictures --iphone "iPad Pro 13-inch (M5)"
```

Without those simulators, run **Apple app** by hand on GitHub and download its pictures.

### The reviewer's account

Apple rejects an app its reviewer can't sign in to, and the reviewer can't receive your email codes. A hosted server refuses
the one-tap demo, so make an account for them:

1. Create a business with a fictional name, connect only practice simulators, and never use it for real work.
2. Add an account with a password and no second step. If `GLUONS_MFA_REQUIRED_FOR_OWNERS` is on, an owner without a second
   step is refused, so give this account the **Approver** role. It can approve and deny, but can't pause work.
3. Put the address and password in App Store Connect under App Review Information, never in this repository.
4. **Keep an order waiting.** A request expires after 24 hours, so send a new practice order each day until the review ends.
5. Change the password when the review is over.

## When something goes wrong

| You see | Look at |
|---|---|
| A link opens Safari instead of the app | The address file above, the team ID in it, then delete and reinstall the app |
| Passkeys say they aren't available | The same file, and `GLUONS_PASSKEY_ORIGIN` equal to the web address |
| No alerts on any device | The worker's log for `alerts not pushed`, which gives Apple's reason. `InvalidProviderToken` means the key, key ID or team ID is wrong. `DeviceTokenNotForTopic` means the bundle ID is wrong |
| No alerts on one device | You, then Alerts, on that device. A device Apple reports as gone is removed until the app opens again |

Emails keep going out whatever happens to alerts, so a failed alert never hides a decision.

**A lost APNs key:** make a new one, add it as a new version of `gluons-apns-private-key`, change `GLUONS_APNS_KEY_ID`,
deploy, then revoke the old key. Nobody has to sign in again.
**A lost device:** the owner ends its sign-in under Account security on any other device. Its alerts stop at the same moment.
