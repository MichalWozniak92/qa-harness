// Fixtures of the QA harness web module (build step 7). Harness-managed: `python3 qa.py web setup` and `qa.py web spec`
// copy this file from the template. Every generated and promoted test imports `test` and `expect` from here, as the
// seed does:
// - navigation guard: a main-frame navigation to a host outside the environment's base URL host and the profile's
//   web.allowed_hosts is aborted and noted (rule 8: never production, brief section 4: hosts from the list);
// - mutation: QA_WEB_MUTATION (JSON {url, status, body, contentType}) answers matching requests for the mutation probe
//   of gate 17, so a test whose assertion does not depend on the data survives it;
// - evidence: after the test body the accessibility snapshot of the page is saved next to the trace and the screenshot
//   (gate 27: the asserted text in the accessibility tree).
import { test as base, expect } from '@playwright/test';
import * as fs from 'node:fs';

const env = process.env;

function allowedHost(host: string): boolean {
  const base = env.QA_WEB_BASE_URL ? new URL(env.QA_WEB_BASE_URL).hostname : '';
  const extra = (env.QA_WEB_ALLOWED_HOSTS || '').split(',').map((h: string) => h.trim()).filter(Boolean);
  return [base, ...extra].some((allowed) => allowed && (host === allowed || host.endsWith(`.${allowed}`) || host.includes(allowed)));
}

export const test = base.extend({
  page: async ({ page }, use, testInfo) => {
    await page.route('**/*', async (route) => {
      const request = route.request();
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) {
        const url = new URL(request.url());
        if (/^https?:$/.test(url.protocol) && !allowedHost(url.hostname)) {
          testInfo.annotations.push({ type: 'qa-blocked-navigation', description: url.origin });
          await route.abort('blockedbyclient');
          return;
        }
      }
      await route.fallback();
    });
    if (env.QA_WEB_MUTATION) {
      const mutation = JSON.parse(env.QA_WEB_MUTATION);
      await page.route(mutation.url, async (route) => {
        testInfo.annotations.push({ type: 'qa-mutation', description: mutation.url });
        await route.fulfill({
          status: mutation.status || 200,
          contentType: mutation.contentType || 'application/json',
          body: typeof mutation.body === 'string' ? mutation.body : JSON.stringify(mutation.body ?? {}),
        });
      });
    }
    await use(page);
    try {
      const snapshot = await page.locator('body').ariaSnapshot({ timeout: 5000 });
      const file = testInfo.outputPath('aria-snapshot.yml');
      fs.writeFileSync(file, snapshot);
      await testInfo.attach('aria-snapshot', { path: file, contentType: 'text/yaml' });
    } catch {
      // a closed page has no snapshot; the screenshot and the trace remain
    }
  },
});

export { expect };
