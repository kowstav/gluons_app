import { expect, test } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { GET } from "../src/app/.well-known/apple-app-site-association/route";
import { signInAsNewOwner } from "./sign-in";

const APP = "ABCDE12345.com.example.gluons";

test("Apple can read which app may open this site's links and use its passkeys", async ({ request }) => {
  const answer = await request.get("/.well-known/apple-app-site-association", { maxRedirects: 0 });
  expect(answer.status()).toBe(200);
  expect(answer.headers()["content-type"]).toContain("application/json");
  const { applinks, webcredentials } = await answer.json();
  expect(webcredentials.apps).toEqual([APP]);
  expect(applinks.details).toHaveLength(1);
  expect(applinks.details[0].appIDs).toEqual([APP]);
  const paths = applinks.details[0].components as { "/": string; exclude?: boolean }[];
  // Apple takes the first match, so a page that an owner signs in the browser must come before the pages around it.
  const first = (page: string) => paths.find(item => new RegExp(`^${item["/"].replace(/\*/g, ".*")}$`).test(page));
  for (const page of ["/tasks/tsk_1/policy", "/automations/aut_1/budget"]) expect(first(page)?.exclude, page).toBe(true);
  for (const page of ["/", "/live", "/approvals/apr_1", "/tasks/tsk_1/runs/run_1", "/store/lpl_1"]) expect(first(page), page).toMatchObject({ "/": expect.any(String) });
  for (const page of ["/login", "/security", "/connect/shopify/1", "/reset-password", "/invite", "/setup/1"]) expect(first(page), page).toBeUndefined();
});

test("a site without an app says so, and a malformed app id is never published", async () => {
  const before = process.env.GLUONS_APPLE_APP_IDS;
  try {
    for (const value of [undefined, "", "com.example.gluons", "abcde12345.com.example.gluons", `${APP}/../x`]) {
      if (value === undefined) delete process.env.GLUONS_APPLE_APP_IDS; else process.env.GLUONS_APPLE_APP_IDS = value;
      expect(GET().status, String(value)).toBe(404);
    }
    process.env.GLUONS_APPLE_APP_IDS = ` ${APP}, bad ,ABCDE12345.com.example.gluons.beta`;
    expect((await GET().json()).webcredentials.apps).toEqual([APP, "ABCDE12345.com.example.gluons.beta"]);
  } finally {
    if (before === undefined) delete process.env.GLUONS_APPLE_APP_IDS; else process.env.GLUONS_APPLE_APP_IDS = before;
  }
});

/** Every address the iPhone and Mac app opens in the browser, read from its source so a new one can't be forgotten. */
async function pagesTheAppOpens() {
  const source = path.resolve("../apple/Gluons"), found = new Set<string>();
  for (const name of await readdir(source, { recursive: true })) {
    if (!name.endsWith(".swift")) continue;
    for (const match of (await readFile(path.join(source, name), "utf8")).matchAll(/WebLink\("[^"]+", path: "([^"]+)"\)/g)) found.add(match[1].replace(/\\\([^)]*\)/g, "tsk_none"));
  }
  return [...found].sort();
}

test("every page the app opens here exists", async ({ page }) => {
  const pages = await pagesTheAppOpens();
  expect(pages).toEqual(expect.arrayContaining(["/", "/connections", "/forgot-password", "/security"]));
  await page.goto("/forgot-password");
  await expect(page.getByRole("heading", { name: "Get back in" })).toBeVisible();
  await signInAsNewOwner(page, "Fictional Harbor Links");
  const missing = page.getByText("This page is unavailable");
  // The app once linked to this one. It shows what a missing page looks like, so the loop below can notice one.
  await page.goto("/team");
  await expect(missing).toBeVisible();
  for (const address of pages.filter(item => item !== "/forgot-password")) {
    await page.goto(address);
    await expect(page.getByRole("main"), address).toBeVisible();
    await expect(page.getByRole("main").getByRole("heading").or(page.getByRole("alert")).first(), address).toBeVisible();
    await expect(missing, address).toHaveCount(0);
  }
});
