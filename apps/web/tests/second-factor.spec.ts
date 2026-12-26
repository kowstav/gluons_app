import { expect, Page, test } from "@playwright/test";
import { authenticatorCode, enterEmailCode, fitsTheScreen, mailBody, newOwner, virtualPasskey } from "./support";

/** Turns the authenticator on from Account security and returns its key and recovery codes. */
async function setUpAuthenticator(page: Page) {
  const button = page.getByRole("button", { name: "Set up authenticator", exact: true });
  await expect(button).toBeEnabled();
  // Waiting for the API's own answer means a failure names its cause, not only a missing picture.
  const [enrolled] = await Promise.all([
    page.waitForResponse(response => response.url().includes("/v1/auth/mfa/enroll") && response.request().method() === "POST"),
    button.click(),
  ]);
  expect(enrolled.status(), await enrolled.text()).toBe(200);
  await expect(page.getByRole("img", { name: "QR code for your authenticator app" })).toBeVisible();
  const secret = (await page.locator(".t-key code").textContent())!;
  await page.getByLabel("Authenticator code", { exact: true }).fill(authenticatorCode(secret));
  await page.getByRole("button", { name: "Confirm authenticator" }).click();
  await expect(page.getByText("Recovery codes (shown once):")).toBeVisible();
  const codes = await page.locator(".t-codes code").allTextContents();
  expect(codes).toHaveLength(8);
  await page.getByRole("button", { name: "I saved them" }).click();
  return { secret, codes };
}

async function backToTheSecondStep(page: Page, email: string) {
  await page.context().clearCookies();
  await page.goto("/login");
  await enterEmailCode(page, email, "One more check.");
}

test("an owner sets up an authenticator, uses a recovery code, and moves to a new phone", async ({ page }, testInfo) => {
  const email = await newOwner(page, "Fictional Two Step Shop", "factor");
  await page.goto("/security");
  const first = await setUpAuthenticator(page);
  await expect(page.getByText(/8 recovery codes left/)).toBeVisible();

  await backToTheSecondStep(page, email);
  await page.getByLabel("Verification code").fill(first.codes[0]);
  await page.getByRole("button", { name: "Verify and continue" }).click();
  await page.getByRole("button", { name: /Fictional Two Step Shop/ }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  await page.goto("/security");
  await expect(page.getByText(/7 recovery codes left/)).toBeVisible();
  await page.getByRole("button", { name: "Change authenticator" }).click();
  await page.getByLabel("Code from your authenticator, or a recovery code").fill(first.codes[1]);
  await page.getByRole("button", { name: "Change authenticator" }).click();
  await expect(page.locator(".t-key code")).toBeVisible();
  const moved = (await page.locator(".t-key code").textContent())!;
  expect(moved).not.toBe(first.secret);
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("authenticator.png"), fullPage: true });
  await page.getByLabel("Authenticator code", { exact: true }).fill(authenticatorCode(moved));
  await page.getByRole("button", { name: "Confirm authenticator" }).click();
  await expect(page.getByRole("status")).toContainText("Your new authenticator is in use");
  await page.getByRole("button", { name: "I saved them" }).click();

  await page.getByRole("button", { name: "Turn off", exact: true }).click();
  await page.getByLabel("Code from your authenticator, or a recovery code").fill(first.codes[2]);
  await page.getByRole("button", { name: "Turn off", exact: true }).click();
  await expect(page.locator(".panel").getByRole("alert")).toContainText("not valid");
  await page.getByLabel("Code from your authenticator, or a recovery code").fill(authenticatorCode(moved, 1));
  await page.getByRole("button", { name: "Turn off", exact: true }).click();
  await expect(page.getByRole("button", { name: "Set up authenticator", exact: true })).toBeVisible();
});

test("a lost authenticator is removed with the owner's passkey", async ({ page }) => {
  await virtualPasskey(page);
  const email = await newOwner(page, "Fictional Passkey Rescue", "rescue");
  await page.goto("/security");
  await page.getByRole("button", { name: "Add a passkey", exact: true }).click();
  await expect(page.getByText("Passkey enrolled for sign-in and spending approvals.")).toBeVisible();
  await setUpAuthenticator(page);
  await backToTheSecondStep(page, email);
  await page.getByRole("button", { name: "I can’t use my authenticator" }).click();
  await page.getByRole("button", { name: "Remove it with my passkey" }).click();
  await page.getByRole("button", { name: /Fictional Passkey Rescue/ }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await page.goto("/security");
  await expect(page.getByRole("button", { name: "Set up authenticator", exact: true })).toBeVisible();
});

test("with only the mailbox left, recovery warns, waits, can be stopped, and then works", async ({ page, browser }, testInfo) => {
  // The test server waits 6 seconds here. Everywhere else the wait is three days.
  const email = await newOwner(page, "Fictional Mailbox Rescue", "mailbox");
  await page.goto("/security");
  await setUpAuthenticator(page);
  await backToTheSecondStep(page, email);
  const start = async () => {
    await page.getByRole("button", { name: "I can’t use my authenticator" }).click();
    await page.getByRole("button", { name: "Start account recovery" }).click();
    await expect(page.getByText("Account recovery has started.")).toBeVisible();
  };
  await start();
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("recovery.png"), fullPage: true });

  const warning = await mailBody(email, "Someone asked to remove your Gluons authenticator");
  const link = new URL(warning.match(/https?:\S+stop-recovery\S+/)![0]);
  const elsewhere = await browser.newContext({ baseURL: testInfo.project.use.baseURL });
  const mailbox = await elsewhere.newPage();
  await mailbox.goto(`${link.pathname}${link.search}`);
  await mailbox.getByRole("button", { name: "Stop it" }).click();
  await expect(mailbox.getByText("It is stopped, and your authenticator stays.")).toBeVisible();
  await elsewhere.close();

  await page.reload();
  await start();
  await page.waitForTimeout(6_500);
  await backToTheSecondStep(page, email);
  await page.getByRole("button", { name: "I can’t use my authenticator" }).click();
  await page.getByRole("button", { name: "Remove it and continue" }).click();
  await page.getByRole("button", { name: /Fictional Mailbox Rescue/ }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
});

test("a deployment that requires a second step sends the owner to set one up, not to an error", async ({ page }, testInfo) => {
  await newOwner(page, "Fictional Guarded Shop", "gate");
  // The API side of this rule has its own tests. Here only the flag the page reads is switched on.
  await page.route("**/v1/auth/session", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), owner_second_factor_required: true } });
  });
  await page.goto("/approvals");
  await expect(page.getByRole("heading", { name: "Protect Fictional Guarded Shop first." })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("gate.png"), fullPage: true });
  await setUpAuthenticator(page);
  await expect(page.getByRole("heading", { name: "Nothing waiting on you.", exact: true })).toBeVisible();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
