// Measures each message at phone width, so the video can place, scroll and tap them without guessing.
import { createRequire } from "node:module"; import fs from "node:fs";
const require = createRequire(import.meta.url), web = createRequire(new URL("../../apps/web/package.json", import.meta.url));
const esbuild = require("esbuild"), { chromium } = web("@playwright/test");
await esbuild.build({ entryPoints: ["tools/measure.tsx"], bundle: true, platform: "node", format: "cjs", outfile: "./out/measure.cjs", jsx: "transform", logLevel: "error" });
const { parts } = require("../out/measure.cjs");
const browser = await chromium.launch({ channel: "chrome" }), page = await browser.newPage({ viewport: { width: 393, height: 852 } });
await page.setContent(`<style>body{margin:0}</style><style>${fs.readFileSync("src/site.css", "utf8")}</style><div class="scr" style="width:393px"><div class="c-shell" style="display:block"><div class="c-thread" style="gap:0">${parts.map((p) => `<div data-key="${p.key}" class="c-msg c-msg--${p.side ?? "gluons"}">${p.html}</div>`).join("")}</div></div></div>`);
const sizes = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll("[data-key]")].map((e) => { const box = e.getBoundingClientRect(); return [e.dataset.key, {
  x: box.x, w: box.width, h: Math.round(box.height * 100) / 100, taps: Object.fromEntries([...e.querySelectorAll("[data-tap]")].map((t) => { const b = t.getBoundingClientRect(); return [t.dataset.tap, [b.x, b.y - box.y, b.width, b.height].map((v) => Math.round(v * 10) / 10)]; })) }]; })));
fs.writeFileSync("src/sizes.json", JSON.stringify(sizes, null, 1)); console.log(Object.entries(sizes).map(([k, v]) => `${k} ${v.x.toFixed(0)},${v.w.toFixed(0)}x${v.h} ${JSON.stringify(v.taps)}`).join("\n")); await browser.close();
