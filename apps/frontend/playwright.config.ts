import { defineConfig, devices } from "@playwright/test";

import { apiBaseUrl } from "./tests/e2e/helpers";

export default defineConfig({
  testDir: "./tests/e2e",
  outputDir: "./.playwright/test-results",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  timeout: 60000,
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: [
    ["list"],
    ["html", { outputFolder: "./.playwright/report", open: "never" }],
  ],
  use: {
    baseURL: "http://localhost:13200",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: "bash -lc 'cd ../.. && npm run e2e:backend'",
      url: `${apiBaseUrl}/health`,
      reuseExistingServer: false,
      timeout: 30000,
    },
    {
      command:
        `bash -lc 'unset npm_config_prefix && source ~/.nvm/nvm.sh || true && nvm use 20 || true && cd ../.. && NEXT_PUBLIC_ENABLE_DEMO_LOGIN=true NEXT_PUBLIC_API_BASE_URL=${apiBaseUrl} npm --workspace apps/frontend run dev -- --hostname 127.0.0.1 --port 13200'`,
      url: "http://localhost:13200/login",
      reuseExistingServer: false,
      timeout: 60000,
    },
  ],
});
