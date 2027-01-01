// Renders one part of the film. Several of these run side by side and are joined afterwards.
import { bundle } from "@remotion/bundler"; import { renderMedia, selectComposition } from "@remotion/renderer"; import path from "node:path";
const [, , serve, out, from, to, scale = "1", blur = "1"] = process.argv;
if (serve === "bundle") { console.log(await bundle({ entryPoint: path.resolve("src/index.tsx"), publicDir: path.resolve("public"), outDir: path.resolve(out) })); process.exit(0); }
const browserExecutable = process.env.BROWSER ?? path.resolve("tools/chrome.sh"), chromiumOptions = { gl: "angle" }, inputProps = { music: false, blur: blur === "1" };
const composition = await selectComposition({ port: +(process.env.PORT ?? 3100), serveUrl: path.resolve(serve), id: "Gluons", inputProps, browserExecutable, chromiumOptions }), start = Date.now();
await renderMedia({ port: +(process.env.PORT ?? 3100), composition, serveUrl: path.resolve(serve), codec: "h264", outputLocation: out, frameRange: [+from, Math.min(+to, composition.durationInFrames - 1)], inputProps, browserExecutable, chromiumOptions, concurrency: +(process.env.TABS ?? 1), scale: +scale, crf: +scale >= 1 ? 13 : 20, imageFormat: "png", muted: true, pixelFormat: "yuv420p", colorSpace: "bt709", x264Preset: "medium" });
console.log(out, "done in", Math.round((Date.now() - start) / 1000), "s"); process.exit(0);
