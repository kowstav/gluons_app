import { expect, Page, test } from "@playwright/test";
import { enterEmailCode, fitsTheScreen, newOwner } from "./support";

// The owner's whole day on one screen size: sign in, allow one kind of action, refuse one order, approve another, read
// the receipt, pause, stop and take the permission back. The accounting system is the offline simulator, so this is
// local proof and says nothing about a real provider. The same steps on a real phone are in docs/OWNER_PHONE_RUN.md.

async function prepareOrders(page: Page): Promise<string> {
  return page.evaluate(async () => {
    const session = await (await fetch("/api/v1/auth/session")).json() as { csrf_token?: string };
    const csrf = session.csrf_token || document.cookie.split("; ").find(value => value.startsWith("gluons_csrf="))?.split("=")[1] || "";
    const answer = await fetch("/api/v1/test-only/simulated-orders", { method: "POST", headers: { "X-CSRF-Token": decodeURIComponent(csrf) } });
    if (!answer.ok) throw new Error(`The simulated accounting system was not prepared (${answer.status}).`);
    return (await answer.json() as { automation_id: string }).automation_id;
  });
}

async function orderArrives(page: Page, automation: string, text: string) {
  await page.goto(`/automations/${automation}`);
  await page.getByLabel("Skill input").fill(JSON.stringify({ text, sender: "orders@harbor-bistro.example", channel: "email" }));
  await page.getByRole("button", { name: "Submit trial input" }).click();
  await expect(page.getByRole("status")).toContainText("Input queued");
}

const request = (page: Page) => page.locator("section.panel").filter({ has: page.getByRole("button", { name: "Approve", exact: true }) });

