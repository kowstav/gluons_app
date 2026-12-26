import { expect, test } from "@playwright/test";
import { signInAsNewOwner } from "./sign-in";

test("a phone can add Gluons to its home screen", async ({ page, request }) => {
  await page.goto("/login");
  const manifest = await (await request.get((await page.locator('link[rel="manifest"]').getAttribute("href"))!)).json();
  expect(manifest).toMatchObject({ display: "standalone", start_url: "/", scope: "/" });
  const icons = manifest.icons as { src: string; sizes: string; type: string; purpose: string }[];
  expect(icons.filter(icon => icon.type === "image/png").map(icon => `${icon.sizes} ${icon.purpose}`)).toEqual(["192x192 any", "512x512 any", "512x512 maskable"]);
  icons.push({ src: (await page.locator('link[rel="apple-touch-icon"]').getAttribute("href"))!, sizes: "180x180", type: "image/png", purpose: "any" });
  for (const icon of icons.filter(item => item.type === "image/png")) {
    const size = await page.evaluate(async src => { const image = new Image(); image.src = src; await image.decode(); return `${image.width}x${image.height}`; }, icon.src);
    expect(size, icon.src).toBe(icon.sizes);
  }
});

test("without a connection it says so, and keeps nothing about the business", async ({ page, context }) => {
  await signInAsNewOwner(page, "Fictional Tunnel Goods");
  await page.evaluate(async () => { await navigator.serviceWorker.register("/sw.js"); await navigator.serviceWorker.ready; });
  await page.goto("/approvals");
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
  const stored = await page.evaluate(async () => (await Promise.all((await caches.keys()).map(async name => (await (await caches.open(name)).keys()).map(item => new URL(item.url).pathname)))).flat());
  expect(stored.sort()).toEqual(["/icon-192.png", "/offline.html"]);
  await context.setOffline(true);
  await page.goto("/approvals");
  await expect(page.getByRole("heading", { name: "No connection" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText("Fictional Tunnel Goods");
  await context.setOffline(false);
  await page.getByRole("link", { name: "Try again" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible();
});
