// Browser helper of the web module (build step 7), driven by scripts/web.py. Reads one JSON config file (argv[2]),
// prints one JSON result line. Never prints storage state, cookies or request bodies (rule 9).
//   version: the pinned Chromium's version.
//   login:   a headed Chromium with the persistent profile in .local/chromium/<env>/; the tester signs in (password
//            and MFA by hand, rule 9) and closes the window; then the storage state is exported (owner-only file).
//   state:   export the storage state of the persistent profile without a window.
//   smoke:   one page of the environment in a fresh context: status, final host, title, console errors, failed
//            requests and a screenshot (adapted from the original harness's web_smoke.mjs).
import { chmodSync, readFileSync, writeFileSync } from 'node:fs';
import { chromium } from '@playwright/test';

const config = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const MAX_ITEMS = 50;
const clip = (text, length = 300) => (text.length > length ? `${text.slice(0, length - 3)}...` : text);
const stripQuery = (value) => {
  try {
    const url = new URL(value);
    return `${url.origin}${url.pathname}`;
  } catch {
    return String(value).split('?')[0];
  }
};

// The tester closes the window when done. On macOS Chromium keeps running after its last window is closed, so the
// context's close event alone never came (step 7 demo: the login waited the full 1800 s): the last page closing ends it.
function windowClosed(context) {
  return new Promise((resolve) => {
    const check = () => { if (context.pages().length === 0) resolve('window'); };
    context.on('close', () => resolve('context'));
    context.on('page', (page) => page.on('close', check));
    for (const page of context.pages()) page.on('close', check);
  });
}

async function exportState(context, target) {
  const state = await context.storageState();
  writeFileSync(target, JSON.stringify(state), { mode: 0o600 });
  chmodSync(target, 0o600);
  return { cookies: state.cookies.length, origins: state.origins.length };
}

async function main() {
  const result = { command: config.command, error: null };
  if (config.command === 'version') {
    const browser = await chromium.launch({ headless: true });
    result.browser_version = browser.version();
    await browser.close();
    return result;
  }
  if (config.command === 'login' || config.command === 'state') {
    const context = await chromium.launchPersistentContext(config.profile_dir, {
      headless: config.command === 'state',
      viewport: config.command === 'login' ? null : config.viewport,
    });
    if (config.command === 'login') {
      const page = context.pages()[0] || (await context.newPage());
      await page.goto(config.url, { waitUntil: 'domcontentloaded', timeout: config.timeout_ms }).catch(() => {});
      // the tester signs in and closes the window; the profile keeps the session
      if ((await windowClosed(context)) === 'window') {
        result.state = await exportState(context, config.storage_state);
        await context.close();
      } else {
        const again = await chromium.launchPersistentContext(config.profile_dir, { headless: true });
        result.state = await exportState(again, config.storage_state);
        await again.close();
      }
    } else {
      result.state = await exportState(context, config.storage_state);
      await context.close();
    }
    return result;
  }
  if (config.command === 'smoke') {
    const browser = await chromium.launch({ headless: true });
    result.browser_version = browser.version();
    const context = await browser.newContext({ viewport: config.viewport, storageState: config.storage_state || undefined });
    const page = await context.newPage();
    Object.assign(result, { console_errors: [], failed_requests: [], error_responses: [] });
    page.on('console', (message) => {
      if (message.type() === 'error' && result.console_errors.length < MAX_ITEMS) result.console_errors.push(clip(message.text()));
    });
    page.on('requestfailed', (request) => {
      if (result.failed_requests.length < MAX_ITEMS) {
        result.failed_requests.push({ url: stripQuery(request.url()), failure: clip(request.failure()?.errorText || 'failed', 120) });
      }
    });
    page.on('response', (response) => {
      if (response.status() >= 400 && result.error_responses.length < MAX_ITEMS) {
        result.error_responses.push({ url: stripQuery(response.url()), status: response.status() });
      }
    });
    try {
      const response = await page.goto(config.url, { waitUntil: 'load', timeout: config.timeout_ms });
      result.status = response ? response.status() : null;
    } catch (error) {
      result.error = clip(String(error.message || error).split('\n')[0], 200);
    }
    result.final_url = stripQuery(page.url());
    result.title = clip(await page.title().catch(() => ''), 200);
    result.body_text_length = await page.evaluate(() => (document.body?.innerText || '').trim().length).catch(() => 0);
    await page.screenshot({ path: config.screenshot });
    result.screenshot = true;
    if (config.version_url) {
      try {
        const response = await context.request.get(config.version_url, { timeout: 15000, maxRedirects: 0 });
        result.version = { status: response.status(), body: clip(await response.text(), 2000) };
      } catch (error) {
        result.version = { status: null, error: clip(String(error.message || error).split('\n')[0], 200) };
      }
    }
    await browser.close();
    return result;
  }
  throw new Error(`unknown command ${config.command}`);
}

main()
  .then((result) => process.stdout.write(`${JSON.stringify(result)}\n`))
  .catch((error) => {
    process.stdout.write(`${JSON.stringify({ command: config.command, error: clip(String(error.message || error).split('\n')[0], 300) })}\n`);
    process.exitCode = 1;
  });
