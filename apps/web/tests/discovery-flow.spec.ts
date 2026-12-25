import { expect, test, Page } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

// Runs against the real API, PostgreSQL and worker started by tests/start_api.py. Provider steps use
// the offline simulator only; nothing here reaches a real provider.

async function mailBody(email: string, subject: string): Promise<string> {
  const directory = path.resolve(".e2e-mail");
  let latest: { at: string; body: string } | undefined;
  for (const name of await readdir(directory)) {
    const letter = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    if (letter.to === email && letter.subject === subject && (!latest || letter.at > latest.at)) latest = letter;
  }
  if (latest) return latest.body;
  throw new Error("The real API did not deliver the sign-in email to its local outbox.");
}

async function signInAsNewOwner(page: Page, business: string) {
  const email = `discover-${crypto.randomUUID()}@example.com`;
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

async function openAdvanced(page: Page, name: string) {
  const account = page.locator("details.account-menu");
  if (await account.getAttribute("open") === null) await account.locator("summary.social-account").click();
  const advanced = page.locator("details.advanced-menu");
  if (await advanced.getAttribute("open") === null) await advanced.locator("summary").click();
  await advanced.getByRole("link", { name, exact: true }).click();
}

/** Waits for the server's exact question, then answers it the way an owner would. */
async function answer(page: Page, prompt: string, choice: string | string[] | { text: string }) {
  await expect(page.getByRole("heading", { name: prompt, exact: true })).toBeVisible();
  if (typeof choice === "object" && "text" in choice) {
    await page.getByLabel(/^Your answer/).fill(choice.text);
  } else {
    for (const label of Array.isArray(choice) ? choice : [choice]) await page.getByText(label, { exact: true }).click();
  }
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByRole("heading", { name: prompt, exact: true })).toBeHidden();
}

