// Seed of the Playwright test agents (build step 7): the start of every generated test. It opens the environment's
// base URL with the session the harness wrapper passes (rule 9). Generated tests import test and expect from
// ./fixtures like this file and carry `// qa-case: L-<id>` and `// spec:` / `// seed:` header lines.
import { test } from './fixtures';

test.describe('seed', () => {
  test('seed', async ({ page }) => {
    await page.goto('/');
  });
});
