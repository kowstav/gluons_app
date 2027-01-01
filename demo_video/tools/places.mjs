// Finds where the real buttons and cards sit on each page at phone width.
import fs from "node:fs"; import { createRequire } from "node:module";
const { chromium } = createRequire(new URL("../../apps/web/package.json", import.meta.url))("@playwright/test");
const pages = JSON.parse(fs.readFileSync("src/pages.json", "utf8")), browser = await chromium.launch({ channel: "chrome" }), page = await browser.newPage({ viewport: { width: 393, height: 852 } }), out = {};
const want = { live: [".g-header", ".g-kpi", ".g-needs", ".s-card", ".g-card[aria-label='Running now']", ".g-tabs a:nth-of-type(1)", ".g-tabs a:nth-of-type(2)", ".g-tabs a:nth-of-type(3)"], feed: [".stream-heading", ".feed-post", ".feed-post .s-shots", ".feed-decision .primary", ".feed-post:nth-of-type(2)"], you: [".g-profile", "[aria-label=Connections]", "[aria-label=Assistants]", ".g-advanced"], store: [".s-bar", ".s-brand", ".s-hero", ".s-hero img", ".s-grid", ".s-owner"], sheet: [".c-sheet", ".c-primary", ".g-rows"], start: [".c-empty"] };
for (const [name, list] of Object.entries(want)) {
  await page.setContent(`<style>body{margin:0}</style><style>${fs.readFileSync("src/site.css", "utf8")}</style><div class="scr" style="width:393px;position:relative">${pages[name].replace(/src="\/store\/(\w+)\.svg"/g, "")}</div>`);
  out[name] = await page.evaluate((l) => Object.fromEntries([["height", document.querySelector(".scr").getBoundingClientRect().height], ...l.map((s) => { const b = document.querySelector(s)?.getBoundingClientRect(); return [s, b && [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10)]; })]), list);
}
await page.setContent(`<style>body{margin:0}</style><style>${fs.readFileSync("src/site.css", "utf8")}</style><div class="scr" style="width:393px;position:relative"><header class="c-top"><a class="c-top-icon"><svg width="22" height="22"></svg></a><strong>New chat</strong><span class="c-demo-label">Demo assistant</span></header></div>`);
out.top = await page.evaluate(() => document.querySelector(".c-top").getBoundingClientRect().height);
fs.writeFileSync("src/places.json", JSON.stringify(out, null, 1)); for (const [k, v] of Object.entries(out)) console.log(k, JSON.stringify(v)); await browser.close();
