// Browser tests for web/ (npm run test:e2e). The page loads Relate WASM from the jsdelivr CDN.
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests/e2e",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: "http://127.0.0.1:8799/", trace: "retain-on-failure" },
  webServer: {
    command: "python -m http.server 8799 --bind 127.0.0.1 --directory web",
    url: "http://127.0.0.1:8799/",
    reuseExistingServer: !process.env.CI,
  },
});
