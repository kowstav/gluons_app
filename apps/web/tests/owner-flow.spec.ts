import { expect, test, Page } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

async function openAccount(page: Page) {
  const account = page.locator("details.account-menu");
  if (await account.getAttribute("open") === null) await account.locator("summary.social-account").click();
}

async function navigate(page: Page, name: string) {
  const link = page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name, exact: true });
  if (await link.isVisible()) { await link.click(); return; }
  await openAccount(page);
  const advanced = page.locator("details.advanced-menu");
  if (await advanced.getAttribute("open") === null) await advanced.locator("summary").click();
  await advanced.getByRole("link", { name, exact: true }).click();
}

async function mailBody(email: string, subject: string): Promise<string> {
  const directory = path.resolve(".e2e-mail");
  let latest: { at: string; body: string } | undefined;
  for (const name of await readdir(directory)) {
    const letter = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    if (letter.to === email && letter.subject === subject && (!latest || letter.at > latest.at)) latest = letter;
  }
  if (latest) return latest.body;
  throw new Error("The real API did not deliver a verification email to its local outbox.");
}

async function verificationToken(email: string): Promise<string> {
  const body = await mailBody(email, "Verify your Gluons email");
  return new URL(body.split("Confirm your address: ")[1]).searchParams.get("token")!;
}

