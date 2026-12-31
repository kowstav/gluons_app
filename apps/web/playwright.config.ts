import { defineConfig, devices } from "@playwright/test";
import path from "node:path";

const python = process.env.GLUONS_E2E_PYTHON || path.resolve("../../.venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

export default defineConfig({
  testDir: "./tests",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"], ["html", { open: "never" }]],
  use: { baseURL: "http://localhost:3001", trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [
    { name: "desktop", testIgnore: /mvp-tour/, use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 1000 } } },
    { name: "mobile", testIgnore: /mvp-tour/, use: { ...devices["Pixel 7"] } },
    // The investor tour runs once, on an iPhone-sized screen, and saves its screenshots.
    { name: "iphone", testMatch: /mvp-tour/, use: { ...devices["Desktop Chrome"], viewport: { width: 393, height: 852 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true } },
  ],
  webServer: [
    { command: `"${python}" tests/start_api.py`, url: "http://localhost:8001/ready", timeout: 120_000, reuseExistingServer: false },
    { command: "npm run dev -- --port 3001", url: "http://localhost:3001", timeout: 120_000, reuseExistingServer: false, env: { NEXT_PUBLIC_API_URL: "http://localhost:8001", NEXT_PUBLIC_SAME_ORIGIN_API: "true", NEXT_TELEMETRY_DISABLED: "1", GLUONS_APPLE_APP_IDS: "ABCDE12345.com.example.gluons" } },
  ],
});
