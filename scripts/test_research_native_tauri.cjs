const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { createRequire } = require('node:module');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

const requireWeb = createRequire(path.join(__dirname, '../web/package.json'));
const { chromium } = requireWeb('playwright');
const [cdpPort, servicePort, mode, state, previousEvidence] = process.argv.slice(2);
const service = `http://127.0.0.1:${servicePort}`;
const health = '/api/research-edition/health';
const managementUrls = ['https://tauri.localhost/', 'https://tauri.localhost/index.html'];

async function request(route, options) {
  const response = await fetch(service + route, { ...options, signal: AbortSignal.timeout(10000) });
  assert.ok(response.ok, `${route} returned HTTP ${response.status}`);
  return response.json();
}

async function run() {
  const browser = await chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`, { timeout: 20000 });
  const page = browser.contexts().flatMap(context => context.pages())
    .find(candidate => managementUrls.includes(candidate.url()));
  try {
    assert.ok(page, 'Expected a Tauri WebView2 management target');
    await page.waitForURL(url => url.origin === 'https://tauri.localhost' && ['/', '/index.html'].includes(url.pathname));
    await page.waitForLoadState('load');
    const port = page.locator('#port');
    await page.locator('#port:enabled').waitFor();
    await port.fill(servicePort);
    const startedAt = performance.now();
    await page.locator('#start').click();
    await page.locator('#service-board[data-service-ready="true"]').waitFor({ timeout: 180000 });
    assert.equal((await request(health)).status, 'ready');
    const startSeconds = (performance.now() - startedAt) / 1000;

    if (mode === 'seed') {
      await page.locator('[data-client="other"][data-action="connect"]').click();
      await page.locator('#generic-name').fill('msi-upgrade-e2e');
      await page.locator('#generic-prepare').click();
      await page.locator('#generic-connection').waitFor({ timeout: 120000 });
      await page.locator('#harness-close').click();
    }
    let research;
    if (mode === 'seed' || mode === 'verify') {
      const args = ['-m', 'scripts.smoke_research_native_upgrade', '--port', servicePort, '--state', state];
      if (mode === 'verify') args.push('--previous-evidence', previousEvidence);
      const result = execFileSync('python', args, {
        cwd: path.resolve(__dirname, '..'), encoding: 'utf8', timeout: 300000,
      });
      research = JSON.parse(result);
    }

    await page.locator('#stop').click();
    await page.locator('#service-board[data-service-ready="false"]').waitFor({ timeout: 60000 });
    for (let attempt = 0; ; attempt++) {
      const listening = await fetch(service + health, { signal: AbortSignal.timeout(1000) })
        .then(() => true, () => false);
      if (!listening) break;
      assert.ok(attempt < 40, 'Gateway still responds after stopping from the management window');
      await delay(250);
    }

    let exitButton;
    if (mode === 'clean') {
      await page.locator('#show-purge').click();
      await page.locator('#confirmation').fill('DELETE-THIS-INSTANCE');
      exitButton = page.locator('#purge');
    } else {
      await page.locator('#close-behavior').selectOption('quit');
      await page.locator('#close-behavior:enabled').waitFor();
      assert.equal(await page.locator('#close-behavior').inputValue(), 'quit');
      exitButton = page.locator('finboard-window-frame button[data-action="close"]');
    }
    try {
      await exitButton.click();
    } catch (error) {
      if (!page.isClosed()) throw error;
    }
    process.stdout.write(JSON.stringify({ research, start_seconds: startSeconds, stopped: true }));
  } catch (error) {
    if (page && !page.isClosed()) {
      const diagnostics = await page.locator('#result-status').textContent({ timeout: 2000 }).catch(() => null);
      if (diagnostics) console.error(diagnostics);
    }
    throw error;
  } finally {
    if (browser.isConnected()) await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
