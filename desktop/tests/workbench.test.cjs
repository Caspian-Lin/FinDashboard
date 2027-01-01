const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ui = path.join(__dirname, '..', 'ui');
const source = readFileSync(path.join(ui, 'app.js'), 'utf8');
const page = readFileSync(path.join(ui, 'index.html'), 'utf8');

function element(id) {
  return {
    id, value: '', dataset: {}, handlers: {}, children: [],
    setAttribute() {}, removeAttribute() {}, focus() {},
    select() { this.selected = true; },
    replaceChildren(...children) { this.children = children; },
    append(...values) {
      for (const value of values) {
        if (typeof value === 'string') this.textContent = (this.textContent ?? '') + value;
        else this.children.push(value);
      }
    },
    querySelectorAll(selector) {
      return this.children.flatMap((child) => [
        ...(selector === '[data-client]' && child.dataset.client ? [child] : []),
        ...child.querySelectorAll(selector),
      ]);
    },
    showModal() { this.open = true; },
    close() { this.open = false; this.handlers.close(); },
    addEventListener(type, listener) { this.handlers[type] = listener; },
  };
}

async function loadWorkbench({
  storage = new Map(), running = true, installed = true, installReply, clipboardDenied = false, sourceDiagnostic, connection,
  profiles = [], clients = [], installations = [], repair, runtime = 'windows-native', includeStopStatus = true,
  manual = {}, generic = [], defaultWorkspace = 'C:/Users/Test/Documents/FinDashboard Research',
} = {}) {
  const nodes = new Map(Array.from(page.matchAll(/\bid="([^"]+)"/g), ([, id]) => [id, element(id)]));
  nodes.get('workbench-target').value = 'in_app';
  let workspace = defaultWorkspace;
  const calls = [];
  const copies = [];
  let port = 8376;
  let launchError;
  let language = 'zh';
  let onLanguageChange;
  let statusGate;
  const snapshot = () => ({
    running, installed, phase: installed ? 'ready' : 'absent', has_instance: installed,
    project: 'C:/test/research', repair, runtime, port, dsh_profiles: profiles, clients,
    installed_harnesses: installations, manual_configured: manual, generic_clients: generic,
    workspace_default: defaultWorkspace, workspace_root: workspace,
  });
  vm.runInNewContext(source, {
    document: {
      querySelectorAll(selector) { return selector === '[id]' ? Array.from(nodes.values()) : []; },
      createElement: element, createTextNode: (text) => text,
    },
    window: {
      addEventListener() {},
      finboardDesktopPreferences: {
        text: (copy) => typeof copy === 'string' ? copy : copy?.[language],
        appearance: () => ({ theme: 'dark', language }),
        refreshCopy(listener) { onLanguageChange = listener; },
      },
      __TAURI__: { core: {
        Channel: class {},
        invoke: async (command, args) => {
          if (command === 'desktop_window_action') {
            if (args.action !== 'get_close_to_tray') storage.set('close-to-tray', String(args.action === 'set_close_to_tray'));
            return storage.get('close-to-tray') !== 'false';
          }
          calls.push([command, args]);
          if (command === 'desktop_open_workbench') {
            const error = running ? launchError : '研究服务尚未就绪，请启动后重试。';
            return {
              status: snapshot(),
              address: !error && args.action === 'address' ? `http://127.0.0.1:${port}/` : null,
              error,
            };
          }
          if (args.operation.kind.startsWith('source_')) {
            return { exit_code: 0, elapsed_seconds: 0, command: 'source-operation', source: sourceDiagnostic };
          }
          if (args.operation.kind === 'client_config') {
            return { exit_code: 0, elapsed_seconds: 0, command: 'desktop-client-config', connection };
          }
          if (args.operation.kind === 'workspace_save') {
            workspace = args.operation.path ?? defaultWorkspace;
            return { exit_code: 0, elapsed_seconds: 0, command: 'desktop-workspace-set' };
          }
          if (args.operation.kind === 'stop') {
            running = false;
            if (!includeStopStatus) return { exit_code: 0, elapsed_seconds: 0, command: 'stop' };
          }
          if (args.operation.kind === 'install') {
            if (installReply) return installReply;
            installed = true;
            running = true;
            port = args.operation.port;
          }
          await statusGate;
          return {
            exit_code: 0, elapsed_seconds: 0, command: 'status',
            status: snapshot(),
          };
        },
      } },
    },
    localStorage: {
      getItem(key) { return storage.get(key); },
      setItem(key, value) { storage.set(key, value); },
    },
    navigator: { clipboard: {
      async writeText(address) {
        if (clipboardDenied) throw new Error('clipboard denied');
        copies.push(address);
      },
    } },
    location: { hash: '' },
  });
  await new Promise(setImmediate);
  return {
    calls, copies, nodes,
    setPort(value) { port = value; },
    setRunning(value) { running = value; },
    setLanguage(value) { language = value; onLanguageChange(); },
    pauseStatus() {
      let release;
      statusGate = new Promise((resolve) => { release = resolve; });
      return release;
    },
    rejectLaunch(message) { launchError = message; },
    openClient(name, action) {
      const control = nodes.get('harness-rows').querySelectorAll('[data-client]')
        .find(({ dataset }) => dataset.client === name && dataset.action === action);
      control.handlers.click();
    },
    click(id) {
      const element = nodes.get(id);
      if (!element.disabled) return element.handlers.click();
    },
  };
}

test('the Windows installation probe recognizes both languages before setup and restart only', async () => {
  const probe = readFileSync(path.join(__dirname, '..', '..', 'scripts', 'invoke_research_native_tauri_uia.ps1'), 'utf8');
  // Read the UIA name filters so a label change cannot silently strand the installer.
  const names = match => new Set(Array.from(match[1].matchAll(/'([^']+)'/g), entry => entry[1]));
  const states = names(probe.match(/\$knownStartStates\s*=\s*@\(([^)]*)\)/));
  const buttons = names(probe.match(/\$startNames\s*=\s*@\(([^)]*)\)/));
  for (const installed of [false, true]) {
    const session = await loadWorkbench({ installed, running: false });
    const node = id => session.nodes.get(id);
    const check = canStart => {
      for (const language of ['zh', 'en']) {
        session.setLanguage(language);
        const state = node('service-state').textContent;
        assert.equal(states.has(state), canStart, state);
        assert.equal(node('start').disabled, !canStart);
        if (canStart) assert.ok(buttons.has(node('start').textContent), node('start').textContent);
      }
    };
    check(true);
    const release = session.pauseStatus();
    const pending = node('service-form').handlers.submit({ preventDefault() {} });
    check(false);
    release();
    await pending;
    check(false);
  }
});

