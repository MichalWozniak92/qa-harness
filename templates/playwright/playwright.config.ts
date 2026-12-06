// Playwright configuration of the QA harness web module (build step 7). Harness-managed: `python3 qa.py web setup`
// copies it into the project's automation/playwright/ and overwrites local changes. Every value comes from the environment that the harness wrapper
// (`python3 qa.py web test|validate|probe`, `qa.py suite --platform web`) or the exec-web pane's MCP server sets, so one
// file serves the tests a run writes in its folder and the project's suite: the session (storage state) is passed as a
// path the role never reads (rule 9), the base URL comes from the profile's environments (rule 8).
import { defineConfig, devices } from '@playwright/test';
import * as fs from 'node:fs';
import * as path from 'node:path';

// The exec-web pane's MCP server may start without the pane's variables (an MCP client passes only a few to a stdio
// server): `python3 qa.py herdr start` also writes them to .cache/web/exec-web-env.json, and they fill only what is
// missing, so the wrapper's own runs keep their values and the test workers inherit the rest.
const paneFile = path.join(__dirname, '../../.cache/web/exec-web-env.json');
if (!process.env.QA_WEB_TEST_DIR && !process.env.QA_RUN_DIR && fs.existsSync(paneFile)) {
  for (const [key, value] of Object.entries(JSON.parse(fs.readFileSync(paneFile, 'utf8')) as Record<string, string>)) {
    if (!process.env[key]) process.env[key] = value;
  }
}
const env = process.env;
const runTests = env.QA_RUN_DIR ? `${env.QA_RUN_DIR}/automation/playwright/tests` : undefined;

function viewport(value: string | undefined) {
  const match = /^(\d+)x(\d+)$/.exec(value || '');
  return match ? { width: Number(match[1]), height: Number(match[2]) } : { width: 1440, height: 900 };
}

export default defineConfig({
  // Without the wrapper's variables (an MCP server started outside a run) nothing points at the project's tests:
  // the generator's setup fails loudly instead of writing into automation/playwright/tests/.
  testDir: env.QA_WEB_TEST_DIR || runTests || '../../.cache/playwright/no-run-folder',
  outputDir: env.QA_WEB_OUTPUT || '../../.cache/playwright/test-results',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: Number(env.QA_WEB_TIMEOUT_MS || 60000),
  expect: { timeout: Number(env.QA_WEB_EXPECT_TIMEOUT_MS || 10000) },
  reporter: env.QA_WEB_JUNIT
    ? [['list'], ['junit', { outputFile: env.QA_WEB_JUNIT, embedAnnotationsAsProperties: true }]]
    : [['list']],
  use: {
    ...devices['Desktop Chrome'],
    baseURL: env.QA_WEB_BASE_URL,
    storageState: env.QA_WEB_STORAGE_STATE || undefined,
    viewport: viewport(env.QA_WEB_VIEWPORT),
    locale: env.QA_WEB_LOCALE || 'en-GB',
    // The pane's MCP browser runs the seed with the test timeout off: without an action timeout a click on an element
    // under a cookie banner waited 30 minutes in the step 7 demo (and kept the pane busy after its result was written).
    actionTimeout: Number(env.QA_WEB_ACTION_TIMEOUT_MS || 15000),
    navigationTimeout: Number(env.QA_WEB_NAVIGATION_TIMEOUT_MS || 30000),
    trace: 'on',
    screenshot: 'on',
    video: 'off',
  },
  projects: [{ name: 'chromium' }],
});