async function waitForRequest(page: Page) {
  await expect(async () => {
    await page.goto("/approvals");
    await expect(request(page)).toHaveCount(1, { timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
}

test("an owner allows, refuses, approves, checks, pauses, stops and takes back permission", async ({ page }, testInfo) => {
  test.setTimeout(150_000);
  const times: Record<string, number> = {};
  const step = (name: string, work: () => Promise<void>) => test.step(name, async () => {
    const started = Date.now();
    await work();
    times[name] = Date.now() - started;
  });
  let automation = "";

  await step("sign in and create the business", async () => {
    await newOwner(page, "Fictional Fish Market", "journey");
    automation = await prepareOrders(page);
  });

  await step("sign one exact permission", async () => {
    await page.goto(`/automations/${automation}/policy`);
    await page.getByLabel("Allowed action names").fill("erp.order.create");
    await page.getByRole("button", { name: "Propose policy", exact: true }).click();
    const grant = page.locator(".receipt").filter({ hasText: "Policy 1" });
    await expect(grant.getByText("Create an order", { exact: true }).first()).toBeVisible();
    await fitsTheScreen(page);
    await grant.getByRole("button", { name: "Sign this exact policy" }).click();
    await expect(page.getByRole("status")).toContainText("Policy signed.");
    await page.getByRole("button", { name: "Activate supervised mode" }).click();
    await expect(page.getByRole("status")).toContainText("activation recorded");
  });

  await step("refuse an order", async () => {
    await orderArrives(page, automation, "9 cases FISH-1");
    await waitForRequest(page);
    await expect(request(page)).toContainText("$801.00");
    await expect(request(page)).toContainText("Harbor Bistro");
    // Practice never looks like a real account.
    await expect(request(page).getByText("Simulator", { exact: true })).toBeVisible();
    await expect(request(page).getByRole("columnheader")).toHaveText(["Item", "Quantity", "Price each"]);
    await fitsTheScreen(page);
    await page.screenshot({ path: testInfo.outputPath("request.png"), fullPage: true });
    await request(page).getByLabel("Note").fill("Nine cases is a mistake");
    await request(page).getByRole("button", { name: "Deny" }).click();
    await expect(page.getByRole("status")).toContainText("Nothing was sent.");
    await expect(page.getByRole("heading", { name: "Nothing waiting on you." })).toBeVisible();
  });

  await step("approve an order", async () => {
    await orderArrives(page, automation, "2 cases FISH-1");
    await waitForRequest(page);
    await expect(request(page)).toContainText("$178.00");
    await request(page).getByRole("button", { name: "Approve", exact: true }).click();
    await expect(page.getByRole("status")).toContainText("Approved:");
  });

  await step("read the receipt", async () => {
    await page.goto(`/automations/${automation}`);
    await page.getByRole("button", { name: "evidence", exact: true }).click();
    const receipt = page.getByRole("article", { name: "Receipt: Create an order" });
    // One receipt: the refused order left none.
    await expect(receipt).toHaveCount(1, { timeout: 30_000 });
    await expect(receipt.getByText("Confirmed", { exact: true })).toBeVisible({ timeout: 30_000 });
    await expect(receipt).toContainText("$178.00");
    await expect(receipt).toContainText("Gluons read it back from ERPNext");
    await expect(receipt.getByText("Simulator", { exact: true })).toBeVisible();
    await expect(receipt).toContainText("By a person, before it was sent");
    await expect(receipt.locator("pre")).toBeHidden();
    await fitsTheScreen(page);
    await page.screenshot({ path: testInfo.outputPath("receipt.png"), fullPage: true });
  });

  await step("follow the run and see what it saved", async () => {
    await page.getByRole("button", { name: "runs", exact: true }).click();
    // Newest first, and both have ended: the refused order and the approved one.
    const ended = page.locator("tbody tr").filter({ hasText: "completed" });
    await expect(ended).toHaveCount(2, { timeout: 30_000 });
    await ended.first().getByRole("link").click();
    await expect(page.getByRole("heading", { name: "Every step, accounted for." })).toBeVisible();
    await expect(page.getByRole("article", { name: "Receipt: Create an order" })).toBeVisible();
    await expect(page.getByText("Sent and confirmed: create an order", { exact: true })).toBeVisible();
    await expect(page.getByText(/line\(s\) for Harbor Bistro/).last()).toBeVisible();
    await fitsTheScreen(page);
    await page.screenshot({ path: testInfo.outputPath("run.png"), fullPage: true });
    await page.goto("/costs");
    await expect(page.getByRole("region", { name: "Measured" })).toContainText("Not measured yet");
    await expect(page.getByRole("region", { name: "Estimated" })).toContainText("No estimate yet");
    await fitsTheScreen(page);
    await page.screenshot({ path: testInfo.outputPath("savings.png"), fullPage: true });
    await page.goto(`/automations/${automation}`);
  });

  await step("pause, and find the waiting order after resuming", async () => {
    await page.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(page.getByText("paused", { exact: true })).toBeVisible();
    await orderArrives(page, automation, "4 cases FISH-1");
    await page.getByRole("button", { name: "runs", exact: true }).click();
    await expect(page.locator("tbody tr").first()).toContainText("paused", { timeout: 30_000 });
    await page.goto("/approvals");
    await expect(page.getByRole("heading", { name: "Nothing waiting on you." })).toBeVisible();
    await page.goto(`/automations/${automation}`);
    await page.getByRole("button", { name: "Resume", exact: true }).click();
    await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
    await waitForRequest(page);
    await expect(request(page)).toContainText("$356.00");
    await request(page).getByRole("button", { name: "Deny" }).click();
    await expect(page.getByRole("status")).toContainText("Nothing was sent.");
  });

  await step("stop everything", async () => {
    await page.goto("/security");
    await page.getByRole("button", { name: "Stop external actions" }).click();
    await expect(page.getByText("Emergency stop is on.")).toBeVisible();
    await fitsTheScreen(page);
    await page.getByRole("button", { name: "Release emergency stop" }).click();
    await expect(page.getByText("Emergency stop is on.")).toHaveCount(0);
  });

  await step("take the permission back", async () => {
    await page.goto(`/automations/${automation}/policy`);
    await page.getByRole("button", { name: "Revoke policy" }).click();
    await expect(page.locator(".receipt").filter({ hasText: "Policy 1" }).getByText("revoked", { exact: true })).toBeVisible();
    await orderArrives(page, automation, "3 cases FISH-1");
    await page.getByRole("button", { name: "runs", exact: true }).click();
    await expect(page.locator("tbody tr")).toHaveCount(4);
    await page.goto("/approvals");
    await expect(page.getByRole("heading", { name: "Nothing waiting on you." })).toBeVisible();
  });

  await testInfo.attach("journey-times.json", { body: JSON.stringify(times, null, 2), contentType: "application/json" });
  console.log(`[${testInfo.project.name}] owner journey, milliseconds per step: ${JSON.stringify(times)}`);
});

test("an open request cannot be decided from a tab that shows another business", async ({ page }) => {
  await newOwner(page, "Fictional First Market", "switch");
  const automation = await prepareOrders(page);
  await page.goto(`/automations/${automation}/policy`);
  await page.getByLabel("Allowed action names").fill("erp.order.create");
  await page.getByRole("button", { name: "Propose policy", exact: true }).click();
  await page.getByRole("button", { name: "Sign this exact policy" }).click();
  await expect(page.getByRole("status")).toContainText("Policy signed.");
  await page.getByRole("button", { name: "Activate supervised mode" }).click();
  await expect(page.getByRole("status")).toContainText("activation recorded");
  await orderArrives(page, automation, "2 cases FISH-1");
  await waitForRequest(page);

  const other = await page.context().newPage();
  await other.goto("/org/select");
  await other.getByLabel("Business name", { exact: true }).fill("Fictional Second Market");
  await other.getByRole("button", { name: "Create business workspace" }).click();
  await expect(other.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  await request(page).getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Nothing was decided" })).toBeVisible();
  await other.goto("/approvals");
  await expect(other.getByRole("heading", { name: "Nothing waiting on you." })).toBeVisible();

  // Back in the right business, the same request is still open and can be decided.
  await other.goto("/org/select");
  await other.getByRole("button", { name: /Fictional First Market/ }).click();
  await expect(other.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await page.reload();
  await request(page).getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Approved:");
});

test("signing out one device leaves the other signed in", async ({ page, browser }, testInfo) => {
  const email = await newOwner(page, "Fictional Two Devices", "devices");
  const phone = await browser.newContext({ baseURL: testInfo.project.use.baseURL });
  const second = await phone.newPage();
  await second.goto("/login");
  await enterEmailCode(second, email, "Choose your business.");

  await page.goto("/security");
  const sessions = page.getByRole("list", { name: "Sign-in sessions" }).getByRole("listitem");
  await expect(sessions).toHaveCount(2);
  await sessions.getByRole("button", { name: "Revoke session" }).click();
  await expect(page.getByRole("status")).toContainText("That session is signed out.");
  await expect(sessions).toHaveCount(1);
  await second.goto("/approvals");
  await expect(second.getByRole("button", { name: "Email me a code" })).toBeVisible();
  await page.reload();
  await expect(sessions).toHaveCount(1);
  await phone.close();
});