test('first launch waits for its receipt, respects preferences and never opens twice', async () => {
  const session = await loadWorkbench({ installed: false, running: false });
  const node = id => session.nodes.get(id);
  assert.equal(node('start').textContent, '初始化并打开工作台');
  session.setLanguage('en');
  assert.equal(node('start').textContent, 'Set up and open workspace');
  node('workbench-target').value = 'browser';
  node('workbench-target').handlers.change();
  const release = session.pauseStatus();
  const submit = () => node('service-form').handlers.submit({ preventDefault() {} });
  const first = submit();
  await submit();
  assert.equal(node('start').disabled, true);
  assert.equal(session.calls.filter(([, args]) => args.operation?.kind === 'install').length, 1);
  assert.equal(session.calls.filter(([kind]) => kind === 'desktop_open_workbench').length, 0);
  release();
  await first;
  assert.deepEqual(session.calls.filter(([kind]) => kind === 'desktop_open_workbench')
    .map(([, args]) => args.action), ['browser']);
  assert.equal(node('startup-feedback').hidden, true);
  assert.equal(node('instance-directory').textContent, 'C:/test/research');
  assert.equal(node('start').disabled, true);
});

test('show only verified startup counts in the main panel and preserve the language choice', async () => {
  for (const installed of [true, false]) {
    const s = await loadWorkbench({ installed, running: false });
    const node = id => s.nodes.get(id);
    const release = s.pauseStatus();
    const pending = node('service-form').handlers.submit({ preventDefault() {} });
    const channel = s.calls.find(([, args]) => args.operation?.kind === 'install')[1].onProgress;
    const send = startup => channel.onmessage({ stream: 'startup', line: '', startup });
    const files = (component, verified, total) => send({ stage: 'copy', component, verified, total });
    assert.equal(node('service-state').textContent, '启动中');
    assert.equal(node('running-progress').hidden, true);
    assert.equal(node('service-detail').hidden, true);
    assert.match(node('startup-wait').textContent, installed ? /就绪后可打开/ : /自动打开/);
    send({ stage: 'verifying' });
    assert.match(node('startup-feedback').textContent, /检查安装文件/);
    assert.equal(node('startup-files').hidden, true);
    channel.onmessage({ stream: 'stdout', line: 'private diagnostic', startup: { stage: 'checking' } });
    assert.doesNotMatch(node('startup-feedback').textContent, /private|本机服务状态/);
    for (const component of ['database', 'service', 'dependencies', 'tools', 'sandbox']) {
      files(component, 0, 120);
      assert.equal(node('startup-files').value, 0);
      files(component, 17, 120);
      assert.equal(node('startup-files').hidden, false);
      assert.equal(node('startup-files').max, 120);
      assert.match(node('startup-count').textContent, /已核验 17 \/ 120/);
      files(component, 16, 120);
      files(component, 98, 100);
      files(component, -1, 120);
      files(component, 121, 120);
      files(component, 12.5, 120);
      files('__proto__', 1, 120);
      send({ stage: 'unexpected data' });
      assert.equal(node('startup-files').value, 17);
    }
    s.setLanguage('en');
    assert.match(node('startup-feedback').textContent, /isolated research environment/);
    assert.match(node('startup-count').textContent, /Verified 17 \/ 120/);
    files('sandbox', 120, 120);
    assert.equal(node('open-workbench').disabled, true);
    for (const stage of ['initializing', 'database', 'migration', 'gateway', 'worker', 'checking']) {
      send({ stage });
      assert.equal(node('startup-files').hidden, true);
      assert.equal(node('startup-count').hidden, true);
      assert.equal(node('open-workbench').disabled, true);
    }
    assert.match(node('startup-feedback').textContent, /Confirming local service/);
    release();
    await pending;
    assert.equal(node('startup-feedback').hidden, true);
    assert.equal(node('startup-wait').hidden, true);
    assert.equal(node('service-state').textContent, 'Service ready');
    assert.equal(node('service-detail').hidden, false);
    assert.equal(s.calls.filter(([kind]) => kind === 'desktop_open_workbench').length, installed ? 0 : 1);
    files('tools', 4, 80);
    assert.equal(node('startup-files').hidden, true);
    assert.equal(node('service-state').textContent, 'Service ready');
  }
});

