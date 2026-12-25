import { expect, test } from "@playwright/test";
import { enterEmailCode, fitsTheScreen, mailBody, newOwner } from "./support";

test("an owner invites someone, sees the invitation waiting, cancels it and sets an approval limit", async ({ page, browser }, testInfo) => {
  await newOwner(page, "Fictional Team Studio");
  await page.goto("/security");
  const pending = page.getByRole("list", { name: "Pending invitations" }).getByRole("listitem");
  await expect(page.getByText("Nobody is waiting to join.")).toBeVisible();

  const mistake = `mistake-${crypto.randomUUID()}@example.com`;
  await page.getByLabel("Invite by email").fill(mistake);
  await page.getByRole("button", { name: "Send invitation" }).click();
  await expect(pending).toHaveCount(1);
  await expect(pending).toContainText("Invited as viewer");
  await page.getByRole("button", { name: `Cancel invitation for ${mistake}` }).click();
  await expect(page.getByRole("status")).toContainText("no longer works");
  await expect(pending).toHaveCount(0);

  const colleague = `approver-${crypto.randomUUID()}@example.com`;
  await page.getByLabel("Invite by email").fill(colleague);
  await page.getByRole("combobox", { name: "Role", exact: true }).selectOption("approver");
  await page.getByRole("button", { name: "Send invitation" }).click();
  await expect(pending).toContainText("Invited as approver");

  // The invited person has no account and no business. The link has to work for them anyway.
  const link = new URL((await mailBody(colleague, "Join Fictional Team Studio on Gluons")).match(/https?:\S+/)![0]);
  const guest = await browser.newContext({ baseURL: testInfo.project.use.baseURL });
  const invited = await guest.newPage();
  await invited.goto(`${link.pathname}${link.search}`);
  await enterEmailCode(invited, colleague, "Join a business");
  await expect(invited.getByText(colleague)).toBeVisible();
  await invited.getByRole("button", { name: "Accept invitation" }).click();
  await expect(invited.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();

  await page.reload();
  await expect(page.getByText("Nobody is waiting to join.")).toBeVisible();
  const limit = page.getByLabel(`Approval limit for ${colleague}`);
  await expect(limit).toHaveValue("");
  await limit.selectOption({ label: "Up to messages and bookings" });
  await expect(page.getByRole("status")).toContainText("up to messages and bookings");
  await page.reload();
  await expect(limit).toHaveValue("R2");
  await expect(page.getByRole("button", { name: /^Remove owner-/ })).toHaveCount(0);
  await fitsTheScreen(page);
  await page.screenshot({ path: testInfo.outputPath("team.png"), fullPage: true });

  // The approver sees their own limit and cannot raise it.
  await invited.goto("/security");
  await expect(invited.getByText("Approves: up to messages and bookings")).toBeVisible();
  await expect(invited.getByLabel(/Approval limit for/)).toHaveCount(0);
  await expect(invited.getByLabel("Invite by email")).toHaveCount(0);

  await page.getByRole("button", { name: `Remove ${colleague}` }).click();
  await page.getByRole("button", { name: /^Remove approver-/ }).last().click();
  await expect(page.getByRole("status")).toContainText("no longer has access");
  await invited.reload();
  await expect(invited.getByRole("heading", { name: "Trust starts with control." })).toHaveCount(0);
  await guest.close();
});

test("an invitation for another address is refused in words and lets the person switch", async ({ page, browser }, testInfo) => {
  await newOwner(page, "Fictional Handover Shop");
  await page.goto("/security");
  const invitee = `invitee-${crypto.randomUUID()}@example.com`;
  await page.getByLabel("Invite by email").fill(invitee);
  await page.getByRole("button", { name: "Send invitation" }).click();
  await expect(page.getByRole("status")).toContainText("Invitation sent");
  const link = new URL((await mailBody(invitee, "Join Fictional Handover Shop on Gluons")).match(/https?:\S+/)![0]);
  const other = await browser.newContext({ baseURL: testInfo.project.use.baseURL });
  const wrong = await other.newPage();
  await wrong.goto(`${link.pathname}${link.search}`);
  await enterEmailCode(wrong, `someone-else-${crypto.randomUUID()}@example.com`, "Join a business");
  await wrong.getByRole("button", { name: "Accept invitation" }).click();
  await expect(wrong.locator(".onboarding-card").getByRole("alert")).toContainText("invalid or has expired");
  await wrong.getByRole("button", { name: "Use another address" }).click();
  await enterEmailCode(wrong, invitee, "Join a business");
  await wrong.getByRole("button", { name: "Accept invitation" }).click();
  await expect(wrong.getByRole("heading", { name: "Feed", exact: true })).toBeVisible();
  await other.close();
});
