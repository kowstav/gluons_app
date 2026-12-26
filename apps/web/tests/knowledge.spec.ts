import { expect, test } from "@playwright/test";
import { signInAsNewOwner } from "./sign-in";

test("an owner can add, correct and remove what Gluons knows", async ({ page }) => {
  await signInAsNewOwner(page, "Fictional Note Goods");
  await page.goto("/knowledge");
  const add = page.locator(".panel", { has: page.getByRole("heading", { name: "Add a note" }) });
  await add.getByLabel("Title").fill("Delivery days");
  await add.getByLabel("What should Gluons know?").fill("We deliver Monday to Friday.\nNever on Sunday.");
  await add.getByLabel("Where it comes from").fill("Owner");
  await add.getByRole("button", { name: "Add it" }).click();
  await expect(add.getByRole("status")).toHaveText("Added.");
  const note = page.locator("details.knowledge-item");
  await note.locator("summary").click();
  await expect(note).toContainText("Only your automations");
  await expect(note).toContainText("From Owner. Version 1, added");
  await note.getByRole("button", { name: "Correct" }).click();
  await note.getByLabel("What should Gluons know?").fill("We deliver Monday to Saturday.");
  await note.getByRole("button", { name: "Save the change" }).click();
  const changed = page.locator("details.knowledge-item");
  // The note stays open, so the owner sees the correction where they made it.
  await expect(changed.getByText("We deliver Monday to Saturday.")).toBeVisible();
  await expect(changed).toContainText("Version 2, changed");
  await changed.getByRole("button", { name: "Who changed it" }).click();
  await expect(changed.getByRole("listitem")).toHaveText([/Version 1 added by/, /Version 2 changed by/]);
  await changed.getByRole("button", { name: "Remove" }).click();
  await changed.getByRole("button", { name: "Remove it" }).click();
  await expect(page.getByText("Nothing here yet.")).toBeVisible();
});
