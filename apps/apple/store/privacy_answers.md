# App Privacy answers

What to enter in App Store Connect under App Privacy. It must match `Gluons/PrivacyInfo.xcprivacy`, and
`scripts/check_store_text.py` fails if the two name different kinds of data.

**Do you collect data from this app?** Yes. **Is any of it used for tracking?** No. There is no advertising, analytics or
third-party code in the app.

Each kind below is linked to the person and used only for App Functionality.

| App Store Connect | In the privacy manifest | What it is here |
|---|---|---|
| Email Address | `EmailAddress` | The address the person signs in with |
| Name | `Name` | The name they gave their account |
| User ID | `UserID` | The account id |
| Device ID | `DeviceID` | Apple's alert address for the device, only after alerts are turned on. It is removed at sign-out. |
| Other User Content | `OtherUserContent` | Notes and corrections typed on an order |
| Other Financial Info | `OtherFinancialInfo` | Order amounts and spending limits of the business |

Your privacy policy must say the same, name how long you keep the data and say how to have it erased. That text is yours to
publish. A lawyer should read it.