test('late counts cannot replace a later attempt, and errors retain actionable startup context', async () => {
  const s = await loadWorkbench({ installed: false, running: false, installReply: { exit_code: 1, elapsed_seconds: 1 } });
  const node = id => s.nodes.get(id);
  const start = () => node('service-form').handlers.submit({ preventDefault() {} });
  const latest = () => s.calls.filter(([, args]) => args.operation?.kind === 'install').at(-1)[1].onProgress;
  const first = start();
  const old = latest();
  const files = { stream: 'startup', startup: { stage: 'copy', component: 'service', verified: 4, total: 11 } };
  old.onmessage(files);
  await first;
  assert.match(node('startup-feedback').textContent, /研究服务组件.*磁盘空间/);
  assert.equal(node('startup-files').hidden, true);
  const second = start();
  latest().onmessage({ stream: 'startup', startup: { stage: 'migration' } });
  old.onmessage(files);
  assert.match(node('startup-feedback').textContent, /数据结构/);
  latest().onmessage({ stream: 'startup', startup: { stage: 'restoring' } });
  latest().onmessage(files);
  await second;
  assert.match(node('startup-feedback').textContent, /数据结构.*保留原数据/);
  s.setLanguage('en');
  assert.match(node('startup-feedback').textContent, /Keep your existing data/);
  const third = start();
  latest().onmessage({ stream: 'stderr', line: 'desktop_port_in_use' });
  await third;
  assert.match(node('startup-feedback').textContent, /port is in use/);
  assert.equal(node('port-settings').hidden, false);
  assert.equal(node('startup-wait').hidden, true);
  assert.equal(s.calls.filter(([kind]) => kind === 'desktop_open_workbench').length, 0);
});

