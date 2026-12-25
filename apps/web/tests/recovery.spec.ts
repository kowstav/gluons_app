import { expect, Page, test } from "@playwright/test";
import { signInAsNewOwner } from "./sign-in";

/** The sign-in, workspace and permissions are real. Orders and writes are fixed answers in the API's own shapes, because no ERP runs here. */
const REVIEW = {
  id: "apr_1", kind: "review", run_id: "run_1", version: 1, status: "pending", title: "This order needs a person", action: "human.review", risk_tier: "R2",
  summary: "Could not match 'oil' to one catalog item.", expires_at: new Date(Date.now() + 86400000).toISOString(), records_before: {}, records_after_preview: {},
  source_evidence: [], external_system: null, estimated_cost_usd: null, required_approvals: 1, amount_minor: null,
};
const line = (raw: string, item: string, quantity: number, more = {}) => ({ raw, quantity, unit: null, item_text: item, sku: item, name: item, problems: [], candidates: [], ...more });
const ITEMS = [{ sku: "FISH-1", name: "Atlantic salmon", unit: "case" }, { sku: "OIL-A", name: "Olive oil", unit: "case" }, { sku: "OIL-B", name: "Canola oil", unit: "case" }];

async function review(page: Page, order: object) {
  const decisions: unknown[] = [];
  let open = true;
  await page.route(/\/v1\/approvals\?/, route => route.fulfill({ json: { approvals: open ? [REVIEW] : [] } }));
  await page.route("**/v1/approvals/apr_1/order", route => route.fulfill({ json: { approval_id: "apr_1", trust: "untrusted_customer_input", subject: "Friday", customer: "Harbor Bistro",
    message: "2 cases FISH-1\n3 oil", delivery_date: null, reasons: [REVIEW.summary], duplicate: false, items: ITEMS, ...order } }));
  await page.route("**/v1/approvals/apr_1/decide", route => { decisions.push(route.request().postDataJSON()); open = false; return route.fulfill({ json: { ...REVIEW, status: "approved" } }); });
  await page.goto("/approvals");
  await expect(page.getByRole("heading", { name: "What the customer wrote" })).toBeVisible();
  return decisions;
}

const fits = (page: Page) => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

