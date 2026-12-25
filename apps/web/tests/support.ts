import { expect, Page } from "@playwright/test";
import { createHmac } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

/** Reads the newest message the real API wrote to its local test outbox. */
export async function mailBody(email: string, subject: string | RegExp): Promise<string> {
  const directory = path.resolve(".e2e-mail");
  let latest: { at: string; body: string } | undefined;
  for (const name of await readdir(directory)) {
    const letter = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    const matches = typeof subject === "string" ? letter.subject === subject : subject.test(letter.subject);
    if (letter.to === email && matches && (!latest || letter.at > latest.at)) latest = letter;
  }
  if (!latest) throw new Error(`No "${subject}" message reached the local outbox.`);
  return latest.body;
}

/** Signs in with an emailed code on whatever page is open, then waits for `landing`. */
export async function enterEmailCode(page: Page, email: string, landing: string) {
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByRole("button", { name: "Email me a code", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email for an 8-digit code");
  const code = (await mailBody(email, "Your Gluons sign-in code")).match(/code is ([0-9]{8})/)?.[1];
  if (!code) throw new Error("The sign-in email did not contain a code");
  await page.getByLabel("Email code", { exact: true }).fill(code);
  await page.getByRole("button", { name: "Verify and sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: landing, exact: true })).toBeVisible();
}

/** A new owner with one business, signed in on this page. */
export async function newOwner(page: Page, business: string, label = "owner") {
  const email = `${label}-${crypto.randomUUID()}@example.com`;
  await page.goto("/login");
  await enterEmailCode(page, email, "Make room for better work.");
  await page.getByLabel("Business name", { exact: true }).fill(business);
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  return email;
}

export async function fitsTheScreen(page: Page) {
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

/** The code an authenticator app would show. `ahead` moves to a later 30-second step, because codes work once. */
export function authenticatorCode(secret: string, ahead = 0): string {
  const bits = [...secret.replace(/=+$/, "")].map(letter => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(letter).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from((bits.match(/.{8}/g) || []).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000) + ahead));
  const digest = createHmac("sha1", key).update(counter).digest();
  const at = digest[19] & 15;
  return String((digest.readUInt32BE(at) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

/** Gives this page a device with a passkey, as a phone with a fingerprint reader would have. */
export async function virtualPasskey(page: Page) {
  const device = await page.context().newCDPSession(page);
  await device.send("WebAuthn.enable");
  await device.send("WebAuthn.addVirtualAuthenticator", { options: { protocol: "ctap2", transport: "internal",
    hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
}