test('a failed, missing or stale start receipt never launches an unconfirmed workspace', async () => {
  const status = { installed: true, running: true, phase: 'ready', port: 8376, runtime: 'windows-native' };
  for (const installReply of [
    { exit_code: 1, status }, { exit_code: 0 }, { exit_code: 0, status: { ...status, port: 9345 } },
    { exit_code: 0, status: { ...status, running: false } },
  ]) {
    const session = await loadWorkbench({
      running: false, installed: false, installReply: { elapsed_seconds: 0, ...installReply },
    });
    await session.nodes.get('service-form').handlers.submit({ preventDefault() {} });
    assert.equal(session.calls.filter(([kind]) => kind === 'desktop_open_workbench').length, 0);
    assert.equal(session.nodes.get('port-settings').hidden, false);
    assert.equal(session.nodes.get('startup-feedback').dataset.error, 'true');
    assert.match(session.nodes.get('startup-feedback').textContent, /端口/);
  }
});

test('setup failure to open leaves the confirmed service available and exposes recovery', async () => {
  const session = await loadWorkbench({ running: false, installed: false });
  session.rejectLaunch('无法打开研究工作台，请检查 WebView2。');
  await session.nodes.get('service-form').handlers.submit({ preventDefault() {} });
  assert.equal(session.nodes.get('open-workbench-alternate').disabled, false);
  assert.match(session.nodes.get('workbench-status').textContent, /WebView2/);
  assert.equal(session.nodes.get('service-state').textContent, '服务就绪');
});

test('maintenance keeps a separate confirmation and documents the local recovery scope', async () => {
  const session = await loadWorkbench();
  const node = id => session.nodes.get(id);
  await session.click('show-purge');
  assert.equal(node('purge').disabled, true);
  node('confirmation').value = 'DELETE-THIS-INSTANCE';
  node('confirmation').handlers.input();
  assert.equal(node('purge').disabled, false);
  await session.click('cancel-purge');
  assert.equal(node('purge').disabled, true);
  assert.equal(session.calls.some(([, args]) => args.operation?.kind.startsWith('uninstall')), false);
  assert.match(page, /同一渠道/);
  assert.match(page, /关闭工作台不停止服务/);
  session.setLanguage('en');
  assert.match(node('preserve-hint').textContent, /Keep research data/);
  assert.match(node('purge-hint').textContent, /Delete this instance/);
});

test('defaults to in-app opening and keeps the saved browser preference on reload', async () => {
  const storage = new Map();
  const session = await loadWorkbench({ storage });
  await session.click('open-workbench');
  assert.equal(session.calls.at(-1)[1].action, 'in_app');
  assert.equal(session.calls.at(-1)[1].appearance.theme, 'dark');
  assert.equal(session.calls.at(-1)[1].appearance.language, 'zh');

  session.nodes.get('workbench-target').value = 'browser';
  session.nodes.get('workbench-target').handlers.change();
  const reloaded = await loadWorkbench({ storage });
  await reloaded.click('open-workbench');
  assert.equal(reloaded.calls.at(-1)[1].action, 'browser');
  assert.equal(reloaded.calls.at(-1)[1].appearance, undefined);
  await reloaded.click('open-workbench-alternate');
  assert.equal(reloaded.calls.at(-1)[1].action, 'in_app');
});

