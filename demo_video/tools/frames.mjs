// Draws single frames of a bundled film again: node tools/frames.mjs <site> <folder> <scale> <frame…>
import { renderStill, selectComposition, openBrowser } from "@remotion/renderer"; import path from "node:path"; import fs from "node:fs";
const [, , site, out, scale, ...frames] = process.argv, serveUrl = path.resolve(site), inputProps = { music: false, blur: process.env.BLUR !== "0" }; fs.mkdirSync(out, { recursive: true });
const browserExecutable = process.env.BROWSER ?? path.resolve("tools/chrome.sh"), chromiumOptions = { gl: "angle" }, port = +(process.env.PORT ?? 3130);
const puppeteerInstance = await openBrowser("chrome", { browserExecutable, chromiumOptions }), composition = await selectComposition({ serveUrl, id: "Gluons", inputProps, puppeteerInstance, port });
for (const frame of frames) await renderStill({ composition, serveUrl, frame: +frame, output: path.join(out, `${frame}.png`), scale: +scale, inputProps, puppeteerInstance, port });
console.log("drew", frames.join(" ")); process.exit(0);