test("an owner goes from discovery to a blueprint, connects a simulator and dry-runs a skill", async ({ page }, testInfo) => {
  await signInAsNewOwner(page, "Fictional Thread Studio");
  await expect(page.getByRole("navigation", { name: "Main navigation" }).getByRole("link")).toHaveText(["Live", "Feed", "You"]);
  await openAdvanced(page, "Plan a business");
  await expect(page).toHaveURL(/\/discover$/);
  await page.getByRole("button", { name: "Start discovery" }).click();

  await answer(page, "Do you already have a specific business in mind, would you like Gluons to suggest the best fit for you, or are you bringing an existing business onto Gluons?", "Suggest the best fit for me");
  await answer(page, "Which country are you a tax resident in? Answer with its two-letter code, such as US, GB, DE or IN.", { text: "us" });
  await answer(page, "Where will most of your customers be?", "In my own country");
  await answer(page, "How much money can you put into the business before it earns anything?", "$1,000 to $5,000");
  await answer(page, "How many hours a week can you work on it?", "10 to 25 hours a week");
  await answer(page, "What are you good at? Choose up to four.", ["Visual design and fashion", "Hands-on craft and making things"]);
  await answer(page, "What kind of business appeals to you most?", "Physical products");
  await answer(page, "Who do you want to sell to?", "Consumers");
  await answer(page, "How hands-on do you want to be with stock and delivery?", "I can hold a small capsule of stock and manage suppliers and couriers");

  // Top three recommendations with estimates that are labelled as estimates.
  const ranking = page.getByRole("region", { name: "Top three recommendations" });
  await expect(ranking.getByRole("article")).toHaveCount(3);
  await expect(ranking.getByText(/^Fit \d+\/100$/)).toHaveCount(3);
  await expect(ranking.getByText("Startup capital (estimate)").first()).toBeVisible();
  await expect(ranking.getByText(/not a quote or a forecast/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("recommendations.png"), fullPage: true });
  await ranking.getByRole("button", { name: "Continue setup with Clothing & Streetwear Capsule Brand" }).click();

  const designs = "How many designs (SKUs, not counting sizes) will your first drop have? Gluons recommends three to five.";
  await answer(page, designs, { text: "4" });

  // Changing an earlier answer asks that question again, then the rest in order.
  await page.getByText(/^Your answers \(\d+\)$/).click();
  await page.getByRole("button", { name: "Change answer to capsule sku count" }).click();
  await answer(page, designs, { text: "4" });

  // A pre-order drop raises the reserve warning; the answer is held until the owner accepts it.
  const strategy = "Will you launch with stock already made, or take pre-orders and manufacture after?";
  await expect(page.getByRole("heading", { name: strategy, exact: true })).toBeVisible();
  await page.getByText("Pre-order drop", { exact: true }).click();
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Before Gluons saves this answer" })).toBeVisible();
  await expect(page.getByText("Pre-orders can trigger payout reserves", { exact: true })).toBeVisible();
  const accept = page.getByRole("button", { name: "Accept and continue" });
  await expect(accept).toBeDisabled();
  await page.getByLabel("I understand this risk and want to keep my answer").check();
  await accept.click();

  await answer(page, "If a quarter of your pre-order revenue were held back for several months, could you still pay the manufacturer in full?", "Yes");
  await answer(page, "How will the garments be made?", "Cut-and-sew with a manufacturer (CMT)");
  await answer(page, "Do you have a tech pack (measurements, materials and construction notes) for every design?", "Yes");
  await answer(page, "Will you approve a physical sample of each design before paying for any bulk order?", "Yes");
  await answer(page, "How will you handle returns?", "Offer an exchange first, refund second");
  await answer(page, "Which storefront will you sell from?", "Shopify");
  await answer(page, "Which payment provider will take your customers' payments?", "Stripe");
  await answer(page, "Where will you send launch announcements and drop reminders?", "Email and SMS with Klaviyo");

  await expect(page.getByRole("heading", { name: "Every question is answered" })).toBeVisible();
  await page.getByRole("button", { name: "Create launch plan" }).click();

  // The blueprint: milestones, guardrails and automations that start paused.
  await expect(page).toHaveURL(/\/blueprint\/lpl_/);
  await expect(page.getByRole("heading", { name: "30-day milestones" })).toBeVisible();
  for (const phase of ["Day 1–3", "Day 4–10", "Day 11–20", "Day 21–30"]) {
    await expect(page.getByRole("heading", { name: phase, exact: true })).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: "Guardrails" })).toBeVisible();
  await expect(page.getByText("Planning only", { exact: true })).toBeVisible();
  await expect(page.getByText("Paused (awaiting owner approval)", { exact: true })).toHaveCount(5);
  await expect(page.getByText(/^You acknowledged: .*Pre-orders can trigger payout reserves/)).toBeVisible();
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("blueprint.png"), fullPage: true });
  const blueprintUrl = page.url();

  // Setup lists only this business type's areas and the providers the blueprint chose.
  await page.getByRole("link", { name: "Open setup" }).click();
  await expect(page).toHaveURL(/\/setup\?session=set_/);
  await expect(page.getByRole("heading", { name: "Required providers" })).toBeVisible();
  for (const area of ["Website and storefront", "Receive payments", "Email and messages", "Shipping and fulfillment"]) {
    await expect(page.getByRole("group", { name: area, exact: true })).toBeVisible();
  }
  const payments = page.getByRole("group", { name: "Receive payments", exact: true });
  await expect(payments).toContainText("Stripe (Connect)");
  await expect(payments).toContainText("Not connected");

  // A simulator connection is labelled as one and grants nothing.
  await payments.getByRole("link", { name: "Set up Stripe (Connect)" }).click();
  await expect(page).toHaveURL(/\/providers\/stripe\?setup=set_/);
  await page.getByRole("button", { name: "Connect simulator" }).click();
  await expect(page.getByRole("status")).toContainText("Stripe (Connect) simulator connected");
  await expect(page.getByText("Connecting an account grants nothing", { exact: false })).toBeVisible();
  await page.getByRole("link", { name: "← Back to setup" }).click();
  await expect(page.getByRole("group", { name: "Receive payments", exact: true })).toContainText("Simulator");

  // The provider list keeps special bridges and simulation-only providers labelled.
  await page.goto("/providers");
  await expect(page.getByText(/Skool: Zapier Bridge Only/)).toBeVisible();
  await expect(page.getByText(/Amazon: simulation only/)).toBeVisible();

  // A key connection is offered only after the deployment switches the provider on; until then no key is asked for.
  await page.goto("/connect/paddle");
  await page.getByRole("button", { name: "Start setup" }).click();
  await expect(page).toHaveURL(/\/connect\/paddle\/cns_[a-f0-9]{24}$/);
  await expect(page.getByRole("heading", { name: "Connect Paddle" })).toBeVisible();
  await expect(page.getByText("not switched on for this deployment", { exact: false })).toBeVisible();
  await expect(page.getByLabel("API key")).toHaveCount(0);

  // A shadow test runs in the simulator with no approval and no external writes.
  await page.goto(blueprintUrl);
  await page.getByRole("button", { name: "Test Apparel Tech Pack and Sample Gate in simulator" }).click();
  await expect(page.getByRole("status")).toContainText("running a shadow test in the simulator");
  const gate = page.getByRole("article", { name: "Apparel Tech Pack and Sample Gate" });
  await expect(gate.getByText("trial shadow", { exact: true })).toBeVisible();
  await gate.getByRole("link", { name: "Send a test case" }).click();
  await page.getByLabel("Skill input").fill(JSON.stringify({ facts: {}, source_evidence: ["browser-dry-run"] }));
  await page.getByRole("button", { name: "Submit trial input" }).click();
  await expect(page.getByRole("status")).toContainText("Input queued");
  await page.getByRole("button", { name: "runs", exact: true }).click();
  await expect.poll(async () => {
    await page.getByRole("button", { name: "Refresh" }).click();
    return page.locator("tbody tr").count();
  }, { timeout: 30_000 }).toBeGreaterThan(0);
  await expect(page.locator("tbody tr").first()).toContainText("shadow");
  await page.getByRole("button", { name: "evidence", exact: true }).click();
  await expect(page.getByText("Evidence appears after execution")).toBeVisible();
});

test("only the owner sees discovery and a member is told why", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Plan Check");
  await page.route("**/v1/organizations/current", async route => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, role: "viewer", permissions: ["plans:read"] } });
  });
  await page.goto("/discover");
  await expect(page.getByRole("heading", { name: "Owner only" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Start discovery" })).toHaveCount(0);
  // A page still loading when the test ends would otherwise fail whichever test runs next.
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