test('copies the fresh native address and offers a selected address on clipboard denial', async () => {
  const session = await loadWorkbench();
  session.nodes.get('port').value = '9183';
  await session.click('copy-workbench-address');
  assert.equal(session.nodes.get('port').value, '9183');
  session.setPort(9184);
  await session.click('copy-workbench-address');
  assert.deepEqual(session.copies, ['http://127.0.0.1:8376/', 'http://127.0.0.1:9184/']);
  assert.equal(session.nodes.get('port').value, '9184');
  assert.match(session.nodes.get('service-detail').textContent, /127\.0\.0\.1:9184/);
  const denied = await loadWorkbench({ clipboardDenied: true });
  await denied.click('copy-workbench-address');
  assert.equal(denied.nodes.get('workbench-address').value, 'http://127.0.0.1:8376/');
  assert.equal(denied.nodes.get('workbench-address').selected, true);
  assert.equal(denied.nodes.get('service-state').textContent, '服务就绪');
  assert.match(denied.nodes.get('workbench-status').textContent, /剪贴板不可用/);
});

test('stopped services disable the workbench and native launch errors stay actionable', async () => {
  const stopped = await loadWorkbench({ running: false });
  await stopped.click('open-workbench');
  assert.equal(stopped.calls.length, 1);
  const ready = await loadWorkbench();
  ready.rejectLaunch('请检查默认浏览器，或复制工作台地址。');
  await ready.click('open-workbench-alternate');
  assert.match(ready.nodes.get('workbench-status').textContent, /复制工作台地址/);
  assert.equal(ready.nodes.get('workbench-status').dataset.error, 'true');
  assert.equal(ready.nodes.get('service-state').textContent, '服务就绪');
});

test('native research can start without Docker and shows the native uninstall scope', async () => {
  const session = await loadWorkbench({ running: false });
  assert.equal(session.nodes.get('start').disabled, false);
  assert.match(session.nodes.get('preserve-hint').textContent, /解除客户端接入，保留研究数据/);
  assert.match(session.nodes.get('purge-hint').textContent, /管理台会关闭/);
  session.nodes.get('service-form').handlers.submit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(session.calls.some(([, args]) => args.operation?.kind === 'install'), true);
  assert.match(session.nodes.get('service-detail').textContent, /Windows 原生服务/);
});

test('a failed live probe updates both panels and refresh clears the message on the same port', async () => {
  const session = await loadWorkbench();
  session.setRunning(false);
  await session.click('copy-workbench-address');
  assert.deepEqual(session.copies, []);
  assert.equal(session.nodes.get('service-state').textContent, '已停止');
  assert.match(session.nodes.get('workbench-status').textContent, /尚未就绪/);
  assert.equal(session.nodes.get('open-workbench').disabled, true);
  assert.equal(session.nodes.get('workbench-status').dataset.error, 'true');

  await session.click('refresh');
  assert.equal(session.nodes.get('open-workbench').disabled, true);
  session.setRunning(true);
  await session.click('refresh');
  assert.equal(session.nodes.get('port').value, '8376');
  assert.equal(session.nodes.get('service-state').textContent, '服务就绪');
  assert.match(session.nodes.get('workbench-status').textContent, /可以打开工作台/);
  assert.equal(session.nodes.get('workbench-status').dataset.error, 'false');
  await session.click('open-workbench');
  assert.match(session.nodes.get('workbench-status').textContent, /已在应用内打开/);
});

test('stop and restart clear the old address and use the new service port', async () => {
  const session = await loadWorkbench({ clipboardDenied: true });
  await session.click('copy-workbench-address');
  assert.equal(session.nodes.get('workbench-address').hidden, false);
  const beforeStop = session.calls.length;
  await session.click('stop');
  assert.deepEqual(session.calls.slice(beforeStop).map(([, args]) => args.operation.kind), ['stop']);
  assert.equal(session.nodes.get('service-state').textContent, '已停止');
  assert.equal(session.nodes.get('workbench-address').hidden, true);
  assert.equal(session.nodes.get('copy-workbench-address').disabled, true);

  const beforeRestart = session.calls.length;
  session.nodes.get('port').value = '9184';
  session.nodes.get('service-form').handlers.submit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.deepEqual(session.calls.slice(beforeRestart).map(([, args]) => args.operation.kind), ['install']);
  assert.equal(session.nodes.get('service-state').textContent, '服务就绪');
  await session.click('copy-workbench-address');
  assert.equal(session.nodes.get('workbench-address').value, 'http://127.0.0.1:9184/');
});

