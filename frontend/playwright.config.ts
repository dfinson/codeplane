import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

// CODEPLANE_E2E_BASE_URL lets a local run target a scratch server on another
// port (for example http://127.0.0.1:18080). CI leaves it unset.
const baseURL = process.env.CODEPLANE_E2E_BASE_URL ?? "http://127.0.0.1:8080";
// Written by global-setup from the server's launch token.
const storageState = path.join(path.dirname(fileURLToPath(import.meta.url)), "e2e", ".auth", "ui-session.json");

export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  timeout: 30_000,
  retries: 0,
  use: {
    baseURL,
    headless: true,
    storageState,
  },
  projects: [
    {
      name: "chromium",
      use: { browserName: "chromium" },
    },
  ],
  webServer: {
    command: "cd .. && . .venv/bin/activate && cpl up --skip-preflight",
    url: `${baseURL}/api/health`,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
