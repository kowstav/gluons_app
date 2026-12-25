import { expect, Page } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

/** Reads the newest matching letter from the real API's local outbox. */
export async function mailBody(email: string, subject: string): Promise<string> {
  const directory = path.resolve(".e2e-mail");
  let latest: { at: string; body: string } | undefined;
  for (const name of await readdir(directory)) {
    const letter = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    if (letter.to === email && letter.subject === subject && (!latest || letter.at > latest.at)) latest = letter;
  }
  if (latest) return latest.body;
  throw new Error("The real API did not deliver the sign-in email to its local outbox.");
}

export async function signInAsNewOwner(page: Page, business: string) {
  const email = `owner-${crypto.randomUUID()}@example.com`;
  await page.goto("/login");
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByRole("button", { name: "Email me a code", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email for an 8-digit code");
  const code = (await mailBody(email, "Your Gluons sign-in code")).match(/code is ([0-9]{8})/)?.[1];
  if (!code) throw new Error("The sign-in email did not contain a code");
  await page.getByLabel("Email code", { exact: true }).fill(code);
  await page.getByRole("button", { name: "Verify and sign in", exact: true }).click();
  await page.getByLabel("Business name", { exact: true }).fill(business);
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
}
