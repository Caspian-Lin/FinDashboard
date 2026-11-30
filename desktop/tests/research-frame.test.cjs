const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const bootstrap = readFileSync(path.resolve(__dirname, '../ui/window-frame.js'), 'utf8');
const origin = 'http://127.0.0.1:8376';
const recovery = 'https://tauri.localhost/workbench-unavailable.html';
const recoveryAppearance = { theme: 'light', language: 'en' };

function open(href) {
  const window = {};
  window.top = window;
  const navigations = [];
  const location = {
    href,
    origin: new URL(href).origin,
    replace(next) { navigations.push(next); },
  };
  // Research initialization does not read document or invoke window IPC.
  vm.runInNewContext(`(${bootstrap})(args);`, {
    args: { window: 'research', origin, recovery, recoveryAppearance },
    window,
    location,
  });
  return { appearance: window.finboardDesktopRecoveryAppearance, navigations };
}

test('the research window leaves the browser Web toolbar to the page', () => {
  assert.deepEqual(open(`${origin}/research/topics`), { appearance: undefined, navigations: [] });
});

test('only the exact bundled recovery page receives the desktop appearance', () => {
  assert.deepEqual(open(recovery), { appearance: recoveryAppearance, navigations: [] });
  assert.deepEqual(open(`${recovery}?other=1`), { appearance: undefined, navigations: [] });
  assert.deepEqual(open('chrome-error://chromewebdata/'), { appearance: undefined, navigations: [recovery] });
});
