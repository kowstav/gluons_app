import { expect, Page, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { enterEmailCode, fitsTheScreen, newOwner } from "./support";

async function downloaded(page: Page, button: string) {
  const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: button, exact: true }).click()]);
  return { name: file.suggestedFilename(), content: JSON.parse(await readFile(await file.path(), "utf8")) };
}

test("an owner downloads everything, closes the business, then closes their account", async ({ page }, testInfo) => {
  const email = await newOwner(page, "Fictional Data Studio", "data");

  await page.goto("/data");
  const all = await downloaded(page, "Download everything");
  expect(all.name).toBe("gluons-business.json");
  expect(all.content.datasets.organization[0].name).toBe("Fictional Data Studio");
  expect(Object.keys(all.content.datasets)).toEqual(expect.arrayContaining(["invitations", "automation_policies", "orders", "audit"]));
  expect(all.content.not_included.map((item: { name: string }) => item.name)).toContain("vault_secrets");
  await expect(page.getByRole("status")).toContainText("Saved in one file.");
  await page.getByText("What is not included, and why", { exact: true }).click();
  await expect(page.getByText("Encrypted provider credentials.")).toBeVisible();
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("data.png"), fullPage: true });

  // The only owner cannot walk away and leave a business nobody controls.
  await page.goto("/security");
  const copy = await downloaded(page, "Download my details");
  expect(copy.content.profile.email).toBe(email);
  expect(copy.content.businesses[0]).toMatchObject({ name: "Fictional Data Studio", role: "owner", left_at: null });
  await page.getByRole("button", { name: "Close my account", exact: true }).click();
  await expect(page.getByText("You are the only owner of")).toContainText("Fictional Data Studio");
  await page.getByRole("button", { name: "Keep my account" }).click();
  await fitsTheScreen(page);

  await page.goto("/data");
  await page.getByLabel("Type Fictional Data Studio to confirm").fill("Fictional Data Studio");
  await page.getByLabel("I have downloaded what I need").check();
  await page.getByRole("button", { name: "Close this business", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Everything has stopped");
  await page.getByText("What is kept, and why", { exact: true }).click();
  await expect(page.getByText("Immutable audit trail, kept as the record of who did what.")).toBeVisible();
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("closed.png"), fullPage: true });
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  // With no business left, the account is still theirs to close.
  await expect(page.getByRole("heading", { name: "Make room for better work." })).toBeVisible();
  await page.getByText("Your account", { exact: true }).first().click();
  await page.getByRole("button", { name: "Close my account", exact: true }).click();
  await expect(page.getByText("Your name, address, passkey and linked accounts are erased")).toBeVisible();
  await page.getByLabel(`Type ${email} to confirm`).fill("someone-else@example.com");
  await page.getByRole("button", { name: "Close my account", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "exactly" })).toBeVisible();
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("account.png"), fullPage: true });
  await page.getByLabel(`Type ${email} to confirm`).fill(email);
  await page.getByRole("button", { name: "Close my account", exact: true }).click();
  await expect(page.getByText("Your account is closed and your details are erased.")).toBeVisible();

  // The same address starts from nothing.
  await enterEmailCode(page, email, "Make room for better work.");
});

test("someone sent here by Facebook can read what happened to their request without signing in", async ({ page }) => {
  const code = "0123456789abcdef01234567";
  await page.route(`**/v1/data-deletion/${code}`, route => route.fulfill({ json: { confirmation_code: code, status: "completed", received_at: "2026-12-26T10:00:00Z" } }));
  await page.goto(`/data-deletion/${code}`);
  await expect(page.getByRole("heading", { name: "Your data deletion request" })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Done. Gluons keeps nothing under your Facebook account.");
  await expect(page.getByText(code)).toBeVisible();
  await page.goto("/data-deletion/unknown");
  await expect(page.getByRole("main").getByRole("alert")).toContainText("no request with this code");
});