test('refreshes the service state when the stop result does not include a native snapshot', async () => {
  const session = await loadWorkbench({ includeStopStatus: false });
  const beforeStop = session.calls.length;
  await session.click('stop');
  assert.deepEqual(session.calls.slice(beforeStop).map(([, args]) => args.operation.kind), ['stop', 'status']);
  assert.equal(session.nodes.get('service-state').textContent, '已停止');
  assert.equal(session.nodes.get('start').disabled, false);
});

test('a native diagnostic retains its help text in both languages', async () => {
  const repair = 'The selected port is already occupied.';
  const session = await loadWorkbench({ running: false, repair });
  assert.match(session.nodes.get('service-detail').textContent, /运行诊断/);
  session.setLanguage('en');
  assert.match(session.nodes.get('service-detail').textContent, /Open Diagnostics/);
  assert.match(session.nodes.get('log').textContent, /selected port is already occupied/);
  assert.equal(session.calls.length, 1);
});

test('changing languages while an operation is pending does not restore old result metadata', async () => {
  const session = await loadWorkbench();
  const metadata = session.nodes.get('result-meta');
  assert.match(metadata.textContent, /退出码 0/);
  const release = session.pauseStatus();
  const refresh = session.click('refresh');
  assert.equal(metadata.textContent, '');
  session.setLanguage('en');
  assert.equal(metadata.textContent, '');
  release();
  await refresh;
  assert.match(metadata.textContent, /Exit code 0/);
});

test('Tushare permission probe displays named outcomes without exposing credentials', async () => {
  const session = await loadWorkbench({ sourceDiagnostic: {
    saved: false, restart: 'not_requested',
    capabilities: {
      daily: 'available', adj_factor: 'permission_denied', index_daily: 'connection_failed',
      daily_basic: 'quota_exhausted', fina_indicator: 'coverage_insufficient',
    },
  } });
  await session.click('source-probe');
  const labels = session.nodes.get('source-capabilities').children.map((node) => node.textContent);
  assert.deepEqual(Array.from(labels), [
    '股票日线', '可用', '复权因子', '权限不足', '指数日线', '网络或服务不可用',
    '每日指标', '已达配额', '财务指标', '样本无数据',
  ]);
  assert.equal(session.nodes.get('source-details').open, true);
});

test('Tushare configuration distinguishes a saved credential from a failed restart', async () => {
  const session = await loadWorkbench({ sourceDiagnostic: {
    saved: true, restart: 'failed', capabilities: { daily: 'available', trade_cal: 'available' },
  } });
  const input = session.nodes.get('source-token');
  input.value = 'fake-tushare-token';
  input.handlers.input();
  session.nodes.get('source-form').handlers.submit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(input.value, '');
  const command = session.calls.find(([, args]) => args.operation?.kind === 'source_configure');
  assert.equal(command[1].operation.token, 'fake-tushare-token');
  assert.match(session.nodes.get('source-state').textContent, /已保存.*重启未确认/);
  assert.equal(session.nodes.get('source-state').dataset.error, 'true');
  assert.doesNotMatch(session.nodes.get('command-text').value, /fake-tushare-token/);
});

test('the client table groups installation methods and opens the matching one-click action', async () => {
  const session = await loadWorkbench({
    profiles: ['desktop', 'research-team'],
    clients: [{ name: 'codex', preset: 'topic-writer', configured: true, credential_active: true }],
    installations: [
      { name: 'codex', surface: 'desktop', source: 'store', attachable: true, path: 'C:/Program Files/Codex' },
      { name: 'codex', surface: 'cli', source: 'npm', attachable: true, path: 'D:/npm/codex.cmd' },
      { name: 'dsh', surface: 'desktop', source: 'registry', attachable: true, path: 'C:/Program Files/DSH' },
      { name: 'dsh', surface: 'cli', source: 'npm', attachable: true, path: 'D:/npm/dsh.cmd' },
    ],
  });
  assert.equal(session.nodes.has('preset'), false);
  const row = session.nodes.get('harness-rows').children.find(({ children }) => children[0].textContent === 'Codex');
  assert.deepEqual(row.children[1].children[0].children.map((item) => item.textContent), ['桌面版 · Microsoft Store', '命令行 · npm']);
  assert.match(row.children[2].textContent, /已接入/);
  assert.equal(row.children[1].children[0].children[1].children[0].textContent, 'D:/npm/codex.cmd');
  session.openClient('codex', 'disconnect');
  assert.match(session.nodes.get('harness-guide').textContent, /插件列表移除当前渠道/);
  assert.equal(session.nodes.get('detach').hidden, false);
  session.click('harness-close');
  session.openClient('dsh', 'connect');
  assert.match(session.nodes.get('harness-profile-help').textContent, /桌面应用/);
  session.nodes.get('harness-profile').value = 'research-team';
  session.nodes.get('harness-profile').handlers.change();
  session.nodes.get('harness-installation').value = 'D:/npm/dsh.cmd';
  await session.click('attach');
  const operation = session.calls.find(([, args]) => args.operation?.kind === 'attach')[1].operation;
  assert.equal(operation.client, 'dsh');
  assert.equal(operation.profile, 'research-team');
  assert.equal(operation.installation, 'D:/npm/dsh.cmd');
  assert.equal(Object.hasOwn(operation, 'preset'), false);
});

