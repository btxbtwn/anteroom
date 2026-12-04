import { defineConfig, devices } from "@playwright/test";
import { welcomeStorageKey } from "./src/app/welcome";

const apiPort = process.env.ANTEROOM_PORT || "4341";
const webPort = process.env.ANTEROOM_WEB_PORT || "5195";
const baseURL = `http://127.0.0.1:${webPort}`;
// Existing workspace scenarios start after the welcome. Its own suite starts with empty storage.
// IDs are the hosted sandbox's deterministic UUIDs for Alice and Bob.
const workspaceStorage = {
  cookies: [],
  origins: [{
    origin: baseURL,
    localStorage: ["97987af1-605a-5347-925a-fe3ad23d1df9", "06b04fb5-0153-5b9a-bdc8-1fa99fb38ec9"]
      .map((id) => ({ name: welcomeStorageKey(id), value: "1" })),
  }],
};
export default defineConfig({
  testDir: "hosted-e2e",
  testMatch: "**/*.e2e.ts",
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [
    ["list"],
    ...(process.env.GITHUB_ACTIONS === "true" ? [["github"] as [string]] : []),
    ["html", { open: "never", outputFolder: "e2e/report" }],
  ] : "list",
  outputDir: "e2e/results/hosted",
  use: { baseURL, storageState: workspaceStorage, trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "phone", use: { ...devices["iPhone 15"], browserName: "chromium" } },
  ],
  webServer: {
    command: "./scripts/hosted-sandbox.sh",
    env: { ANTEROOM_PORT: apiPort, ANTEROOM_WEB_PORT: webPort },
    url: `http://127.0.0.1:${webPort}/cloud.html`,
    timeout: 120_000,
    gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
  },
});
