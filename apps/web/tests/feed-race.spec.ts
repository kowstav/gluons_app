import { expect, test } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

async function mailCode(email: string): Promise<string> {
  const directory = path.resolve(".e2e-mail");
  let latest: { at: string; body: string } | undefined;
  for (const name of await readdir(directory)) {
    const letter = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    if (letter.to === email && letter.subject === "Your Gluons sign-in code" && (!latest || letter.at > latest.at)) {
      latest = letter;
    }
  }
  const code = latest?.body.match(/code is ([0-9]{8})/)?.[1];
  if (!code) throw new Error("Sign-in code email was not found in local outbox.");
  return code;
}

test("Feed drops superseded out-of-order responses cleanly", async ({ page }) => {
  const email = `feed-race-${crypto.randomUUID()}@example.com`;
  await page.goto("/login");
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByRole("button", { name: "Email me a code", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email for an 8-digit code");
  await page.getByLabel("Email code", { exact: true }).fill(await mailCode(email));
  await page.getByRole("button", { name: "Verify and sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Make room for better work.", exact: true })).toBeVisible();

  await page.getByLabel("Business name", { exact: true }).fill("Race Check Studio One");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  // Navigate to Live so we control the exact sequence of Feed mounts / refreshes.
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: "Live", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Live", exact: true })).toBeVisible();

  let requestCount = 0;
  let releaseStale!: () => void;
  const stalePending = new Promise<void>(resolve => { releaseStale = resolve; });
  const now = new Date().toISOString();

  await page.route("**/v1/notifications*", async route => {
    requestCount += 1;
    if (requestCount === 1) {
      await stalePending;
      await route.fulfill({ json: { notifications: [], next_cursor: null } });
      return;
    }
    await route.fulfill({
      json: {
        notifications: [{
          id: "ntf_newer", kind: "order_received", severity: "action", title: "Fresh order after race",
          body: "Must remain visible even when stale request settles later",
          link: "/approvals", read: false, acknowledged: false, escalated: false, created_at: now,
        }],
        next_cursor: null,
      },
    });
  });

  // Mount Feed (fires stale request #1), switch away & back to mount newer request #2.
  const nav = page.getByRole("navigation", { name: "Main navigation" });
  await nav.getByRole("link", { name: "Feed", exact: true }).click();
  await expect.poll(() => requestCount).toBeGreaterThanOrEqual(1);

  // Wait for Live, or two quick clicks become one navigation and Feed never mounts a second time.
  await nav.getByRole("link", { name: "Live", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Live", exact: true })).toBeVisible();
  await nav.getByRole("link", { name: "Feed", exact: true }).click();
  await expect(page.getByRole("button", { name: /Fresh order after race/ })).toBeVisible();

  // Release the delayed stale empty response; it must not overwrite the newer Feed state.
  releaseStale();
  await page.waitForTimeout(150);
  await expect(page.getByRole("button", { name: /Fresh order after race/ })).toHaveCount(1);
});

test("Feed does not render old-business responses after switching businesses", async ({ page }) => {
  const email = `feed-switch-${crypto.randomUUID()}@example.com`;
  await page.goto("/login");
  await page.getByLabel("Email address", { exact: true }).fill(email);
  await page.getByRole("button", { name: "Email me a code", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Check your email for an 8-digit code");
  await page.getByLabel("Email code", { exact: true }).fill(await mailCode(email));
  await page.getByRole("button", { name: "Verify and sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Make room for better work.", exact: true })).toBeVisible();

  await page.getByLabel("Business name", { exact: true }).fill("Race Check Studio One");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  const account = page.locator("details.account-menu");
  await account.locator("summary.social-account").click();
  await page.getByRole("button", { name: "Switch business" }).click();
  await expect(page.getByRole("heading", { name: "Choose your business.", exact: true })).toBeVisible();
  await page.getByLabel("Business name", { exact: true }).fill("Race Check Studio Two");
  await page.getByRole("button", { name: "Create business workspace" }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  const sessionResp = await page.request.get("http://localhost:8001/v1/auth/session");
  const session = await sessionResp.json() as { organizations: { id: string; name: string }[] };
  const orgOne = session.organizations.find(org => org.name === "Race Check Studio One")?.id;
  const orgTwo = session.organizations.find(org => org.name === "Race Check Studio Two")?.id;
  if (!orgOne || !orgTwo) throw new Error("Expected both created organizations in session.");

  // Switch back to Studio One, then intercept /v1/notifications by X-Expected-Organization.
  await account.locator("summary.social-account").click();
  await page.getByRole("button", { name: "Switch business" }).click();
  await page.getByRole("button", { name: /Race Check Studio One/ }).click();
  await expect(page.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  let releaseOrgOne!: () => void;
  const orgOnePending = new Promise<void>(resolve => { releaseOrgOne = resolve; });
  let sawOrgOne = false;
  const now = new Date().toISOString();

  await page.route("**/v1/notifications*", async route => {
    const expectedOrg = route.request().headers()["x-expected-organization"];
    if (expectedOrg === orgOne) {
      sawOrgOne = true;
      await orgOnePending;
      await route.fulfill({
        json: {
          notifications: [{
            id: "ntf_org_one", kind: "order_received", severity: "action", title: "Old business order",
            body: "Belongs to Studio One only", link: "/approvals", read: false, acknowledged: false,
            escalated: false, created_at: now,
          }],
          next_cursor: null,
        },
      });
      return;
    }
    await route.fulfill({
      json: {
        notifications: [{
          id: "ntf_org_two", kind: "order_received", severity: "action", title: "Active Studio Two order",
          body: "Belongs to Studio Two", link: "/approvals", read: false, acknowledged: false,
          escalated: false, created_at: now,
        }],
        next_cursor: null,
      },
    });
  });

  await page.getByRole("button", { name: "Refresh feed" }).click();
  await expect.poll(() => sawOrgOne).toBe(true);

  await account.locator("summary.social-account").click();
  await page.getByRole("button", { name: "Switch business" }).click();
  await page.getByRole("button", { name: /Race Check Studio Two/ }).click();
  await expect(page.getByRole("button", { name: /Active Studio Two order/ })).toBeVisible();

  releaseOrgOne();
  await page.waitForTimeout(150);
  await expect(page.getByRole("button", { name: /Active Studio Two order/ })).toHaveCount(1);
  await expect(page.getByRole("button", { name: /Old business order/ })).toHaveCount(0);
});
