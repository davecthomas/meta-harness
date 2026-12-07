// Created by the meta-harness in run t-66c200a3fff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { defineConfig } from "@playwright/test";

// The browser test (`npm run test:browser`) serves the built console with `vite preview` and answers /v1 from the
// fake world in e2e/world.ts through `page.route`. It needs a Playwright browser (`npx playwright install
// chromium`), so it stays out of `npm test`, which runs in the sandbox image with no browser.
const PORT = 4173;
declare const process: { env: Record<string, string | undefined> };

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.e2e.ts",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: { baseURL: `http://127.0.0.1:${PORT}`, viewport: { width: 1280, height: 800 } },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
  webServer: {
    command: `npm run build && npx vite preview --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: !process.env.CI,
    timeout: 180_000,
  },
});
