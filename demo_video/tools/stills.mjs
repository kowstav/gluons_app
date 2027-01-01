// Draws single frames at the given beats, several at a time, to check the picture before a full render.
import { bundle } from "@remotion/bundler"; import { renderStill, selectComposition, openBrowser } from "@remotion/renderer"; import path from "node:path"; import fs from "node:fs";
const [, , out, ...beats] = process.argv; fs.mkdirSync(out, { recursive: true });
const chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const serveUrl = await bundle({ entryPoint: path.resolve("src/index.tsx"), publicDir: path.resolve("public") });
const chromiumOptions = { gl: "angle" }, inputProps = { music: false, blur: process.env.BLUR === "1" };
const browser = await openBrowser("chrome", { browserExecutable: chrome, chromiumOptions });
const composition = await selectComposition({ serveUrl, id: "Gluons", inputProps, puppeteerInstance: browser });
const queue = [...beats]; await Promise.all([0, 1, 2, 3].map(async () => { for (let b; (b = queue.shift()); ) { const frame = Math.min(composition.durationInFrames - 1, Math.round(+b * 60 / 110 * 60)); await renderStill({ composition, serveUrl, frame, output: `${out}/${String((+b).toFixed(2)).padStart(5, "0")}.png`, inputProps, puppeteerInstance: browser, chromiumOptions, scale: +(process.env.SCALE ?? 1), overwrite: true }); } }));
await browser.close({ silent: true }); console.log("drew", beats.length); process.exit(0);
