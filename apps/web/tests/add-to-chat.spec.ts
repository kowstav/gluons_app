import { expect, Page, test } from "@playwright/test";
import { createHash, randomBytes } from "node:crypto";
import { signInAsNewOwner } from "./sign-in";

const API = "http://localhost:8001";
const BACK = "https://assistant.example/callback";

/** What a chat app does when someone adds the address: it registers itself and opens the owner's browser. */
async function chatAppAsks(page: Page, name: string, scope = "gluons.read gluons.plan") {
  const registered = await page.request.post(`${API}/oauth/register`, { data: { client_name: name, redirect_uris: [BACK], grant_types: ["authorization_code", "refresh_token"], response_types: ["code"], token_endpoint_auth_method: "none" } });
  expect(registered.status()).toBe(201);
  const verifier = randomBytes(32).toString("base64url");
  const state = randomBytes(8).toString("hex");
  await page.goto(`${API}/oauth/authorize?${new URLSearchParams({ response_type: "code", client_id: (await registered.json()).client_id, redirect_uri: BACK, state, scope,
    code_challenge: createHash("sha256").update(verifier).digest("base64url"), code_challenge_method: "S256", resource: `${API}/mcp` })}`);
  await expect(page).toHaveURL(/\/assistant-consent\?request_id=/);
  return state;
}

test("an owner adds Gluons to a chat app, sees what it may do, and finds it connected", async ({ page }) => {
  await page.route("https://assistant.example/**", route => route.fulfill({ contentType: "text/html", body: "Back in the chat app" }));
  await signInAsNewOwner(page, "Chat App Test");
  await page.goto("/profile");
  await page.getByRole("region", { name: "Assistants" }).getByRole("link", { name: "Set up", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Add Gluons to your chat" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Your Gluons address" })).toContainText(`${API}/mcp`);
  await expect(page.getByRole("note")).toContainText("runs only on this computer");
  for (const [app, words] of [["Claude", "Use Gluons to build me"], ["Gemini", "Connected Apps"], ["ChatGPT", "Add custom MCP server"]]) {
    await page.getByRole("button", { name: app, exact: true }).click();
    await expect(page.getByRole("list").first()).toContainText(words);
  }
  await expect(page.getByRole("region", { name: "Connected assistants" })).toHaveCount(0);

  const refused = await chatAppAsks(page, "Test Chat");
  await page.getByRole("button", { name: "Don’t allow", exact: true }).click();
  await expect(page.getByText("Back in the chat app")).toBeVisible();
  expect(new URL(page.url()).searchParams.get("error")).toBe("access_denied");
  expect(new URL(page.url()).searchParams.get("state")).toBe(refused);

  const state = await chatAppAsks(page, "Test Chat");
  await expect(page.getByRole("heading", { name: "Let “Test Chat” use Gluons?" })).toBeVisible();
  const main = page.getByRole("main");
  await expect(main).toContainText("For Chat App Test");
  await expect(main).toContainText("See your plans, updates and results");
  await expect(main).not.toContainText("Pause and resume work");
  await expect(main).toContainText("sends you back to assistant.example");
  await page.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(page.getByText("Back in the chat app")).toBeVisible();
  const answer = new URL(page.url()).searchParams;
  expect(answer.get("code")).toBeTruthy();
  expect(answer.get("state")).toBe(state);

  await page.goto("/add-to-chat");
  await expect(page.getByRole("region", { name: "Connected assistants" })).toContainText("Test Chat");
});

test("a consent page with no request, a used one or a name full of markup stays safe and useful", async ({ page }) => {
  await page.route("https://assistant.example/**", route => route.fulfill({ contentType: "text/html", body: "Back in the chat app" }));
  await signInAsNewOwner(page, "Consent Edge Test");
  await page.goto("/assistant-consent");
  await expect(page.getByRole("alert").filter({ hasText: "Start from your chat app" })).toBeVisible();
  await page.getByRole("link", { name: "Add Gluons to your chat", exact: true }).click();
  await expect(page).toHaveURL(/\/add-to-chat$/);
  await chatAppAsks(page, "<img src=x onerror=alert(1)>");
  await expect(page.getByRole("heading", { name: "Let “<img src=x onerror=alert(1)>” use Gluons?" })).toBeVisible();
  const used = page.url();
  await page.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(page.getByText("Back in the chat app")).toBeVisible();
  await page.goto(used);
  await expect(page.getByRole("alert").filter({ hasText: "already used or ran out of time" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Allow", exact: true })).toHaveCount(0);
});
