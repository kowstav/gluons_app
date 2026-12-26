import { expect, Page, test } from "@playwright/test";
import { signInAsNewOwner } from "./sign-in";

/** Every address the product or an old message may link to, and the text that shows the page is the right one. */
const ROUTES: [string, RegExp][] = [
  ["/live", /live/i], ["/", /feed/i], ["/profile", /you|profile/i], ["/insights", /insights/i], ["/automations", /automations/i], ["/explore", /skills|explore/i],
  ["/approvals", /final say/i], ["/incidents", /recovery/i], ["/activity", /activity|history/i], ["/audit", /activity|history/i], ["/connections", /tools|connections/i],
  ["/knowledge", /what gluons knows/i], ["/costs", /cost/i], ["/security", /security|team/i], ["/discover", /plan|business/i], ["/blueprint", /blueprint/i],
  ["/providers", /providers/i], ["/business-launch", /launch/i], ["/business-setup", /setup|business/i], ["/channels", /channels/i], ["/assistant", /assistant/i],
  ["/assisted-setup", /setup/i], ["/data", /data/i],
];
const GONE: string[] = ["/approvals/apr_gone", "/incidents/inc_gone", "/runs/run_gone", "/automations/aut_gone", "/trials/tri_gone", "/pilot/aut_gone", "/nothing-here"];

const fits = (page: Page) => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);

test("every page opens, fits the screen and has one main heading", async ({ page }) => {
  test.setTimeout(120_000);
  const broken: string[] = [];
  page.on("pageerror", error => broken.push(`${page.url()}: ${error.message}`));
  await signInAsNewOwner(page, "Fictional Route Goods");
  for (const [path, words] of ROUTES) {
    await page.goto(path);
    await expect(page.locator("main, #main-content").first(), path).toContainText(words);
    await expect(page.locator("h1"), `${path} has one main heading`).toHaveCount(1);
    await fits(page);
  }
  expect(broken).toEqual([]);
});

test("a link to something that is gone says so and leaves a way on", async ({ page }) => {
  test.setTimeout(90_000);
  const broken: string[] = [];
  page.on("pageerror", error => broken.push(`${page.url()}: ${error.message}`));
  await signInAsNewOwner(page, "Fictional Route Goods");
  for (const path of GONE) {
    await page.goto(path);
    const main = page.locator("main, #main-content").first();
    await expect(main.getByText(/not found|unavailable|nothing|no .*(incident|event)|isn't/i).first(), path).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: "Feed", exact: true }), path).toBeVisible();
  }
  expect(broken).toEqual([]);
});

test("the main pages work by keyboard, and focus can be seen", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Keyboard Goods");
  await page.goto("/approvals");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  const inDevTools = () => page.evaluate(() => document.activeElement?.tagName === "NEXTJS-PORTAL");
  await page.keyboard.press("Tab");
  if (await inDevTools()) await page.keyboard.press("Tab");  // Next.js adds its own button while developing.
  await expect.poll(() => page.evaluate(() => (document.activeElement as HTMLElement).innerText)).toBe("Skip to content");
  for (let step = 0; step < 30; step += 1) {
    const focused = await page.evaluate(() => {
      const element = document.activeElement as HTMLElement | null;
      if (!element || element === document.body || element.closest("nextjs-portal")) return null;
      const style = getComputedStyle(element);
      return { name: element.innerText || element.getAttribute("aria-label") || element.tagName, seen: style.outlineStyle !== "none" || style.boxShadow !== "none",
        visible: element.getClientRects().length > 0 };
    });
    if (focused) expect(focused, "whatever has focus is on screen and marked").toMatchObject({ seen: true, visible: true });
    await page.keyboard.press("Tab");
  }
});

test("text at twice its size still fits", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Zoom Goods");
  for (const path of ["/", "/live", "/approvals", "/incidents", "/connections"]) {
    await page.goto(path);
    await expect(page.locator("h1")).toBeVisible();
    // What a browser does at 200%: half as many CSS pixels across.
    const size = page.viewportSize()!;
    await page.setViewportSize({ width: Math.max(320, Math.round(size.width / 2)), height: size.height });
    await fits(page);
    await page.setViewportSize(size);
  }
});

test("a slow answer shows that it is loading, and a failed one can be tried again", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Slow Goods");
  let answer: "slow" | "broken" | "well" = "slow";
  await page.route(/\/v1\/approvals\?/, async route => {
    if (answer === "slow") await new Promise(done => setTimeout(done, 1500));
    if (answer === "broken") return route.fulfill({ status: 503, json: { error: { code: "UNAVAILABLE", message: "Gluons is busy. Try again in a minute." } } });
    return route.fulfill({ json: { approvals: [] } });
  });
  await page.goto("/approvals");
  await expect(page.getByRole("status").filter({ hasText: /loading/i }).first()).toBeVisible();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  answer = "broken";
  await page.reload();
  await expect(page.getByRole("alert").filter({ hasText: "Gluons is busy." })).toBeVisible();
  answer = "well";
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "Gluons is busy." })).toHaveCount(0);
});

test("losing the connection never looks like an empty business", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Offline Goods");
  await page.goto("/approvals");
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  await page.route(/\/v1\/approvals\?/, route => route.abort());
  await page.getByRole("button", { name: /^approved$/i }).click();
  await expect(page.getByRole("alert").filter({ hasText: /cannot reach/i })).toBeVisible();
});