test("an unclear order is corrected beside the customer's own words", async ({ page }, info) => {
  await signInAsNewOwner(page, "Fictional Harbor Foods");
  const decisions = await review(page, { lines: [line("2 cases FISH-1", "FISH-1", 2),
    line("3 oil", "oil", 3, { sku: null, name: null, problems: ["ambiguous_sku"], candidates: ["OIL-B", "OIL-A"] })] });
  await expect(page.getByText("More than one product fits.")).toBeVisible();
  const product = page.getByLabel("Product for line 2");
  await expect(product.locator("option").nth(1)).toContainText("Olive oil");
  await page.getByRole("button", { name: "Use these corrections" }).click();
  expect(decisions).toEqual([]);
  await product.selectOption("OIL-A");
  await page.getByLabel("Quantity for line 2").fill("4");
  await page.getByLabel("Delivery day").fill("2027-01-08");
  await fits(page);
  await page.screenshot({ path: info.outputPath("order-review.png"), fullPage: true });
  await page.getByRole("button", { name: "Use these corrections" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  expect(decisions).toEqual([{ decision: "approve", expected_version: 1, reason: null, resolution: { delivery_date: "2027-01-08", lines: [
    { raw: "2 cases FISH-1", item_text: "FISH-1", quantity: 2, unit: "case" }, { raw: "3 oil", item_text: "OIL-A", quantity: 4, unit: "case" }] } }]);
});

test("an order that was read correctly is accepted as read, and a repeat can only be stopped", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Harbor Foods");
  const accepted = await review(page, { lines: [line("2 cases FISH-1", "FISH-1", 2)] });
  await page.getByRole("button", { name: "It was read correctly" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  expect(accepted).toEqual([{ decision: "approve", expected_version: 1, reason: null, resolution: {} }]);

  await page.unrouteAll();
  const stopped = await review(page, { duplicate: true, lines: [line("2 cases FISH-1", "FISH-1", 2)] });
  await expect(page.getByText("This matches an order you already have.")).toBeVisible();
  await expect(page.getByRole("button", { name: "It was read correctly" })).toHaveCount(0);
  await page.getByRole("button", { name: "Stop this order" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  expect(stopped).toMatchObject([{ decision: "deny" }]);
});

test("a write with no clear answer is checked before it can be sent again", async ({ page }, info) => {
  await signInAsNewOwner(page, "Fictional Harbor Foods");
  const action = { receipt_id: "act_1", action: "erp.order.create", title: "Create an order in the ERP", status: "uncertain", provider: "erpnext", account: "Sandbox ERP",
    environment: "simulator", approved: { customer: "Harbor Bistro" }, provider_object_id: null, differences: [], run_id: "run_1", automation_id: "aut_1", automation: "Order entry",
    run_status: "reconciliation_required", since: new Date().toISOString(), last_check: null, explanation: "Gluons sent this and never got a clear answer. It may or may not exist." };
  let open = true;
  const sent: unknown[] = [];
  await page.route("**/v1/actions/unresolved", route => route.fulfill({ json: { actions: open ? [action] : [] } }));
  await page.route("**/v1/actions/act_1/check", route => route.fulfill({ json: { ...action, result: "not_found", note: "No matching record was found." } }));
  await page.route("**/v1/actions/act_1/send-again", route => { sent.push(route.request().postDataJSON()); open = false; return route.fulfill({ json: { receipt_id: "act_1", status: "sending_again", run_id: "run_1" } }); });
  await page.goto("/incidents");
  await expect(page.getByRole("heading", { name: "Create an order in the ERP" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send again" })).toHaveCount(0);
  await page.getByRole("button", { name: "Check now" }).click();
  await expect(page.getByText("No matching record was found. You can send it again")).toBeVisible();
  await page.getByRole("button", { name: "Send again" }).click();
  await page.getByLabel("Why is it safe to send again?").fill("Looked in the ERP and it isn't there");
  await fits(page);
  await page.screenshot({ path: info.outputPath("unsettled.png"), fullPage: true });
  await page.getByRole("button", { name: "Send it again" }).click();
  await expect(page.getByText("Sending it again. It shows here")).toBeVisible();
  expect(sent).toEqual([{ note: "Looked in the ERP and it isn't there" }]);
});

test("the pilot report leaves the judging to a person", async ({ page }, info) => {
  await signInAsNewOwner(page, "Fictional Harbor Foods");
  const verdicts: unknown[] = [];
  await page.route("**/v1/reports/pilot?*", route => route.fulfill({ json: { evidence: "simulated or sandbox", events: 2, days_with_events: 1, outcomes: { approved: 1, exception: 1, waiting: 0 },
    judged: { count: verdicts.length, of: 2 }, correct: { count: verdicts.length, of: 2, share: "0.5" }, receipts: { confirmed_by_readback: 1, of: 1 }, safety: {},
    minutes_to_first_question: null, minutes_to_confirmed_record: { events: 1, median: 3.5, p95: 3.5, longest: 3.5 }, minutes_people_took_to_decide: null,
    support_minutes: { recorded: 0, entries: 0 }, costs_usd_by_basis: {}, gate: { passed: false, misses: ["2 of at least 50 events."] },
    recent_events: [{ id: "run_1", at: new Date().toISOString(), outcome: "approved", verdict: verdicts.length ? "correct" : null, message: "2 cases FISH-1", result: "1 line(s) for Harbor Bistro", record: "SO-0001" }] } }));
  await page.route("**/v1/reports/pilot/verdicts", route => { verdicts.push(route.request().postDataJSON()); return route.fulfill({ status: 201, json: { event_id: "run_1", verdict: "correct" } }); });
  await page.goto("/pilot/aut_1");
  await expect(page.getByText("They rehearse the pilot and can't pass it.")).toBeVisible();
  await expect(page.getByText("2 of at least 50 events.")).toBeVisible();
  await page.locator(".pilot-event summary").click();
  await page.getByLabel("Why").fill("Matches the message");
  await fits(page);
  await page.screenshot({ path: info.outputPath("pilot.png"), fullPage: true });
  await page.getByRole("button", { name: "It was right" }).click();
  await expect(page.locator(".pilot-event").getByText("correct")).toBeVisible();
  expect(verdicts).toEqual([{ event_id: "run_1", verdict: "correct", note: "Matches the message" }]);
});
