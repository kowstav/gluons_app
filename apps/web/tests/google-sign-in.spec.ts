import { expect, Page, test } from "@playwright/test";
import { enterEmailCode, fitsTheScreen, mailBody, newOwner } from "./support";

/** A drawn stand-in for Google's page. The real sign-in page is never contacted. */
async function standInForGoogle(page: Page, subject: string, email: string) {
  await page.route("https://accounts.google.com/**", async route => {
    const query = new URL(route.request().url()).searchParams;
    expect(query.get("scope")).toBe("openid email profile");
    const back = (extra: string) => `${query.get("redirect_uri")}?state=${query.get("state")}&${extra}`;
    await route.fulfill({ contentType: "text/html", body: `<h1>Simulated Google</h1>
      <a href="${back(`code=${encodeURIComponent(`${subject}~${email}`)}`)}">Allow</a><a href="${back("error=access_denied")}">Cancel</a>` });
  });
}

test("an owner adds Google, signs in with it and removes it", async ({ page }, testInfo) => {
  const email = await newOwner(page, "Fictional Google Shop", "google");
  const subject = crypto.randomUUID();
  await standInForGoogle(page, subject, "someone@gmail.example");
  await page.goto("/security");
  await page.getByRole("button", { name: "Add Google" }).click();
  await page.getByRole("link", { name: "Cancel" }).click();
  await expect(page.locator(".panel").getByRole("alert")).toContainText("You stopped at Google. Nothing changed.");
  await page.getByRole("button", { name: "Add Google" }).click();
  await page.getByRole("link", { name: "Allow" }).click();
  await expect(page.getByText("You can now sign in with Google.")).toBeVisible();
  await expect(page).toHaveURL(/\/security$/);
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("google.png"), fullPage: true });

  await page.context().clearCookies();
  await page.goto("/login");
  await page.getByRole("button", { name: "Continue with Google" }).click();
  await page.getByRole("link", { name: "Allow" }).click();
  await page.getByRole("button", { name: /Fictional Google Shop/ }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  await page.goto("/security");
  await page.getByRole("button", { name: "Remove Google" }).click();
  await expect(page.getByText("Google can no longer sign in to this account.")).toBeVisible();
  await page.context().clearCookies();
  await page.goto("/login");
  await page.getByRole("button", { name: "Continue with Google" }).click();
  await page.getByRole("link", { name: "Allow" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "not linked to Gluons yet" })).toBeVisible();
  await enterEmailCode(page, email, "Choose your business.");
});

test("Google sign-in from an invitation comes back to that invitation", async ({ page, browser }, testInfo) => {
  await newOwner(page, "Fictional Invite Shop");
  const guest = await browser.newContext({ baseURL: testInfo.project.use.baseURL });
  const invited = await guest.newPage();
  const colleague = await newOwner(invited, "Their Own Shop", "colleague");
  const subject = crypto.randomUUID();
  await standInForGoogle(invited, subject, colleague);
  await invited.goto("/security");
  await invited.getByRole("button", { name: "Add Google" }).click();
  await invited.getByRole("link", { name: "Allow" }).click();
  await expect(invited.getByText("You can now sign in with Google.")).toBeVisible();
  await guest.clearCookies();

  await page.goto("/security");
  await page.getByLabel("Invite by email").fill(colleague);
  await page.getByRole("button", { name: "Send invitation" }).click();
  await expect(page.getByRole("status")).toContainText("Invitation sent");
  const link = new URL((await mailBody(colleague, "Join Fictional Invite Shop on Gluons")).match(/https?:\S+/)![0]);
  await invited.goto(`${link.pathname}${link.search}`);
  await invited.getByRole("button", { name: "Continue with Google" }).click();
  await invited.getByRole("link", { name: "Allow" }).click();
  await expect(invited.getByRole("heading", { name: "Join a business" })).toBeVisible();
  await invited.getByRole("button", { name: "Accept invitation" }).click();
  await expect(invited.getByText("Fictional Invite Shop").first()).toBeVisible();
  await guest.close();
});
