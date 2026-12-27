import { defineConfig, devices } from "@playwright/test";
import {
  ACCESS_CODE,
  ALLOWS_OWN_CERTIFICATE,
  BASE_URL,
  CONTROL_URL,
  isOwnStack,
} from "./e2e/environment.ts";

/*
 * End-to-end tests: a real browser, the built website, the real backend.
 *
 *     npm run test:e2e        everything in Chromium
 *     npm run test:e2e:all    also in WebKit (Safari) and Firefox
 *
 * Playwright starts an isolated copy of the system by itself, and stops it at the end. If a copy is
 * running already, it uses that one. The development data is never touched. To test another copy,
 * such as the production containers, set E2E_BASE_URL and E2E_ACCESS_CODE.
 */
export default defineConfig({
  testDir: "./e2e",
  outputDir: "./e2e-results/details",
  // Every test starts a demo of its own, so they can run side by side like real visitors. Not more
  // than two, because the whole system runs on the same computer.
  fullyParallel: true,
  workers: 2,
  forbidOnly: !!process.env.CI,
  // A test that passes only at the second attempt has found something. So there is no second one.
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["json", { outputFile: "./e2e-results/results.json" }]],
  // Business rules that must hold for all orders of all tests together.
  globalTeardown: "./e2e/checkGuarantees.ts",
  use: {
    baseURL: BASE_URL,
    ignoreHTTPSErrors: ALLOWS_OWN_CERTIFICATE,
    // What the browser did, step by step. Only kept if a test fails.
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
      testIgnore: /failures\.spec\.ts/,
    },
    {
      // These tests stop servers, so they wait until nobody else needs them.
      name: "failures",
      use: { ...devices["Desktop Chrome"] },
      testMatch: /failures\.spec\.ts/,
      dependencies: ["chromium"],
      workers: 1,
    },
    {
      name: "webkit",
      use: { ...devices["Desktop Safari"] },
      testIgnore: /failures\.spec\.ts/,
    },
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"] },
      testIgnore: /failures\.spec\.ts/,
    },
  ],
  webServer: isOwnStack
    ? {
        command: `uv run python -m load_testing stack --env isolated --access-code ${ACCESS_CODE}`,
        cwd: "..",
        // Answers only after everything else has started.
        url: `${CONTROL_URL}/violations`,
        reuseExistingServer: true,
        timeout: 120_000,
        gracefulShutdown: { signal: "SIGTERM", timeout: 30_000 },
        stdout: "pipe",
      }
    : undefined,
});
