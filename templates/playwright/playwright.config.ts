// Playwright configuration of the QA harness web module (build step 7). Harness-managed: `python3 qa.py web setup`
// copies it into the project's automation/playwright/ and overwrites local changes. Every value comes from the environment that the harness wrapper
// (`python3 qa.py web test|validate|probe`, `qa.py suite --platform web`) or the exec-web pane's MCP server sets, so one
// file serves the tests a run writes in its folder and the project's suite: the session (storage state) is passed as a
// path the role never reads (rule 9), the base URL comes from the profile's environments (rule 8).
import { defineConfig, devices } from '@playwright/test';

const env = process.env;
const runTests = env.QA_RUN_DIR ? `${env.QA_RUN_DIR}/automation/playwright/tests` : undefined;

function viewport(value: string | undefined) {
  const match = /^(\d+)x(\d+)$/.exec(value || '');
  return match ? { width: Number(match[1]), height: Number(match[2]) } : { width: 1440, height: 900 };
}

export default defineConfig({
  testDir: env.QA_WEB_TEST_DIR || runTests || './tests',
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
    trace: 'on',
    screenshot: 'on',
    video: 'off',
  },
  projects: [{ name: 'chromium' }],
});
