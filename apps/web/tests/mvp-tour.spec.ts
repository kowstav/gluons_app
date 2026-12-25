import { expect, test, Page } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import path from "node:path";

// The investor tour on a phone: chat with @gluons, split the work, connect once, build, then Live, Feed and You.
// Every card calls the real API in demo mode. Screenshots land in mvp-screens/ for the README and the video.
const SHOTS = path.resolve("mvp-screens");

async function shot(page: Page, name: string) {
  await page.waitForTimeout(650); // let the entrance animation settle
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}

async function answerUntil(page: Page, heading: string) {
  const cards = page.locator(".c-msg--gluons .c-card");
  for (let step = 0; step < 16; step++) {
    if (await page.getByRole("heading", { name: heading }).isVisible()) return;
    const before = await cards.count();
    const card = cards.last();
    const acknowledge = card.getByRole("button", { name: "I understand, continue" });
    const input = card.locator("form input");
    if (await acknowledge.isVisible()) await acknowledge.click();
    else if (await input.count()) { await input.fill("US"); await card.getByRole("button", { name: "Answer" }).click(); }
    else await card.locator(".c-chip:not([disabled])").first().click();
    await expect.poll(async () => (await cards.count()) > before || await page.getByRole("heading", { name: heading }).isVisible()).toBe(true);
  }
  await expect(page.getByRole("heading", { name: heading })).toBeVisible();
}

test("a first-time seller builds a t-shirt store from chat and runs it from three pages", async ({ page }) => {
  await mkdir(SHOTS, { recursive: true });
  await page.goto("/login");
  await page.getByRole("button", { name: "Open the Northline Tees demo" }).click();
  await expect(page.getByRole("heading", { name: "What do you want to build?" })).toBeVisible();
  await shot(page, "01-chat-start");

  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("A few quick questions", { exact: false })).toBeVisible();
  await expect(page.locator(".c-msg--gluons .c-card").first()).toBeVisible();
  await shot(page, "02-first-question");
  await answerUntil(page, "Good. Now a bit about you.");

  await page.getByRole("button", { name: "Never, this is my first time" }).click();
  await page.getByRole("button", { name: "Yes, I have them" }).click();
  await expect(page.getByRole("heading", { name: "Two more." })).toBeVisible();
  await page.getByRole("button", { name: "5 to 10 hours" }).click();
  await page.getByRole("button", { name: "Handle what you can, ask me to approve" }).click();
  await expect(page.getByRole("heading", { name: "Here’s how we split the work" }).or(page.getByRole("heading", { name: "Here's how we split the work" }))).toBeVisible();
  await expect(page.getByText("Order physical samples of each design")).toBeVisible();
  await shot(page, "03-who-decides");

  await page.getByRole("button", { name: "Sounds good" }).click();
  await page.getByRole("button", { name: "Connect all" }).click();
  const sheet = page.getByRole("dialog", { name: "Connect once" });
  await expect(sheet).toBeVisible();
  await shot(page, "04-connect-once");
  await sheet.getByRole("button", { name: "Continue with one sign-in" }).click();
  await expect(sheet.getByRole("button", { name: "Done" })).toBeVisible();
  await shot(page, "05-connected");
  await sheet.getByRole("button", { name: "Done" }).click();

  await expect(page.getByRole("heading", { name: "Your store is set up" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Open Gluons" })).toBeVisible();
  await shot(page, "06-store-ready");

  await page.getByRole("button", { name: "Open Gluons" }).click();
  await expect(page.getByRole("heading", { name: "Live", exact: true })).toBeVisible();
  await expect(page.getByLabel("This week")).toBeVisible();
  await shot(page, "07-live");

  const tabs = page.getByRole("navigation", { name: "Main navigation" });
  await expect(tabs.getByRole("link")).toHaveText(["Live", "Feed", "You"]);
  await tabs.getByRole("link", { name: "Feed", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await expect(page.getByText("Blank price went up 9%")).toBeVisible();
  await shot(page, "08-feed");

  await tabs.getByRole("link", { name: "You", exact: true }).click();
  await expect(page.getByLabel("Connections")).toContainText("Printful");
  await shot(page, "09-you");
  await page.getByRole("button", { name: /Advanced settings/ }).click();
  await expect(page.locator(".g-advanced-list").getByRole("link", { name: "Insights", exact: true })).toBeVisible();
});
