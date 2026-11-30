const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

const requireWeb = createRequire(path.join(__dirname, '../web/package.json'));
const { chromium } = requireWeb('playwright');
const [cdpPort, servicePort, mode, topicId] = process.argv.slice(2);
const service = `http://127.0.0.1:${servicePort}`;
const health = '/api/research-edition/health';
const title = 'Native MSI upgrade verification';

async function request(route, options) {
  const response = await fetch(service + route, { ...options, signal: AbortSignal.timeout(10000) });
  assert.ok(response.ok, `${route} returned HTTP ${response.status}`);
  return response.json();
}

async function run() {
  const browser = await chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`, { timeout: 20000 });
  const page = browser.contexts()[0]?.pages()[0];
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

    let verifiedTopicId;
    if (mode === 'seed' || mode === 'verify') {
      const topic = mode === 'verify'
        ? await request('/api/research/topics/' + encodeURIComponent(topicId))
        : await request('/api/research/topics', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title, question: 'Does a real MSI upgrade preserve this instance?' }),
          });
      assert.equal(topic.title, title);
      assert.match(topic.topic_id, /^RT-/);
      if (mode === 'verify') assert.equal(topic.topic_id, topicId);
      verifiedTopicId = topic.topic_id;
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

    await page.locator('#close-behavior').selectOption('quit');
    await page.locator('#close-behavior:enabled').waitFor();
    assert.equal(await page.locator('#close-behavior').inputValue(), 'quit');
    try {
      await page.locator('finboard-window-frame button[data-action="close"]').click();
    } catch (error) {
      if (!page.isClosed()) throw error;
    }
    process.stdout.write(JSON.stringify({ topic_id: verifiedTopicId, start_seconds: startSeconds, stopped: true }));
  } catch (error) {
    if (page && !page.isClosed()) {
      const diagnostics = await page.locator('#result-status').textContent({ timeout: 2000 }).catch(() => null);
      if (diagnostics) console.error(diagnostics);
    }
    throw error;
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
