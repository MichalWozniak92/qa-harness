// Automated Figma frame export through a Chromium window (build step 7), driven by scripts/figma_export.py. Runs only
// with `figma_export: automated` and the Figma organization owner's written consent recorded in the profile (Figma's
// acceptable use policy forbids programmatic access without explicit permission; brief section 10). The tester signs
// in in the window of `login`; the persistent profile in .local/chromium/figma/ keeps the session.
// Reads one JSON config file (argv[2]), prints one JSON result line. Never prints cookies or tokens.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { chromium } from '@playwright/test';

// The only place the export depends on Figma's interface (brief section 10: checked on the first project).
const SELECTORS = {
  canvas: 'canvas',
  exportShortcut: 'Shift+Meta+E', // Export... for the current selection (a frame link selects its node)
  exportDialogButton: 'role=dialog >> role=button[name=/^Export/]',
  zoomToSelection: 'Shift+2',
};

const config = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const clip = (text, length = 200) => (text.length > length ? `${text.slice(0, length - 3)}...` : text);

async function exportFrame(page, frame) {
  await page.goto(frame.url, { waitUntil: 'domcontentloaded', timeout: config.timeout_ms });
  await page.locator(SELECTORS.canvas).first().waitFor({ state: 'visible', timeout: config.timeout_ms });
  await page.waitForTimeout(config.settle_ms); // the canvas renders after the page loads; a helper, not a test
  try {
    await page.keyboard.press(SELECTORS.exportShortcut);
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 20000 }),
      page.locator(SELECTORS.exportDialogButton).first().click({ timeout: 10000 }),
    ]);
    const target = join(config.inbox, `${frame.name}.png`);
    await download.saveAs(target);
    return { name: frame.name, file: target, accuracy: 'export' };
  } catch (error) {
    await page.keyboard.press('Escape').catch(() => {});
    await page.keyboard.press(SELECTORS.zoomToSelection).catch(() => {});
    await page.waitForTimeout(1000);
    const target = join(config.inbox, `${frame.name}__screenshot.png`);
    await page.locator(SELECTORS.canvas).first().screenshot({ path: target });
    return { name: frame.name, file: target, accuracy: 'screenshot', reason: clip(String(error.message || error).split('\n')[0]) };
  }
}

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

async function main() {
  const headless = config.command !== 'login';
  const context = await chromium.launchPersistentContext(config.profile_dir, {
    headless, acceptDownloads: true, viewport: headless ? { width: 1600, height: 1000 } : null,
  });
  const page = context.pages()[0] || (await context.newPage());
  if (config.command === 'login') {
    await page.goto('https://www.figma.com/login', { waitUntil: 'domcontentloaded' }).catch(() => {});
    if ((await windowClosed(context)) === 'window') await context.close();
    return { command: 'login', signed_in: 'the tester closed the window' };
  }
  const frames = [];
  for (const frame of config.frames) {
    try {
      frames.push(await exportFrame(page, frame));
    } catch (error) {
      frames.push({ name: frame.name, error: clip(String(error.message || error).split('\n')[0]) });
    }
  }
  await context.close();
  return { command: 'export', frames };
}

main()
  .then((result) => process.stdout.write(`${JSON.stringify(result)}\n`))
  .catch((error) => {
    process.stdout.write(`${JSON.stringify({ error: clip(String(error.message || error).split('\n')[0]) })}\n`);
    process.exitCode = 1;
  });