test('manual setups distinguish a verified file from an unconfirmed client and show separate instructions', async () => {
  const session = await loadWorkbench({
    connection: { name: 'zcode', server: 'finboard-research-desktop', command: 'powershell.exe', args: ['-Client', 'generic-zcode'] },
    manual: { cursor: true },
    generic: [{ name: 'zcode' }, { name: 'cursor' }],
  });
  const rows = session.nodes.get('harness-rows').children;
  assert.match(rows.find(({ children }) => children[0].textContent === 'Cursor').children[2].textContent, /已配置.*待验连/);
  assert.match(rows.find(({ children }) => children[0].textContent === 'ZCode').children[2].textContent, /待确认/);
  session.openClient('zcode', 'disconnect');
  assert.match(session.nodes.get('harness-guide').textContent, /ZCode.*删除/);
  assert.equal(session.nodes.get('generic-revoke').hidden, false);
  session.click('harness-close');
  session.openClient('zcode', 'connect');
  assert.match(session.nodes.get('harness-guide').textContent, /ZCode.*粘贴/);
  await session.click('generic-prepare');
  assert.equal(session.nodes.get('generic-connection').hidden, false);
  await session.click('generic-copy');
  const config = JSON.parse(session.copies[0]);
  assert.deepEqual(config.mcpServers['finboard-research-desktop'], {
    command: 'powershell.exe', args: ['-Client', 'generic-zcode'],
  });
  session.click('harness-close');
  session.openClient('cursor', 'disconnect');
  assert.equal(session.nodes.get('generic-config').value, '');
  assert.equal(session.nodes.get('generic-connection').hidden, true);
});

test('the default workspace can be customized while the service is stopped and restored', async () => {
  const session = await loadWorkbench({ running: false });
  const field = session.nodes.get('default-workspace');
  assert.match(field.value, /Documents/);
  field.value = 'D:/Research projects';
  field.handlers.input();
  session.nodes.get('workspace-settings').handlers.submit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(session.calls.find(([, args]) => args.operation?.kind === 'workspace_save')[1].operation.path, 'D:/Research projects');
  assert.equal(field.value, 'D:/Research projects');
  await session.click('reset-workspace');
  assert.match(field.value, /Documents/);
});

test('the close preference is read from the host and saved independently of service status', async () => {
  const storage = new Map();
  const manager = await loadWorkbench({ storage, running: false });
  const control = manager.nodes.get('close-behavior');
  assert.equal(control.value, 'tray');
  assert.equal(control.disabled, false);
  control.value = 'quit';
  await control.handlers.change();
  assert.match(manager.nodes.get('close-behavior-state').textContent, /已保存/);
  const reopened = await loadWorkbench({ storage });
  assert.equal(reopened.nodes.get('close-behavior').value, 'quit');
});

test('data imports are accessed from the research workspace', async () => {
  const running = await loadWorkbench();
  assert.equal(running.nodes.has('open-release-bundles'), false);
  assert.equal(running.nodes.has('import'), false);
  assert.ok(running.nodes.has('open-workbench'));
});