async function signInByEmail(page: Page, email: string, heading = "Make room for better work.") {
  await page.goto("/login");
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByRole("button", { name: "Email me a code", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email for an 8-digit code");
  const body = await mailBody(email, "Your Gluons sign-in code");
  const code = body.match(/code is ([0-9]{8})/)?.[1];
  if (!code) throw new Error("The sign-in email did not contain a code");
  await page.getByLabel("Email code", { exact: true }).fill(code);
  await page.getByRole("button", { name: "Verify and sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
}

test("a new owner signs in with a code and no password", async ({ page }) => {
  await signInByEmail(page, `code-${crypto.randomUUID()}@example.com`);
});

test("Feed groups updates, Live pauses work and Insights shows recorded progress", async ({ page }, testInfo) => {
  await signInByEmail(page, `feed-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("Fictional Feed Studio");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  const created_at = new Date().toISOString();
  const update = { kind: "order_received", severity: "action", title: "New order", created_at,
    read: false, acknowledged: false, escalated: false, link: "/approvals" };
  await page.route("**/v1/notifications*", route => route.fulfill({ json: new URL(route.request().url()).searchParams.has("before")
    ? { notifications: [{ ...update, id: "ntf_c", body: "Third order details" }], next_cursor: null }
    : { notifications: [{ ...update, id: "ntf_a", body: "First order details" },
      { ...update, id: "ntf_b", body: "Second order details" }], next_cursor: "ntf_b" } }));
  await page.getByRole("button", { name: "Refresh feed" }).click();
  const post = page.getByRole("button", { name: /New order/ });
  await expect(post).toHaveCount(1);
  await expect(post).toContainText("×2");
  await post.click();
  await page.getByRole("button", { name: "Next notification" }).click();
  await expect(page.getByText("Second order details", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Load older updates" }).click();
  await expect(post).toContainText("×3");
  await page.getByRole("button", { name: "Next notification" }).click();
  await expect(page.getByText("Third order details", { exact: true })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" }).getByRole("link")).toHaveText(["Live", "Feed", "You"]);
  await expect(page.locator("details.advanced-menu")).toBeHidden();
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("feed.png"), fullPage: true });

  let paused = false;
  await page.route("**/v1/automations", route => route.fulfill({ json: { automations: [{
    id: "aut_fixture", name: "Order intake", mode: "live", status: paused ? "paused" : "active", version: 3,
  }] } }));
  await page.route("**/v1/automations/aut_fixture/pause", route => {
    expect(route.request().postDataJSON()).toEqual({ expected_version: 3 });
    paused = true;
    return route.fulfill({ json: { disclosure: "An action already in progress may still finish." } });
  });
  await navigate(page, "Live");
  await page.getByRole("button", { name: "Stop new work for Order intake" }).click();
  // Live reloads after the pause, so its own "Checking active work" status can briefly show too.
  await expect(page.getByRole("status").filter({ hasText: "Order intake paused." })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No work running" })).toBeVisible();

  await page.route("**/v1/reports/operational?*", route => route.fulfill({ json: {
    period_start: new Date(Date.now() - 86400000).toISOString(), run_counts: { completed: 3, waiting_approval: 1 },
    daily_runs_utc: { [created_at.slice(0, 10)]: 4 }, verified_actions_by_environment: { sandbox: 2 },
    denominators: { runs: 4, verified_actions: 2 }, pending_approvals: 1,
  } }));
  await navigate(page, "Insights");
  await expect(page.getByRole("heading", { name: "Run activity" })).toBeVisible();
  await page.getByRole("button", { name: /: 4 runs$/ }).click();
  await expect(page.getByRole("heading", { name: "Verified actions by environment" })).toBeVisible();
  await expect(page.getByText("sandbox", { exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("insights.png"), fullPage: true });
});

test("a reloaded browser can write without reading the API's CSRF cookie", async ({ page, context }) => {
  await signInByEmail(page, `csrf-${crypto.randomUUID()}@example.com`);
  await context.clearCookies({ name: "gluons_csrf" });
  await page.reload();
  await expect(page.getByLabel("Business name", { exact: true })).toBeVisible();
  expect((await context.cookies()).some(cookie => cookie.name === "gluons_csrf")).toBe(false);
  await page.getByLabel("Business name", { exact: true }).fill("Fictional Cross-Host Business");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
});

test("an ERPNext setup link opens a focused owner handoff", async ({ page }) => {
  await signInByEmail(page, `erp-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("ERP QA Workshop");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await page.goto("/connect/erpnext");
  await page.getByRole("button", { name: "Start ERPNext setup" }).click();
  await expect(page).toHaveURL(/\/connect\/erpnext\/cns_[a-f0-9]{24}$/);
  await expect(page.getByRole("heading", { name: "Connect ERPNext" })).toBeVisible();
  await expect(page.getByText("Configure the ERPNext site and environment, then start a new setup from the chat.")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
  await expect(page.getByLabel("API secret")).toHaveCount(0);
});

test("a chat link prepares only read-only Gmail access in the owner browser", async ({ page }) => {
  await signInByEmail(page, `gmail-setup-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("Fictional Order Workshop");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  const id = `set_${"a".repeat(24)}`;
  const connection = `cns_${"b".repeat(24)}`;
  const submitted: unknown[] = [];
  await page.route(`**/v1/setup-sessions/${id}`, route => route.fulfill({ json: {
    version: 3, guidance: { status: "needs_connection" },
    next_actions: [{ code: "connect_provider", owner_url: `/connect/gmail/${id}` }],
  } }));
  await page.route(`**/v1/setup-sessions/${id}/connection/request`, async route => {
    submitted.push(route.request().postDataJSON());
    await route.fulfill({ json: {
      version: 4, guidance: { status: "needs_connection" },
      next_actions: [{ code: "continue_connection", owner_url: `/setup/${connection}` }],
    } });
  });
  await page.goto(`/connect/gmail/${id}`);
  await expect(page.getByRole("heading", { name: "Connect Gmail to your workflow" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
  expect(submitted).toEqual([]);
  await page.getByRole("button", { name: "Prepare Gmail connection" }).click();
  await expect(page.getByRole("link", { name: "Continue Gmail setup" })).toHaveAttribute("href", `/setup/${connection}`);
  expect(submitted).toEqual([{ expected_version: 3, provider: "gmail", capabilities: ["read_order_messages"] }]);
});

test("a Gmail intake handoff shows exact labels and requires a fresh review after an edit", async ({ page }) => {
  await signInByEmail(page, `gmail-review-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("Fictional Food Supply");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  const id = `set_${"a".repeat(24)}`;
  let review = {
    status: "awaiting_owner", version: 3, account_display: "orders@example.invalid",
    task_id: "aut_fixture", task_name: "Draft wholesale orders", labels: ["INBOX"],
  };
  const submitted: unknown[] = [];
  await page.route(`**/v1/setup-sessions/${id}/gmail-intake`, async route => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: review });
      return;
    }
    const body = route.request().postDataJSON();
    submitted.push(body);
    if (body.expected_version !== review.version) {
      await route.fulfill({ status: 409, json: { error: { message: "The review changed in chat." } } });
      return;
    }
    await route.fulfill({ json: { ...review, status: "approved" } });
  });
  await page.goto(`/connect/gmail-intake/${id}`);
  await expect(page.getByRole("heading", { name: "Review Gmail order intake" })).toBeVisible();
  await expect(page.getByText("orders@example.invalid")).toBeVisible();
  await expect(page.getByText("Draft wholesale orders")).toBeVisible();
  await expect(page.getByRole("list", { name: "Gmail labels" })).toContainText("INBOX (entire inbox)");
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
  review = { ...review, version: 4, labels: ["Label_Orders"] };
  const approve = page.getByRole("button", { name: "Approve Gmail label access" });
  await approve.click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("The review changed in chat.");
  await expect(approve).toBeDisabled();
  await page.getByRole("button", { name: "Reload review" }).click();
  await expect(page.getByRole("list", { name: "Gmail labels" })).toHaveText("Label_Orders");
  await approve.click();
  await expect(page.getByRole("status")).toHaveText("Gmail label access approved. Return to your chat to continue.");
  expect(submitted).toEqual([{ expected_version: 3 }, { expected_version: 4 }]);
});

test("a passkey signs only the reviewed spending allowance", async ({ page, context }) => {
  const authenticator = await context.newCDPSession(page);
  await authenticator.send("WebAuthn.enable");
  await authenticator.send("WebAuthn.addVirtualAuthenticator", {
    options: { protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
      isUserVerified: true, automaticPresenceSimulation: true },
  });

  await signInByEmail(page, `passkey-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("Passkey QA Business");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await page.goto("/security");
  await page.getByRole("button", { name: "Add a passkey", exact: true }).click();
  await expect(page.getByText("Passkey enrolled for sign-in and spending approvals.")).toBeVisible();

  const { automation, first, other } = await page.evaluate(async () => {
    const csrf = document.cookie.split("; ").find(value => value.startsWith("gluons_csrf="))?.split("=")[1];
    if (!csrf) throw new Error("The owner session is missing CSRF protection");
    const headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf };
    async function post(path: string, body: unknown) {
      const response = await fetch(`/api/v1/${path}`, { method: "POST", headers, body: JSON.stringify(body) });
      if (!response.ok) throw new Error(`Test API returned ${response.status}: ${await response.text()}`);
      return await response.json() as { id: string };
    }
    const create = await fetch("/api/v1/automations", {
      method: "POST", headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ skill_id: "multichannel_order_entry", name: "Allowance QA" }),
    });
    if (!create.ok) throw new Error(`Automation creation returned ${create.status}: ${await create.text()}`);
    const automation = await create.json() as { id: string };
    const propose = (cap: number) => post(`automation-policies?automation_id=${automation.id}`, {
      mode: "live", currency: "USD", allowed_actions: ["erp.order.create"], connection_ids: ["synthetic-erp-scope"],
      per_action_limit_minor: cap, spend_limit_minor_per_month: 5000, auto_limits: { "erp.order.create": { max_amount_minor: cap } },
    });
    const first = await propose(700);
    const other = await propose(900);
    const unsigned = await fetch(`/api/v1/automation-policies/${first.id}/sign`, { method: "POST", headers });
    if (unsigned.status !== 403) throw new Error(`Signing without a passkey returned ${unsigned.status}`);
    return { automation, first, other };
  });

  await page.goto(`/tasks/${automation.id}/policy`);
  await page.route(`**/automation-policies/${first.id}/sign`, async route => {
    const replay = await route.fetch({ url: route.request().url().replace(first.id, other.id) });
    expect(replay.status()).toBe(403);
    await route.continue();
  });
  const reviewedPolicy = page.locator(".receipt").filter({ hasText: "Policy 1" });
  await reviewedPolicy.getByRole("button", { name: "Approve this allowance with a passkey" }).click();
  await expect(page.getByText("Policy signed.", { exact: true })).toBeVisible();
  await expect(reviewedPolicy.getByText("active", { exact: true })).toBeVisible();
  await expect(page.locator(".receipt").filter({ hasText: "Policy 2" }).getByText("proposed", { exact: true })).toBeVisible();
});

test("browser-bound passkey signs in and fresh email proof recovers access", async ({ page, context, browser }) => {
  const authenticator = await context.newCDPSession(page);
  await authenticator.send("WebAuthn.enable");
  await authenticator.send("WebAuthn.addVirtualAuthenticator", {
    options: { protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
      isUserVerified: true, automaticPresenceSimulation: true },
  });
  const email = `recover-${crypto.randomUUID()}@example.com`;
  await signInByEmail(page, email);
  await page.getByLabel("Business name", { exact: true }).fill("Fictional Recovery Business");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await page.goto("/security");
  await page.getByRole("button", { name: "Add a passkey", exact: true }).click();
  await expect(page.getByText("Passkey enrolled for sign-in and spending approvals.")).toBeVisible();
  await openAccount(page);
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);

  const independent = await browser.newContext();
  const captured: { assertion?: { url: string; body: unknown; cookie: string } } = {};
  await page.route("**/v1/auth/passkey/sign-in/finish", async route => {
    const request = route.request();
    const binding = (await context.cookies()).find(cookie => cookie.name === "gluons_passkey_sign_in");
    if (!binding?.httpOnly) throw new Error("The passkey challenge is missing its HTTP-only browser binding.");
    const assertion = { url: request.url(), body: request.postDataJSON(), cookie: `${binding.name}=${binding.value}` };
    captured.assertion = assertion;
    const outsideBrowser = await independent.request.post(assertion.url, { data: assertion.body });
    expect(outsideBrowser.status()).toBe(403);
    await route.continue();
  });
  await page.getByRole("button", { name: "Sign in with a passkey", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Choose your business.", exact: true })).toBeVisible();
  const assertion = captured.assertion;
  if (!assertion) throw new Error("The passkey sign-in did not submit a proof.");
  const replay = await independent.request.post(assertion.url, { data: assertion.body, headers: { Cookie: assertion.cookie } });
  expect(replay.status()).toBe(403);
  await independent.close();
  await page.getByRole("button", { name: /Fictional Recovery Business/ }).click();
  await page.goto("/security");
  await expect(page.getByText("If you lost your passkey, sign in with a fresh email code to remove it.")).toBeVisible();
  const passkeySession = await browser.newContext({ storageState: await context.storageState() });
  const csrf = (await context.cookies()).find(cookie => cookie.name === "gluons_csrf")?.value;
  if (!csrf) throw new Error("The passkey session is missing its CSRF credential.");
  const recoverUrl = new URL("/api/v1/auth/passkey/recover", page.url()).href;
  const denied = await passkeySession.request.post(recoverUrl, { headers: { "X-CSRF-Token": csrf } });
  expect(denied.status()).toBe(403);

  // Use a fresh mailbox proof while the old passkey session remains active in another browser.
  await context.clearCookies();
  await signInByEmail(page, email, "Choose your business.");
  await page.getByRole("button", { name: /Fictional Recovery Business/ }).click();
  await page.goto("/security");
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Remove lost passkey", exact: true }).click();
  await expect(page.getByRole("button", { name: "Add a passkey", exact: true })).toBeVisible();
  const old = await passkeySession.request.get(new URL("/api/v1/auth/session", page.url()).href);
  expect(old.status()).toBe(401);
  await passkeySession.close();
});

test("owner can verify, create a business, trial, pause, cancel and manage its records", async ({ page }, testInfo) => {
  test.setTimeout(150_000);
  const id = crypto.randomUUID().slice(0, 8);
  const email = `browser-${id}@example.com`;
  const password = "controlled-browser-test-password";
  const consoleErrors: string[] = [];
  const setupMeasurements: Record<string, unknown>[] = [];
  page.on("pageerror", error => consoleErrors.push(error.message));
  page.on("request", request => { if (request.method() === "POST" && request.url().includes("/setup-sessions/") && request.url().endsWith("/measurements")) setupMeasurements.push(request.postDataJSON()); });
  await page.goto("/register");
  await page.getByLabel("Your name", { exact: true }).fill("Browser Test Owner");
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create your account", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email");
  const token = await verificationToken(email);
  await page.goto("/verify-email");
  await page.getByLabel("Verification token", { exact: true }).fill(token);
  await page.getByRole("button", { name: "Verify email", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Your email is verified");
  await page.getByRole("link", { name: "Back to sign in", exact: true }).click();
  await page.getByRole("button", { name: "Use a password", exact: true }).click();
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Make room for better work." })).toBeVisible();
  await page.getByLabel("Business name", { exact: true }).fill(`Test Business ${id}`);
  await page.getByLabel("Industry", { exact: true }).fill("Food distribution");
  await page.getByLabel("Country code", { exact: true }).fill("IN");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "All updates", exact: true })).toBeVisible();
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("workspace-feed.png"), fullPage: true });

  await navigate(page, "Business setup");
  await expect(page.getByRole("heading", { name: "Business setup", exact: true })).toBeVisible();
  await expect(page.getByText(`Test Business ${id}`, { exact: true }).first()).toBeVisible();
  let dropFirstSetupResponse = true;
  await page.route("**/v1/setup-sessions", async route => {
    if (route.request().method() === "POST" && dropFirstSetupResponse) {
      dropFirstSetupResponse = false;
      expect((await route.fetch()).status()).toBe(201);
      await route.abort("failed");
    } else await route.continue();
  });
  await page.getByRole("button", { name: "Start a new setup", exact: true }).click();
  await expect(page.locator(".setup-room [role=alert]")).toContainText("Cannot reach Gluons API");
  await page.reload();
  await page.getByRole("button", { name: "Recover previous setup", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Current setup", exact: true })).toBeVisible();
  await expect(page.getByLabel("Choose saved setup").locator("option")).toHaveCount(2);
  await page.unroute("**/v1/setup-sessions");
  await page.getByRole("button", { name: "Prepare Gmail connection", exact: true }).click();
  await expect(page.getByText("Configure the provider integration", { exact: true })).toBeVisible();
  const timezoneFact = page.getByRole("listitem").filter({ hasText: "Time zone:" }).first();
  await timezoneFact.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(timezoneFact).toContainText("confirmed");
  await page.getByText("Correct business details", { exact: true }).click();
  await page.getByRole("textbox", { name: "Time zone", exact: true }).fill("Asia/Kolkata");
  await page.getByRole("button", { name: "Save business details", exact: true }).click();
  await expect(timezoneFact).toContainText("needs review");
  const setupHelp = page.getByText("Need help with setup?", { exact: true });
  await setupHelp.focus();
  await expect(setupHelp).toBeFocused();
  await page.keyboard.press("Enter");
  await expect.poll(() => setupMeasurements.some(measurement => measurement.kind === "help_opened")).toBe(true);
  expect(setupMeasurements.every(measurement => Object.keys(measurement).every(key => ["kind", "seconds"].includes(key)))).toBe(true);
  await page.getByLabel("Brand name", { exact: true }).fill(`Synthetic Brand ${id}`);
  await page.getByLabel("Currency code", { exact: true }).fill("INR");
  await page.getByLabel("Support hours", { exact: true }).fill("Monday to Friday, 9 to 5");
  await page.getByRole("button", { name: "Save entered details", exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toBeVisible();
  await page.getByLabel("Currency", { exact: true }).check();
  await page.getByRole("button", { name: "Preview sharing", exact: true }).click();
  await expect(page.getByText("Confirming records consent only; no data is sent and no provider action is authorized.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Confirm these fields", exact: true }).click();
  await expect(page.getByText("Consent recorded. No data was sent.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Revoke", exact: true }).click();
  await expect(page.getByText("Consent revoked.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Remove Support hours", exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "Monday to Friday, 9 to 5" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "review or cancel this handoff", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("Configure the provider integration", { exact: true })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toBeVisible();
  await expect(page.getByLabel("Choose saved setup").locator("option")).toHaveCount(2);
  await page.goto("/connections?connection_error=OAUTH_DECLINED");
  await expect(page.getByText("You stopped at the provider's page. Nothing was connected.")).toBeVisible();
  await page.getByRole("link", { name: "← Return to business setup", exact: true }).click();
  await expect(page.getByText("Configure the provider integration", { exact: true })).toBeVisible();
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("business-setup.png"), fullPage: true });
  await openAccount(page);
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  await page.getByRole("button", { name: "Use a password", exact: true }).click();
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Choose your business.", exact: true })).toBeVisible();
  await page.getByRole("button", { name: new RegExp(`Test Business ${id}`) }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await navigate(page, "Business setup");
  await expect(page.getByText("Configure the provider integration", { exact: true })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toBeVisible();
  await expect(page.getByLabel("Choose saved setup").locator("option")).toHaveCount(2);

  const previousBusinessTab = await page.context().newPage();
  await previousBusinessTab.goto("/business-setup");
  await expect(previousBusinessTab.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toBeVisible();

  await openAccount(page);
  await page.getByRole("button", { name: "Switch business" }).click();
  await expect(page.getByRole("heading", { name: "Choose your business.", exact: true })).toBeVisible();
  await page.getByLabel("Business name", { exact: true }).fill(`Second Business ${id}`);
  await page.getByLabel("Country code", { exact: true }).fill("US");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await navigate(page, "Business setup");
  await expect(page).toHaveURL(/\/business-setup$/);
  await expect(page.getByRole("heading", { name: "Business setup", exact: true })).toBeVisible();
  await expect(page.getByText(`Second Business ${id}`, { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toHaveCount(0);
  await expect(page.getByLabel("Choose saved setup")).toHaveCount(0);
  await previousBusinessTab.getByRole("button", { name: "Start a new setup", exact: true }).click();
  await expect(previousBusinessTab.locator(".setup-room [role=alert]")).toContainText("Your active business changed in another tab");
  await previousBusinessTab.close();
  await page.reload();
  await expect(page.getByRole("button", { name: "Start a new setup", exact: true })).toBeVisible();
  await expect(page.getByLabel("Choose saved setup")).toHaveCount(0);
  await openAccount(page);
  await page.getByRole("button", { name: "Switch business" }).click();
  await expect(page.getByRole("heading", { name: "Choose your business.", exact: true })).toBeVisible();
  await page.getByRole("button", { name: new RegExp(`Test Business ${id}`) }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await navigate(page, "Business setup");
  await expect(page.getByRole("listitem").filter({ hasText: `Synthetic Brand ${id}` })).toBeVisible();
  await expect(page.getByLabel("Choose saved setup").locator("option")).toHaveCount(2);

  await navigate(page, "Explore skills");
  await page.getByLabel("Search skills", { exact: true }).fill("order");
  await page.locator('a[href="/explore/multichannel_order_entry"]').click();
  await expect(page.getByRole("heading", { name: "Start with a draft", exact: true })).toBeVisible();
  await page.getByLabel("Automation name", { exact: true }).fill(`Browser Order Trial ${id}`);
  await page.getByLabel("Monthly budget (USD)", { exact: true }).fill("5");
  await page.getByRole("button", { name: "Create draft automation" }).click();
  await expect(page.getByRole("heading", { name: `Browser Order Trial ${id}`, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "permissions", exact: true }).click();
  await page.getByLabel("Allowed action names").fill("email.send");
  await page.getByLabel("Only this email recipient (optional)").fill("proof@example.com");
  await page.getByLabel("Policy expiration (optional)").fill("2099-01-01T12:00");
  await page.getByRole("button", { name: "Propose policy", exact: true }).click();
  await expect(page.getByText("Policy proposed. Review and sign it before activation.")).toBeVisible();
  const grant = page.locator(".receipt").filter({ hasText: "Policy 1" });
  await expect(grant.getByText("proof@example.com", { exact: true })).toBeVisible();
  await expect(grant.getByText("Expires", { exact: true })).toBeVisible();
  await expect(grant.getByText(/"allowed_recipients"/)).toBeHidden();
  await page.getByRole("button", { name: "Start shadow trial", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "start-trial recorded." })).toBeVisible();
  await expect(page.getByText("trial shadow", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(page.getByText("paused", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Resume", exact: true }).click();
  await expect(page.getByText("trial shadow", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel automation", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Cancellation recorded." })).toBeVisible();
  await expect(page.getByText("cancelled", { exact: true })).toBeVisible();

  await navigate(page, "Business knowledge");
  await page.getByLabel("Title", { exact: true }).fill("Controlled test operating hours");
  await page.getByLabel("Approved content", { exact: true }).fill("Test business opens Monday to Friday, 9am to 5pm. This is synthetic browser QA data.");
  await page.getByRole("button", { name: "Save knowledge", exact: true }).click();
  await expect(page.getByText("Controlled test operating hours", { exact: true })).toBeVisible();
  await navigate(page, "Costs & insights");
  await page.getByLabel("Monthly business budget (USD)", { exact: true }).fill("12");
  await page.getByRole("button", { name: "Save monthly budget", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Monthly budget saved");
  await navigate(page, "Approval inbox");
  await expect(page.getByRole("heading", { name: "Nothing waiting on you.", exact: true })).toBeVisible();
  await navigate(page, "Connections");
  await page.getByRole("button", { name: "Review setup requirements" }).first().click();
  await expect(page.getByText("needs configuration", { exact: true })).toBeVisible();
  await expect(page.getByText(/Configure Google Web OAuth client/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Connect WhatsApp Business", exact: true })).toBeVisible();
  await expect(page.getByText("Shopify is not set up on this Gluons server yet.")).toBeVisible();
  await page.goto("/connections?connection_error=OAUTH_DECLINED");
  await expect(page.getByText("You stopped at the provider's page. Nothing was connected.")).toBeVisible();
  await navigate(page, "Activity");
  await expect(page.getByText("automation · created", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Verify audit chain", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Audit verification");
  await navigate(page, "Gluons assistant");
  await page.getByLabel("Business goal or command", { exact: true }).fill("show my tasks");
  await page.getByRole("button", { name: "Ask Gluons", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("list_tasks");
  await navigate(page, "Business channels");
  await expect(page.getByRole("heading", { name: "Observed calls", exact: true })).toBeVisible();
  await expect(page.getByText("No authenticated calls observed. A setup checklist is not a completed call.")).toBeVisible();
  await expect(page.getByText("No orders recorded yet.")).toBeVisible();
  await expect(page.getByText("No messages received yet.")).toBeVisible();
  await navigate(page, "Your data");
  await expect(page.getByRole("heading", { name: "Close this business", exact: true })).toBeVisible();
  await page.getByText("Download one kind of record", { exact: true }).click();
  await page.getByRole("button", { name: "automations", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Saved");
  await navigate(page, "Business launch");
  await page.getByLabel("Business goal", { exact: true }).fill("Open a synthetic craft shop for browser testing");
  await page.getByLabel("Business country", { exact: true }).fill("IN");
  // Synthetic response exercises the environment label; it is not provider evidence.
  await page.route("**/v1/business-launch/plans", async route => {
    if (route.request().method() !== "POST") { await route.continue(); return; }
    const response = await route.fetch();
    const body = await response.json();
    body.readiness.checks.publication.recent_individual_receipts = [{ environment: "sandbox" }];
    await route.fulfill({ response, json: body });
  });
  await page.getByRole("button", { name: "Create launch plan", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Plan progress", exact: true })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "1 recent individual provider readback: 1 in sandbox" })).toBeVisible();
  await page.unroute("**/v1/business-launch/plans");
  await expect(page.getByRole("heading", { name: "Launch readiness", exact: true })).toBeVisible();
  await expect(page.getByText("Current status: blocked. A connected store alone does not verify a launch.", { exact: true })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Obtain current payment-provider eligibility and owner KYC status." })).toBeVisible();
  await page.getByRole("button", { name: "Check provider readiness", exact: true }).click();
  await expect(page.getByText("Current status: blocked. A connected store alone does not verify a launch.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Request planning approval", exact: true }).click();
  await navigate(page, "Approval inbox");
  await expect(page.getByRole("heading", { name: "Approve this business launch planning brief", exact: true })).toBeVisible();
  await navigate(page, "Assisted setup");
  await expect(page.getByText("No assistance sessions yet.")).toBeVisible();
  await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(consoleErrors).toEqual([]);
});

test("notification deep links, trial comparison criteria, and readable MFA setup work end to end", async ({ page }, testInfo) => {
  await signInByEmail(page, `deeplink-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Business name", { exact: true }).fill("Deep Link QA Studio");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  const created = await page.evaluate(async () => {
    const sessionJson = await (await fetch("/api/v1/auth/session")).json() as { csrf_token?: string };
    const csrf = sessionJson.csrf_token || document.cookie.split("; ").find(value => value.startsWith("gluons_csrf="))?.split("=")[1];
    if (!csrf) throw new Error("Missing CSRF token");
    const headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf };
    const planRes = await fetch("/api/v1/plans", {
      method: "POST",
      headers,
      body: JSON.stringify({ skill_id: "multichannel_order_entry", goal: "Route order intake cleanly" }),
    });
    const plan = await planRes.json() as { id: string };
    const autoRes = await fetch("/api/v1/automations", {
      method: "POST",
      headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ skill_id: "multichannel_order_entry", name: "Deep Link Order Trial" }),
    });
    const automation = await autoRes.json() as { id: string; version: number };
    await fetch(`/api/v1/automations/${automation.id}/start-trial`, {
      method: "POST",
      headers,
      body: JSON.stringify({ expected_version: automation.version, mode: "shadow" }),
    });
    const eventRes = await fetch(`/api/v1/automations/${automation.id}/events`, {
      method: "POST",
      headers,
      body: JSON.stringify({ source: "manual", source_event_id: `ev-${crypto.randomUUID()}`, payload: { text: "2 cases FISH-1" } }),
    });
    const run = await eventRes.json() as { run_id: string };
    return { planId: plan.id, automationId: automation.id, runId: run.run_id };
  });

  // Check fixed deep links render real views instead of "This page is unavailable"
  await page.goto("/approvals/apr_demo");
  await expect(page.getByRole("heading", { name: "You have the final say.", exact: true })).toBeVisible();

  await page.goto(`/plans/${created.planId}`);
  await expect(page.getByRole("heading", { name: /multichannel order entry/i })).toBeVisible();

  await page.goto(`/skills/multichannel_order_entry`);
  await expect(page.getByRole("heading", { name: "Start with a draft", exact: true })).toBeVisible();

  await page.goto(`/tasks/${created.automationId}/runs/${created.runId}`);
  await expect(page.getByRole("heading", { name: "Every step, accounted for.", exact: true })).toBeVisible();

  await page.goto("/assist/ast_demo");
  await expect(page.getByText("No assistance sessions yet.")).toBeVisible();

  await page.goto("/incidents/inc_demo");
  await expect(page.getByRole("heading", { name: "Incidents and recovery", exact: true })).toBeVisible();

  // Trial Studio sends pass_criteria (min_cases + min_accuracy)
  let trialPayload: Record<string, unknown> | null = null;
  await page.route(`**/v1/automations/${created.automationId}/start-trial`, async route => {
    trialPayload = route.request().postDataJSON() as Record<string, unknown>;
    await route.continue();
  });
  await page.goto(`/automations/${created.automationId}`);
  await page.getByRole("button", { name: "trials", exact: true }).click();
  const first = page.getByRole("group", { name: "Expected case 1" });
  await first.getByLabel("Case name").fill("Order from Harbor Bistro");
  await page.getByRole("button", { name: "Start defined trial", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Give every expected case a name" })).toBeVisible();
  await first.getByLabel("Should be").fill("completed");
  await page.getByRole("button", { name: "Add an expected case" }).click();
  const second = page.getByRole("group", { name: "Expected case 2" });
  await second.getByLabel("Case name").fill("Order from Harbor Bistro");
  await second.getByLabel("Check").selectOption("Asks a person");
  await second.getByLabel("Should be").fill("no");
  await page.screenshot({ path: testInfo.outputPath("trial-form.png"), fullPage: true });
  await page.getByLabel("Minimum labelled cases", { exact: true }).fill("3");
  await page.getByLabel("Minimum accuracy (%)", { exact: true }).fill("90");
  await page.getByRole("button", { name: "Start defined trial", exact: true }).click();
  await expect.poll(() => trialPayload).not.toBeNull();
  expect((trialPayload as unknown as { comparator: { pass_criteria: { min_cases: number; min_accuracy: number } } }).comparator.pass_criteria).toEqual({
    min_cases: 3,
    min_accuracy: 0.9,
  });

  expect((trialPayload as unknown as { comparator: { expected_outcomes: unknown } }).comparator.expected_outcomes).toEqual({
    "Order from Harbor Bistro": { outcome: "completed", would_escalate: false },
  });

  // Check /trials/{id} deep link with the created trial
  const listTrials = await page.evaluate(async () => {
    const res = await fetch("/api/v1/trials");
    return await res.json() as { trials: { id: string }[] };
  });
  await page.goto(`/trials/${listTrials.trials[0].id}`);
  await expect(page.getByRole("heading", { name: `Trial ${listTrials.trials[0].id}`, exact: true })).toBeVisible();

  // Account Security authenticator setup shows readable key + recovery codes list (not raw JsonView)
  await page.goto("/security");
  await page.getByRole("button", { name: "Set up authenticator", exact: true }).click();
  await expect(page.getByText("Setup key:", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy key", exact: true })).toBeVisible();
  await expect(page.getByText("Manual authenticator URI", { exact: true })).toBeVisible();
  await page.route("**/v1/auth/mfa/confirm", route =>
    route.fulfill({ json: { status: "enabled", recovery_codes: ["rec-alpha-1111", "rec-beta-2222"] } }),
  );
  await page.getByLabel("Authenticator code", { exact: true }).fill("123456");
  await page.getByRole("button", { name: "Confirm authenticator", exact: true }).click();
  await expect(page.getByText("Recovery codes (shown once):", { exact: true })).toBeVisible();
  await expect(page.getByText("rec-alpha-1111", { exact: true })).toBeVisible();
});
