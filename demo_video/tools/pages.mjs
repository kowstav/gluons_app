// Saves the parts of each real page that the video shows, and draws the shirts large enough for a close-up.
import fs from "node:fs"; import { createRequire } from "node:module";
const { chromium } = createRequire(new URL("../../apps/web/package.json", import.meta.url))("@playwright/test");
const browser = await chromium.launch({ channel: "chrome" }), page = await browser.newPage({ viewport: { width: 1440, height: 1536 } }), out = {};
for (const [name, file] of [["live", "18-live"], ["feed", "19-feed"], ["you", "21-you"], ["store", "17-store"], ["start", "01-start"], ["sheet", "14-connect-sheet"]]) {
  await page.setContent(fs.readFileSync(`out/screens/${file}.html`, "utf8"));
  out[name] = await page.evaluate((n) => { document.querySelectorAll(".account-options,.skip-link,.feed-post-detail,script").forEach((e) => e.remove()); return document.querySelector({ store: "main", start: ".c-empty", sheet: ".c-sheet" }[n] ?? ".g-app").outerHTML; }, name);
}
fs.writeFileSync("src/pages.json", JSON.stringify(out, null, 1));
for (const s of ["night_owl", "slow_tide", "day_one"]) { await page.setContent(`<style>body{margin:0}svg{width:1440px;height:1536px;display:block}</style>${fs.readFileSync(`../apps/web/public/store/${s}.svg`, "utf8")}`); await page.screenshot({ path: `public/${s}.png`, omitBackground: true }); }
console.log(Object.entries(out).map(([k, v]) => k + " " + v.length).join(", ")); await browser.close();
