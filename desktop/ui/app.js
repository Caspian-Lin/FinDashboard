const ui = Object.fromEntries(Array.from(document.querySelectorAll('[id]'), (node) => [node.id, node]));
const core = window.__TAURI__?.core;
const preferences = window.finboardDesktopPreferences;
const copy = (zh, en) => ({ zh, en });
const currentCopy = new Map();

function showCopy(node, message) {
  node.removeAttribute('data-l10n');
  currentCopy.set(node, message);
  node.textContent = preferences.text(message);
}

const labels = {
  status: copy('正在检查本机状态', 'Checking local status'),
  install: copy('正在启动研究服务', 'Starting the research service'),
  stop: copy('正在停止研究服务', 'Stopping the research service'),
  attach: copy('正在配置客户端并验连', 'Configuring the client and checking the connection'),
  detach: copy('正在撤销所选客户端的接入', 'Disconnecting the selected client'),
  workspace_save: copy('正在保存工作区位置', 'Saving the workspace location'),
  workspace_open: copy('正在打开默认工作区', 'Opening the default workspace'),
  client_workspace: copy('正在检查本机工作区', 'Checking the local workspace'),
  client_config: copy('正在准备本机接入配置', 'Preparing local connection settings'),
  client_revoke: copy('正在解除本机连接', 'Disconnecting locally'),
  source_status: copy('正在检查 Tushare 权限', 'Checking Tushare permissions'),
  source_configure: copy('正在检查 Tushare 凭据并应用配置', 'Verifying the Tushare credential and applying settings'),
  uninstall_preserve: copy('正在卸载服务并保留数据', 'Uninstalling services and keeping research data'),
  uninstall_purge: copy('正在删除本实例', 'Deleting this instance'),
};
const done = {
  status: copy('已刷新状态。', 'Status refreshed.'),
  install: copy('研究服务已就绪。', 'The research service is ready.'),
  stop: copy('研究服务已停止。', 'The research service has stopped.'),
  attach: copy('接入已验证。请重开所选客户端，使新配置生效。', 'Connection verified. Reopen the client to use its new settings.'),
  detach: copy('所选客户端的接入已撤销。', 'The selected client was disconnected.'),
  workspace_save: copy('工作区位置已保存。', 'Workspace location saved.'),
  workspace_open: copy('已打开默认工作区。', 'Opened the default workspace.'),
  client_workspace: copy('已打开客户端工作区。', 'Opened the client workspace.'),
  client_revoke: copy('本机连接已解除。可从客户端移除对应配置。', 'The local connection was disconnected. You can remove its client entry.'),
  uninstall_preserve: copy('服务已停止，研究数据已保留。Windows 正在处理应用卸载。', 'Services stopped and research data was kept. Windows is processing the uninstall.'),
  uninstall_purge: copy('管理台退出后继续清理本实例并卸载应用。', 'Cleanup and app removal will continue after the manager exits.'),
};
const phaseHints = {
  retained: copy('启动后可继续使用保留的研究数据。', 'Start the service to resume with your saved research data.'),
  preserving: copy('可在「备份、恢复与卸载」继续保留数据卸载。', 'Resume the uninstall under Backup, recovery and removal to keep your research data.'),
  purging: copy('可在「备份、恢复与卸载」继续彻底卸载。', 'Resume removing the instance under Backup, recovery and removal.'),
};
const repairHints = new Map([
  ['Check the local generic MCP client setup before changing its credentials.',
    copy('请先检查通用 MCP 客户端的本机配置，再更改凭据。', 'Check local generic MCP client settings before changing its credentials.')],
]);
const harnesses = { codex: 'Codex', dsh: 'DeepSeek Harness', opencode: 'OpenCode', claude: 'Claude Code', gemini: 'Gemini CLI', antigravity: 'Antigravity Desktop' };
const installedNames = { ...harnesses, zcode: 'ZCode', cursor: 'Cursor', vscode: 'VS Code',
  copilot: 'GitHub Copilot CLI', 'claude-desktop': 'Claude Desktop' };
const harnessGuides = {
  codex: [
    copy('完全退出并重开 Codex。在插件列表确认当前渠道的 FinDashboard Research Desktop 已启用，再打开默认工作区并开启新会话。CLI 重开后读取同一配置。', 'Quit and reopen Codex. In Plugins, check that FinDashboard Research Desktop for this channel is enabled, then open the default workspace and start a new chat. Restart the CLI to load the same configuration.'),
    copy('点「解除接入」，或在 Codex 的插件列表移除当前渠道的 FinDashboard Research Desktop，再重开会话。同一配置下的 CLI 会读取变更。', 'Select Disconnect or remove FinDashboard Research Desktop for this channel in Codex Plugins, then start a new chat. The CLI using the same configuration picks up the change.'),
  ],
  dsh: [
    copy('接入 Desktop 前先完全退出 DeepSeek Harness。接入后重新打开，在「插件 → 已安装」查看 finboard-research-desktop（预览版带 -preview 后缀），然后把下方工作区作为项目打开并新建会话。', 'Fully quit DeepSeek Harness before connecting Desktop. Reopen it, check finboard-research-desktop (with a -preview suffix in preview builds) in Plugins → Installed, then open the workspace below as a project and start a session.'),
    copy('完全退出 DeepSeek Harness 后点「解除接入」。也可在 Desktop 的「插件 → 已安装」移除 FinDashboard Research，再重开应用。', 'Fully quit DeepSeek Harness before selecting Disconnect. You can also remove FinDashboard Research from Plugins → Installed and reopen the app.'),
  ],
  opencode: [
    copy('在 OpenCode 中打开下方的工作区目录并新建会话。用终端时，在这个目录运行 opencode。接入只对这个工作区生效。', 'Open the workspace below in OpenCode and start a new session. For the CLI, run opencode from that directory. This connection is scoped to that workspace.'),
    copy('点「解除接入」，或从该工作区的 opencode.jsonc 移除 FinDashboard 的 MCP 条目。', 'Use Disconnect, or remove the FinDashboard MCP entry from the workspace’s opencode.jsonc.'),
  ],
  claude: [
    copy('重新启动 Claude Code，打开默认工作区，然后用 /mcp 查看 FinDashboard。', 'Restart Claude Code, open the default workspace, and check FinDashboard with /mcp.'),
    copy('点「解除接入」，或从 Claude Code 的用户级 MCP 配置移除该服务器。', 'Use Disconnect, or remove the server from your Claude Code user MCP settings.'),
  ],
  antigravity: [
    copy('在 Antigravity 桌面应用中把下方工作区添加为项目，再新建会话。在「Customizations → MCP Servers」检查 FinDashboard。接入对这个项目生效。', 'In the Antigravity desktop app, add the workspace below as a project and start a new session. Check FinDashboard under Customizations → MCP Servers. This connection applies to that project.'),
    copy('点「解除接入」，或从项目的 .agents/mcp_config.json 移除 FinDashboard 条目，再新建会话。', 'Select Disconnect, or remove the FinDashboard entry from the project’s .agents/mcp_config.json and start a new session.'),
  ],
  gemini: [
    copy('退出并重新运行 gemini，打开默认工作区，然后用 /mcp 查看 FinDashboard。', 'Quit and restart gemini, open the default workspace, and check FinDashboard with /mcp.'),
    copy('点「解除接入」，或从 Gemini CLI 的用户 settings.json 移除该服务器。', 'Use Disconnect, or remove the server from the Gemini CLI user settings.json.'),
  ],
};
const manualGuides = {
  zcode: [
    copy('在 ZCode「设置 → MCP 服务器 → 新建」切到 JSON，选用户范围并粘贴配置。确认服务器已启用，再把默认工作区作为项目打开并开启新会话。已有会话可发送 /reload。', 'In ZCode Settings → MCP Servers → New, select JSON and User scope, then paste the settings. Save and enable the server, then open the default workspace as a project and start a new session. Send /reload in an open session.'),
    copy('解除时打开 ZCode 的同名 MCP 服务器，在编辑页删除。', 'To disconnect, open the matching MCP server in ZCode and delete it on the edit page.'),
  ],
  cursor: [
    copy('在 Cursor 的 Customize → MCP 中打开用户 MCP 配置，将条目合并到 ~/.cursor/mcp.json。启用服务器后，在本机 Agent 会话里使用。', 'Open your user MCP configuration from Cursor Customize → MCP and merge the entry into ~/.cursor/mcp.json. Enable the server and use it in a local Agent session.'),
    copy('解除时在 Customize → MCP 移除服务器，或从同一文件删掉该条目。', 'Remove the server in Customize → MCP, or delete the entry from the same file.'),
  ],
  vscode: [
    copy('在本机 VS Code 的 Copilot 会话中打开 Chat: Open Customizations → MCP Servers，使用 Copilot Global 配置。把条目合并到 ~/.copilot/mcp-config.json 后启动服务器。', 'In a local VS Code Copilot session, open Chat: Open Customizations → MCP Servers and use Copilot Global. Merge the entry into ~/.copilot/mcp-config.json and start the server.'),
    copy('解除时在 MCP Servers 菜单卸载它，或从 Copilot Global 文件移除该条目。', 'Uninstall the server from MCP Servers, or remove its Copilot Global entry.'),
  ],
  copilot: [
    copy('把条目合并到 ~/.copilot/mcp-config.json，重新启动本机 Copilot CLI。该配置也适用于同机读取 Copilot Global 的 VS Code。', 'Merge the entry into ~/.copilot/mcp-config.json and restart local Copilot CLI. VS Code on the same host can use it through Copilot Global.'),
    copy('解除时删除同一配置文件中的服务器条目，再重开 CLI。', 'Remove the server entry from the same file, then restart the CLI.'),
  ],
  'claude-desktop': [
    copy('在 Claude Desktop 的 Settings → Developer 选择 Edit Config，把条目合并到 claude_desktop_config.json，然后完全退出并重开。', 'In Claude Desktop, choose Settings → Developer → Edit Config. Merge the entry into claude_desktop_config.json, then quit and reopen the app.'),
    copy('解除时删除该文件中的服务器条目，再重开 Claude Desktop。', 'Remove the server entry from that file and reopen Claude Desktop.'),
  ],
  other: [
    copy('在本机客户端中添加 stdio 或命令型 MCP 服务器。粘贴 command 和 args，保存并启用后开启新会话。', 'Add a local stdio or command MCP server. Paste command and args, save and enable it, then start a new session.'),
    copy('解除时从该客户端的 MCP 列表移除同名服务器。', 'Remove the matching server from that client’s MCP list.'),
  ],
};
const installationSurfaces = {
  cli: copy('命令行', 'CLI'), desktop: copy('桌面版', 'Desktop'), editor: copy('编辑器扩展', 'Editor extension'),
};
const installationSources = { store: 'Microsoft Store', msix: 'Windows MSIX', npm: 'npm', winget: 'WinGet', scoop: 'Scoop', volta: 'Volta',
  path: 'PATH', local: copy('本机安装目录', 'Local installation folder'), registry: copy('Windows 安装记录', 'Windows installation'), extension: copy('扩展目录', 'Extension directory') };
const workbenchPreferenceKey = 'finboard-workbench-target';
const workbenchActions = { in_app: copy('在应用内打开', 'Open in app'), browser: copy('在浏览器中打开', 'Open in browser') };
const workbenchStopped = copy('启动研究服务后可打开工作台。', 'Start the research service to open the workspace.');
const sourceCapabilities = {
  daily: copy('股票日线', 'Daily stock bars'),
  adj_factor: copy('复权因子', 'Adjustment factors'),
  index_daily: copy('指数日线', 'Daily index bars'),
  daily_basic: copy('每日指标', 'Daily indicators'),
  fina_indicator: copy('财务指标', 'Financial indicators'),
  trade_cal: copy('交易日历', 'Trading calendar'),
};
const sourceChecks = {
  available: copy('可用', 'Available'),
  credentials_missing: copy('未配置', 'Not configured'),
  invalid_credentials: copy('凭据无效', 'Invalid credential'),
  permission_denied: copy('权限不足', 'Permission denied'),
  quota_exhausted: copy('已达配额', 'Quota exhausted'),
  connection_failed: copy('网络或服务不可用', 'Network or service unavailable'),
  coverage_insufficient: copy('样本无数据', 'Sample has no data'),
};
let status;
let busy = false;
let lastSourceChecks;
let activeClient;
let activeAction;

function withEllipsis(message) {
  return copy(`${message.zh}…`, `${message.en}…`);
}

preferences.refreshCopy(() => {
  for (const [node, message] of currentCopy) node.textContent = preferences.text(message);
  renderHarnessTable();
  renderHarnessDialog();
  if (lastSourceChecks) renderSourceCapabilities(lastSourceChecks);
});

try {
  if (localStorage.getItem(workbenchPreferenceKey) === 'browser') ui['workbench-target'].value = 'browser';
} catch {
  // 持久化不可用时沿用应用内打开。
}

function workbenchTarget() {
  return ui['workbench-target'].value === 'browser' ? 'browser' : 'in_app';
}

function alternateWorkbenchTarget() {
  return workbenchTarget() === 'browser' ? 'in_app' : 'browser';
}

function setWorkbenchStatus(message, error = false) {
  showCopy(ui['workbench-status'], message);
  ui['workbench-status'].dataset.error = String(error);
}

function renderSourceDiagnostic(diagnostic, saving) {
  const state = ui['source-state'];
  const checks = diagnostic.capabilities;
  let message;
  if (saving) {
    message = diagnostic.saved
      ? diagnostic.restart === 'ready'
        ? copy('配置已保存，研究服务已重启。', 'Settings saved and the research service restarted.')
        : copy('配置已保存，服务重启未确认。请刷新状态后启动服务。', 'Settings saved. Restart was not confirmed. Refresh status and start the service.')
      : copy('配置未保存。请查看接口检查结果后重试。', 'Settings were not saved. Open the endpoint results before retrying.');
    state.dataset.error = String(!diagnostic.saved || diagnostic.restart !== 'ready');
  } else {
    message = checks.daily === 'credentials_missing'
      ? copy('Tushare 尚未配置。', 'Tushare is not configured.')
      : copy('权限检查已完成。展开查看各接口的可用状态。', 'Permissions checked. Expand the results to inspect each endpoint.');
    state.dataset.error = 'false';
  }
  showCopy(state, message);
  lastSourceChecks = checks;
  renderSourceCapabilities(checks);
  ui['source-details'].open = Object.values(checks).some((check) => check !== 'available');
}

function renderSourceCapabilities(checks) {
  const fields = Object.entries(sourceCapabilities).flatMap(([name, label]) => {
    if (!checks[name]) return [];
    const title = document.createElement('dt');
    const value = document.createElement('dd');
    title.textContent = preferences.text(label);
    value.textContent = preferences.text(sourceChecks[checks[name]] ?? copy('未确认', 'Unconfirmed'));
    value.dataset.tone = checks[name] === 'available' ? 'good' : 'warning';
    return [title, value];
  });
  ui['source-capabilities'].replaceChildren(...fields);
  ui['source-details'].hidden = fields.length === 0;
}

function genericKey(client) {
  return client === 'vscode' ? 'copilot' : client;
}

function connectionStatus(client) {
  if (!status) return { label: copy('检测中', 'Checking') };
  const entry = status.clients?.find(({ name }) => name === client);
  if (Object.hasOwn(harnesses, client)) {
    if (!entry) return { label: copy('未确认', 'Unconfirmed') };
    const repair = entry.repair_required || entry.pending_revocation || entry.credential_active === false;
    if (repair) return { label: copy('需要修复', 'Needs repair'), removable: entry.configured || !!entry.preset, repair };
    if (entry.configured) return {
      label: entry.credential_active ? copy('已接入 · 网关验连通过', 'Connected · gateway verified')
        : copy('已接入 · 未验连', 'Connected · unverified'),
      connected: true, removable: true,
    };
    return { label: copy('未接入', 'Disconnected'), removable: !!entry.preset };
  }
  const key = genericKey(client);
  const local = status.generic_clients?.find(({ name }) => name === key);
  const configured = status.manual_configured?.[key];
  if (local?.pending_revocation) return { label: copy('待完成解除', 'Disconnect pending'), removable: true, repair: true };
  if (configured === true && local) return {
    label: copy('已配置 · 待验连', 'Configured · unverified'), removable: true, connected: true,
  };
  if (configured === true) return { label: copy('客户端有配置 · 本机未接入', 'Client configured · disconnected locally'), removable: true };
  if (local) return {
    label: configured === false ? copy('配置已准备 · 客户端未接入', 'Settings ready · client disconnected')
      : copy('配置已准备 · 客户端待确认', 'Settings ready · client unconfirmed'),
    removable: true,
  };
  return { label: configured === false ? copy('未接入', 'Disconnected') : copy('未确认', 'Unconfirmed') };
}

function clientName(client) {
  if (client === 'other') return copy('其他本机客户端', 'Other local clients');
  return Object.hasOwn(installedNames, client) ? installedNames[client] : client;
}

function installationLabel(entry) {
  const surface = preferences.text(installationSurfaces[entry.surface] ?? entry.surface);
  const source = preferences.text(installationSources[entry.source] ?? entry.source);
  return surface + ' · ' + source;
}

function selectableInstallations(client) {
  const all = (status?.installed_harnesses ?? []).filter((entry) =>
    entry.name === client && entry.path && entry.attachable);
  if (client === 'dsh' && ui['harness-profile'].value === 'desktop') {
    return all.filter((entry) => entry.surface === 'desktop');
  }
  return all.sort((a, b) => Number(b.surface === 'desktop') - Number(a.surface === 'desktop'));
}

const dshProfileHelp = {
  desktop: copy('桌面应用使用这份配置。需要完全退出应用后安装本机插件。', 'The desktop app uses this profile. Fully quit it before installing the local plugin.'),
  web: copy('用于在浏览器打开的 DSH Web 服务。修改配置后重启 Web 服务。', 'Used by the DSH browser interface. Restart the Web service after changing the profile.'),
  headless: copy('用于命令行脚本和无界面运行。修改后重新运行使用此配置的命令。', 'Used by scripts and noninteractive runs. Run the command with this profile again after changing it.'),
  acp: copy('用于经 ACP 启动 DSH 的编辑器或其他客户端。修改后重连 ACP。', 'Used by editors and other clients starting DSH over ACP. Reconnect ACP after changing it.'),
};

function renderInstallPicker(client, entry) {
  const choices = selectableInstallations(client);
  const picker = ui['harness-installation'];
  const chosen = [picker.value, entry?.installation, choices[0]?.path]
    .find((path) => choices.some((choice) => choice.path === path));
  picker.replaceChildren(...choices.map((choice) => {
    const option = document.createElement('option');
    option.value = choice.path;
    option.textContent = installationLabel(choice) + ' · ' + choice.path;
    return option;
  }));
  picker.value = chosen ?? '';
  ui['harness-install-field'].hidden = !choices.length;
}

function renderHarnessTable() {
  const installed = status?.installed_harnesses ?? [];
  const known = Object.keys(installedNames);
  const extra = (status?.generic_clients ?? []).map(({ name }) => name).filter((name) => !Object.hasOwn(installedNames, name));
  ui['harness-rows'].replaceChildren(...[...known, ...extra.filter((name) => name !== 'other'), 'other'].map((client) => {
    const row = document.createElement('tr');
    const heading = document.createElement('th');
    heading.setAttribute('scope', 'row');
    heading.textContent = preferences.text(clientName(client));
    const installations = document.createElement('td');
    const matches = installed.filter(({ name }) => name === client);
    if (matches.length) {
      const list = document.createElement('ul');
      for (const entry of matches) {
        const item = document.createElement('li');
        item.textContent = installationLabel(entry);
        if (entry.path) {
          const location = document.createElement('small');
          location.className = 'harness-install-location';
          location.textContent = entry.path;
          item.append(location);
        }
        list.append(item);
      }
      installations.append(list);
    } else {
      installations.textContent = preferences.text(!status ? copy('检测中', 'Checking')
        : known.includes(client) ? copy('未检测到', 'Not detected') : '—');
    }
    const state = connectionStatus(client);
    const summary = document.createElement('td');
    summary.textContent = preferences.text(state.label);
    const connectedAt = status?.clients?.find((entry) => entry.name === client)?.installation;
    if (state.connected && connectedAt) {
      const location = document.createElement('small');
      location.className = 'harness-install-location';
      location.textContent = connectedAt;
      summary.append(location);
    }
    const actions = document.createElement('td');
    const group = document.createElement('div');
    group.className = 'actions';
    const button = (action, label) => {
      const control = document.createElement('button');
      control.type = 'button';
      control.dataset.client = client;
      control.dataset.action = action;
      control.textContent = preferences.text(label);
      control.addEventListener('click', () => openHarnessDialog(client, action));
      group.append(control);
    };
    const managed = Object.hasOwn(harnesses, client);
    if (state.removable || (!managed && client !== 'other')) button('disconnect', managed
      ? copy('解除接入', 'Disconnect') : copy('解除说明', 'Removal instructions'));
    button('connect', state.connected ? copy('使用说明', 'Usage instructions')
      : managed ? state.repair ? copy('修复接入', 'Repair connection') : copy('一键接入', 'One-click setup')
      : copy('接入说明', 'Setup instructions'));
    actions.append(group);
    row.append(heading, installations, summary, actions);
    return row;
  }));
}

function genericName() {
  return activeClient === 'other' ? ui['generic-name'].value.trim() : genericKey(activeClient);
}

function renderHarnessDialog() {
  if (!activeClient) return;
  const client = activeClient;
  const disconnect = activeAction === 'disconnect';
  const managed = Object.hasOwn(harnesses, client);
  const state = connectionStatus(client);
  const entry = status?.clients?.find(({ name }) => name === client);
  const guides = managed ? harnessGuides[client] : Object.hasOwn(manualGuides, client) ? manualGuides[client] : manualGuides.other;
  showCopy(ui['harness-dialog-title'], clientName(client));
  showCopy(ui['harness-dialog-state'], status && !status.running && !state.connected && !disconnect
    ? copy('启动研究服务后可接入。', 'Start the research service to connect.') : state.label);
  showCopy(ui['harness-guide-title'], disconnect ? copy('解除步骤', 'How to disconnect') : copy('接入和使用步骤', 'How to connect and use'));
  showCopy(ui['harness-guide'], guides[disconnect ? 1 : 0]);
  const isDsh = client === 'dsh' && !disconnect;
  ui['harness-profile-field'].hidden = !isDsh;
  if (isDsh) {
    const previous = ui['harness-profile'].value;
    const profiles = status?.dsh_profiles ?? [];
    ui['harness-profile'].replaceChildren(...profiles.map((profile) => {
      const option = document.createElement('option');
      option.value = profile;
      option.textContent = profile;
      return option;
    }));
    ui['harness-profile'].value = [previous, entry?.profile, 'desktop', profiles[0]].find((profile) => profiles.includes(profile)) ?? '';
    if (!profiles.length) showCopy(ui['harness-dialog-state'],
      copy('请先在 DeepSeek Harness 创建一个配置。', 'Create a profile in DeepSeek Harness first.'));
  }
  if (isDsh) showCopy(ui['harness-profile-help'], dshProfileHelp[ui['harness-profile'].value]
    ?? copy('这是本机的自定义配置。请在启动 DSH 时选择相同配置。', 'This is a custom profile on this machine. Start DSH with the same profile.'));
  ui['harness-profile-help'].hidden = !isDsh;
  if (managed && !disconnect) renderInstallPicker(client, entry);
  else ui['harness-install-field'].hidden = true;
  if (isDsh && ui['harness-profile'].value !== 'desktop') {
    showCopy(ui['harness-guide'], copy('一键接入会写入所选配置的 MCP 设置。重启使用该配置的 DSH 进程，再打开下方工作区。', 'Setup writes the MCP entry to this profile. Restart DSH with the selected profile and open the workspace below.'));
  }
  if (client === 'dsh' && disconnect && entry?.profile !== 'desktop') {
    showCopy(ui['harness-guide'], copy('点「解除接入」，再重启使用这一配置的 DSH 进程。', 'Select Disconnect, then restart DSH with this profile.'));
  }
  const workspace = entry?.workspace;
  ui['workspace-actions'].hidden = disconnect || !workspace;
  ui['workspace-address'].value = workspace ?? '';
  ui['generic-name-field'].hidden = client !== 'other' || disconnect;
  ui.attach.hidden = disconnect || !managed;
  ui.detach.hidden = !disconnect || !managed || !state.removable;
  ui['generic-prepare'].hidden = disconnect || managed;
  const localName = genericName();
  ui['generic-revoke'].hidden = !disconnect || managed || (
    status?.manual_configured?.[localName] !== true && !status?.generic_clients?.some(({ name }) => name === localName)
  );
}

function setHarnessActionState(message, error = false) {
  const element = ui['harness-action-state'];
  element.hidden = false;
  element.dataset.error = String(error);
  showCopy(element, message);
}

function openHarnessDialog(client, action) {
  activeClient = client;
  activeAction = action;
  ui['harness-profile'].value = '';
  ui['harness-installation'].value = '';
  ui['generic-name'].value = '';
  ui['harness-action-state'].hidden = true;
  ui['generic-config'].value = '';
  ui['generic-connection'].hidden = true;
  renderHarnessDialog();
  reconcile();
  ui['harness-dialog'].showModal();
  ui['harness-dialog-title'].focus();
}

function renderGenericConnection(connection) {
  const server = { command: connection.command, args: connection.args };
  if (genericKey(activeClient) === 'copilot') {
    server.type = 'stdio';
    server.tools = ['*'];
  }
  const config = { mcpServers: { [connection.server]: server } };
  ui['generic-config'].value = JSON.stringify(config, null, 2);
  ui['generic-connection'].hidden = false;
}

async function copyField(field, notify) {
  try {
    await navigator.clipboard.writeText(field.value);
    notify(copy('已复制。', 'Copied.'));
  } catch {
    field.focus();
    field.select();
    notify(copy('请按 Ctrl+C 复制已选中的内容。', 'Press Ctrl+C to copy the selected text.'));
  }
}

function setWorkspaceState(message, error = false) {
  const element = ui['workspace-settings-state'];
  element.hidden = false;
  element.dataset.error = String(error);
  showCopy(element, message);
}

function setResult(message, error = false) {
  showCopy(ui['result-status'], message);
  ui['result-status'].dataset.error = String(error);
  if (error && !ui['diagnostic-details'].hidden) ui['diagnostic-details'].open = true;
}

function showCloseBehaviorStatus(message, error = false) {
  const element = ui['close-behavior-state'];
  element.hidden = false;
  element.dataset.error = String(error);
  showCopy(element, message);
}

window.finboardDesktopQuitFailed = (reason) => {
  showCloseBehaviorStatus(reason === 'busy'
    ? copy('管理台还有操作在执行，完成后可以彻底退出。', 'The manager is still working. Quit after the operation finishes.')
    : copy('研究服务未能确认停止。请打开运行诊断后重试退出。', 'Could not confirm that research services stopped. Check Diagnostics and try quitting again.'), true);
  ui['close-behavior-state'].scrollIntoView?.({ block: 'nearest' });
};

function useCloseBehavior(toTray) {
  ui['close-behavior'].value = toTray ? 'tray' : 'quit';
}

async function loadCloseBehavior() {
  try {
    useCloseBehavior(await core.invoke('desktop_window_action', { action: 'get_close_to_tray' }));
    ui['close-behavior'].disabled = false;
  } catch {
    showCloseBehaviorStatus(copy('无法读取关闭行为设置。', 'Could not read the close setting.'), true);
  }
}

ui['close-behavior'].addEventListener('change', async () => {
  const select = ui['close-behavior'];
  select.disabled = true;
  const toTray = select.value === 'tray';
  try {
    useCloseBehavior(await core.invoke('desktop_window_action', { action: toTray ? 'set_close_to_tray' : 'set_quit_on_close' }));
    showCloseBehaviorStatus(copy('已保存关闭行为。', 'Close setting saved.'));
  } catch {
    await loadCloseBehavior();
    showCloseBehaviorStatus(copy('无法保存关闭行为设置。', 'Could not save the close setting.'), true);
    return;
  }
  select.disabled = false;
});

function reconcile() {
  const available = status?.runtime === 'windows-native';
  const installed = status?.installed === true;
  const running = status?.running === true;
  const preserving = status?.phase === 'preserving';
  const purging = status?.phase === 'purging';
  const cleaning = preserving || purging;
  const hasInstance = status?.has_instance === true;
  const changedPort = Number(ui.port.value) !== status?.port;
  ui['service-board'].dataset.serviceReady = String(running);
  ui.refresh.disabled = busy;
  ui.port.disabled = busy || !available || cleaning;
  ui.start.disabled = busy || !available || cleaning || (running && !changedPort);
  showCopy(ui.start, running && changedPort ? copy('应用端口', 'Apply port')
    : status?.phase === 'absent' ? copy('初始化并打开工作台', 'Set up and open workspace')
    : status?.phase === 'retained' ? copy('恢复并启动服务', 'Restore and start service')
    : copy('启动服务', 'Start service'));
  ui.stop.disabled = busy || !available || !installed || cleaning;
  ui['source-token'].disabled = busy || !running;
  ui['source-save'].disabled = busy || !running || !ui['source-token'].value;
  ui['source-probe'].disabled = busy || !running;
  ui['harness-refresh'].disabled = busy;
  ui['default-workspace'].disabled = busy || !status?.workspace_root;
  ui['save-workspace'].disabled = ui['default-workspace'].disabled ||
    !ui['default-workspace'].value.trim() || ui['default-workspace'].value.trim() === status?.workspace_root;
  ui['reset-workspace'].disabled = busy || !status?.workspace_default ||
    (status.workspace_default === status.workspace_root && ui['default-workspace'].value === status.workspace_root);
  ui['open-default-workspace'].disabled = busy || !status?.workspace_root;
  ui['harness-profile'].disabled = busy || !running;
  ui['harness-installation'].disabled = busy || !running;
  const clientState = activeClient ? connectionStatus(activeClient) : {};
  const deployed = status?.clients?.find((entry) => entry.name === activeClient);
  const selection = ui['harness-installation'].value;
  const profile = ui['harness-profile'].value;
  const changed = (selection && selection !== deployed?.installation) ||
    (activeClient === 'dsh' && profile && profile !== deployed?.profile);
  if (activeClient && Object.hasOwn(harnesses, activeClient) && activeAction !== 'disconnect') {
    ui.attach.hidden = !!clientState.connected && !changed;
    showCopy(ui.attach, clientState.connected && changed ? copy('接入所选安装', 'Connect selected installation')
      : copy('一键接入并验连', 'Connect and verify'));
  }
  ui.attach.disabled = busy || !running || (activeClient === 'dsh' && !profile);
  const canDisconnect = available;
  ui.detach.disabled = busy || !canDisconnect;
  ui['workspace-open'].disabled = busy || !status?.clients?.some((entry) => entry.name === activeClient && entry.configured);
  ui['workspace-copy'].disabled = busy;
  ui['generic-name'].disabled = busy;
  const localName = genericName();
  const nameAvailable = activeClient !== 'other' || (localName !== 'other' && !Object.hasOwn(installedNames, localName));
  ui['generic-prepare'].disabled = busy || !running || !nameAvailable || !/^[a-z0-9][a-z0-9_-]{0,31}$/.test(localName);
  ui['generic-revoke'].disabled = busy || !canDisconnect;
  for (const operation of ['open-workbench', 'open-workbench-alternate', 'copy-workbench-address']) {
    ui[operation].disabled = busy || !running;
  }
  ui['workbench-target'].disabled = busy;
  showCopy(ui['open-workbench'], workbenchActions[workbenchTarget()]);
  showCopy(ui['open-workbench-alternate'], workbenchActions[alternateWorkbenchTarget()]);
  ui.preserve.disabled = busy || !available || !hasInstance || purging;
  showCopy(ui.preserve, preserving ? copy('继续保留数据卸载', 'Resume uninstall and keep data')
    : copy('卸载并保留研究数据', 'Uninstall and keep research data'));
  ui['show-purge'].disabled = busy || !available || !hasInstance || preserving;
  showCopy(ui['show-purge'], purging ? copy('继续彻底卸载…', 'Resume removing everything…')
    : copy('彻底卸载…', 'Remove everything…'));
  ui.confirmation.disabled = ui['show-purge'].disabled;
  ui.purge.disabled = ui.confirmation.disabled || ui.confirmation.value !== 'DELETE-THIS-INSTANCE';
  ui['cancel-purge'].disabled = busy;
  ui['running-progress'].hidden = !busy || ui['startup-wait'].hidden === false;
}

function renderStatus(next, { keepPortDraft = false } = {}) {
  if (!lastSourceChecks && (!currentCopy.has(ui['source-state']) || status?.running !== next.running)) {
    showCopy(ui['source-state'], next.running ? copy('凭据仅保存在当前实例。', 'Credentials are stored for this instance.')
      : copy('服务就绪后可检查权限。', 'Permission checks are available once the service is ready.'));
  }
  const portChanged = status?.port !== next.port;
  if (portChanged || status?.running !== next.running) {
    ui['workbench-address'].hidden = true;
    setWorkbenchStatus(next.running
      ? copy('可以打开工作台或复制本机地址。', 'Open the workspace or copy its address.') : workbenchStopped);
  }
  if (status?.workspace_root !== next.workspace_root) ui['default-workspace'].value = next.workspace_root ?? '';
  status = next;
  const badge = ui['service-state'];
  const phaseLabels = {
    retained: copy('研究数据已保留', 'Research data kept'),
    purging: copy('等待继续清理', 'Removal paused'),
  };
  showCopy(badge, next.running ? copy('服务就绪', 'Service ready')
    : phaseLabels[next.phase] ?? (next.installed ? copy('已停止', 'Stopped') : copy('待初始化', 'Setup needed')));
  badge.dataset.tone = next.running ? 'good' : 'neutral';
  showCopy(ui['preserve-hint'],
    copy('停止当前实例并解除客户端接入，保留研究数据和设置。', 'Stop this instance and disconnect its clients. Keep research data and settings.'));
  showCopy(ui['purge-hint'],
    copy('删除当前实例的数据库、研究文件、凭据、配置和缓存。清理结束时管理台会关闭。', 'Delete this instance’s database, research files, credentials, settings, and cache. The manager will close to finish cleanup.'));
  const address = `127.0.0.1:${next.port}`;
  const localHint = next.running ? copy(`Windows 原生服务 · ${address}`, `Native Windows service · ${address}`)
    : next.installed ? workbenchStopped
      : copy('首次启动会检查本机组件并准备研究数据库。就绪后会按你的偏好打开工作台。', 'First start checks local components and prepares your research database, then opens the workspace using your preferred method.');
  const repairHint = next.repair
    ? repairHints.get(next.repair) ?? copy('本机配置需要检查。请打开运行诊断查看详情。', 'Local setup needs attention. Open Diagnostics for details.')
    : localHint;
  showCopy(ui['service-detail'], phaseHints[next.phase] ?? repairHint);
  if (next.repair) addLog({ stream: 'stderr', line: next.repair });
  if (portChanged || !keepPortDraft) ui.port.value = String(next.port);
  renderHarnessTable();
  renderHarnessDialog();
  ui['purge-scope'].textContent = [next.project, ...(next.volumes ?? [])].filter(Boolean).join(' · ');
  ui['instance-directory'].textContent = next.project ?? '—';
  reconcile();
}

function startRecord() {
  ui.log.textContent = '';
  ui.log.hidden = true;
  ui.command.hidden = true;
  ui['diagnostic-details'].hidden = true;
  ui['diagnostic-details'].open = false;
  currentCopy.delete(ui['result-meta']);
  ui['result-meta'].textContent = '';
}

function addLog({ stream, line }) {
  if (!line) return;
  ui['diagnostic-details'].hidden = false;
  ui.log.hidden = false;
  ui.log.append(document.createTextNode(`${stream === 'stderr' ? '[stderr] ' : ''}${line}\n`));
  ui.log.scrollTop = ui.log.scrollHeight;
}

const hostMessages = {
  '已有操作正在运行，请稍后重试。': 'Another operation is running. Please try again shortly.',
  '无法确认管理界面来源。': 'Could not verify the manager window.',
  '无法定位安装资源。': 'Could not locate the installation resources.',
  '本机操作意外终止，可刷新状态后重试。': 'The local operation ended unexpectedly. Refresh status and try again.',
  '研究版安装资源缺失，请重新安装原生 MSI。': 'The native runtime is missing. Reinstall the native MSI.',
  '研究版安装资源损坏，请重新安装原生 MSI。': 'The native runtime is damaged. Reinstall the native MSI.',
  '研究服务尚未就绪，请启动后重试。': 'The research service is not ready. Start it and try again.',
  '请检查默认浏览器，或复制工作台地址。': 'Check the default browser or copy the workspace address.',
  '无法打开系统浏览器，请检查默认浏览器，或复制工作台地址。': 'Could not open the system browser. Check the default browser or copy the workspace address.',
  '浏览器未能打开，可复制地址后重试。': 'Could not open the browser. Copy the workspace address and try again.',
  '无法打开研究工作台，请检查 WebView2。': 'Could not open the research workspace. Check WebView2.',
  '无法重新打开研究工作台。': 'Could not reopen the research workspace.',
  '无法还原研究工作台。': 'Could not restore the research workspace window.',
  '无法切换到研究工作台。': 'Could not switch to the research workspace.',
  '无法关闭旧研究工作台。': 'Could not close the previous research workspace.',
  '无法确定 WebView2 配置目录。': 'Could not locate the WebView2 profile folder.',
  '无法确认研究服务状态。': 'Could not verify the research service status.',
  '端口无效。': 'Invalid port.',
};

function reportHostError(error) {
  const detail = String(error);
  addLog({ stream: 'stderr', line: detail });
  const message = Object.hasOwn(hostMessages, detail) ? hostMessages[detail] : null;
  return copy(detail, message ?? 'The local operation failed. Open Diagnostics for details.');
}

// Only the typed channel can supply startup text. Raw logs remain in Diagnostics.
const startupStages = {
  verifying: copy('正在检查安装文件', 'Checking installed files'),
  initializing: copy('正在创建本机研究数据库', 'Creating the local research database'),
  database: copy('正在启动本机研究数据库', 'Starting the local research database'),
  migration: copy('正在核对和更新研究数据结构', 'Checking and updating the research database schema'),
  gateway: copy('正在启动工作台服务', 'Starting the workspace service'),
  worker: copy('正在启动后台任务进程', 'Starting the background worker'),
  checking: copy('正在确认本机服务状态', 'Confirming local service status'),
  restoring: copy('新端口启动未成功，正在尝试恢复原服务', 'The new port failed. Trying to restore the previous service'),
};
const startupFiles = {
  database: copy('正在准备数据库组件', 'Preparing database files'),
  service: copy('正在准备研究服务组件', 'Preparing the research service'),
  dependencies: copy('正在准备计算组件', 'Preparing research libraries'),
  tools: copy('正在准备版本管理工具', 'Preparing version control tools'),
  sandbox: copy('正在准备研究隔离环境', 'Preparing the isolated research environment'),
};
const startupRecovery = {
  files: copy('请检查磁盘空间和目录权限，再查看运行诊断。', 'Check free disk space and folder permissions, then review Diagnostics.'),
  database: copy('请保留原数据，在运行诊断中检查数据库状态。', 'Keep your existing data and check the database status in Diagnostics.'),
  service: copy('请刷新状态，再查看运行诊断和本机端口。', 'Refresh the status, then check Diagnostics and the local port.'),
};

function startupTracker(firstStart) {
  const bar = ui['startup-files'];
  const count = ui['startup-count'];
  const feedback = ui['startup-feedback'];
  const note = ui['startup-wait'];
  let last;
  let interrupted;
  let portBusy = false;
  const clearCount = () => {
    bar.hidden = true;
    count.hidden = true;
  };
  clearCount();
  note.hidden = false;
  ui['service-detail'].hidden = true;
  showCopy(note, firstStart
    ? copy('准备可能需要几分钟。请保持管理台开启，就绪后会自动打开工作台。',
      'Setup can take several minutes. Keep the manager open. The workspace will open when ready.')
    : copy('准备可能需要几分钟。请保持管理台开启，就绪后可打开工作台。',
      'Setup can take several minutes. Keep the manager open, then open the workspace when ready.'));
  showCopy(ui['service-state'], copy('启动中', 'Starting'));
  ui['service-state'].dataset.tone = 'neutral';

  function update(step) {
    const files = step.stage === 'copy';
    const key = files ? step.component : step.stage;
    const labels = files ? startupFiles : startupStages;
    if (typeof key !== 'string' || !Object.hasOwn(labels, key)) return;
    const label = labels[key];
    if (files) {
      const { verified, total } = step;
      if (!Number.isSafeInteger(total) || total < 1 || !Number.isSafeInteger(verified)
          || verified < 0 || verified > total) return;
      if (last?.label === label && (total !== bar.max || verified < bar.value)) return;
      bar.max = total;
      bar.value = verified;
      showCopy(count, copy(`本组已核验 ${verified} / ${total} 个文件`, `Verified ${verified} / ${total} files in this group`));
      bar.hidden = false;
      count.hidden = false;
    } else {
      clearCount();
    }
    if (step.stage === 'restoring' && last) interrupted = last;
    if (last?.label !== label) showCopy(feedback, withEllipsis(label));
    const recovery = files || step.stage === 'verifying' ? 'files'
      : ['initializing', 'database', 'migration'].includes(step.stage) ? 'database' : 'service';
    last = { label, recovery };
  }
  return {
    receive(event) {
      if (event?.stream === 'startup' && event.startup) update(event.startup);
      if (event?.stream === 'stderr' && event.line === 'desktop_port_in_use') portBusy = true;
    },
    get checkPort() {
      return portBusy || !last || !!interrupted || last.recovery === 'service';
    },
    finish() {
      clearCount();
      note.hidden = true;
      ui['service-detail'].hidden = false;
      if (portBusy) return copy('当前端口已被占用。请在启动选项中更换本机端口，再重试。',
        'This port is in use. Choose another local port in Startup options and try again.');
      const failed = interrupted ?? last;
      if (!failed) return copy('启动未确认。请刷新状态或查看运行诊断。若端口被占用，请更换端口后重试。',
        'Start not confirmed. Refresh the status or check Diagnostics. If the port is in use, choose another and try again.');
      const advice = startupRecovery[failed.recovery];
      return copy(`启动未确认。上次进度为「${failed.label.zh}」。${advice.zh}`,
        `Start not confirmed. Last stage was “${failed.label.en}”. ${advice.en}`);
    },
  };
}

async function run(operation, reportLog = true, tracker) {
  const onProgress = new core.Channel();
  let receiving = true;
  if (reportLog) onProgress.onmessage = event => {
    if (!receiving) return;
    tracker?.receive(event);
    if (event && event.stream !== 'startup') addLog(event);
  };
  try {
    return await core.invoke('desktop_operation', { operation, onProgress });
  } finally {
    // A delayed message from this channel must not update a later startup.
    receiving = false;
  }
}

async function perform(operation, tracker) {
  if (busy) return;
  if (!core) {
    setResult(copy('请在已安装的 FinDashboard 桌面应用内打开此界面。', 'Open this screen in the installed FinDashboard desktop app.'), true);
    return;
  }
  busy = true;
  const harnessOperation = ['attach', 'detach', 'client_config', 'client_revoke', 'client_workspace'].includes(operation.kind);
  const workspaceOperation = ['workspace_save', 'workspace_open'].includes(operation.kind);
  const originatingClient = activeClient;
  const notify = harnessOperation ? (message, error) => {
    if (originatingClient === activeClient) setHarnessActionState(message, error);
  } : workspaceOperation ? setWorkspaceState : null;
  startRecord();
  setResult(withEllipsis(labels[operation.kind]));
  if (operation.kind.startsWith('source_')) {
    showCopy(ui['source-state'], withEllipsis(labels[operation.kind]));
    ui['source-state'].dataset.error = 'false';
  }
  notify?.(withEllipsis(labels[operation.kind]));
  reconcile();
  try {
    const result = await run(operation, true, tracker);
    ui['command-text'].value = result.command;
    ui.command.hidden = false;
    ui['diagnostic-details'].hidden = false;
    const summary = `${result.exit_code} · ${result.elapsed_seconds.toFixed(1)} s`;
    showCopy(ui['result-meta'], copy(`退出码 ${summary}`, `Exit code ${summary}`));

    if (operation.kind === 'status') {
      if (result.exit_code === 0 && result.status) renderStatus(result.status);
      else setStatusUnknown();
    } else if (['install', 'stop'].includes(operation.kind) &&
        result.exit_code === 0 && result.status?.runtime === 'windows-native') {
      renderStatus(result.status);
    } else {
      try {
        const refreshed = await run({ kind: 'status' }, false);
        if (refreshed.exit_code === 0 && refreshed.status) renderStatus(refreshed.status);
        else setStatusUnknown();
      } catch {
        setStatusUnknown();
      }
    }

    if (result.connection) {
      if (originatingClient === activeClient) renderGenericConnection(result.connection);
      const message = copy('配置已准备好。复制后按上面的步骤添加。', 'Settings are ready. Copy them and follow the steps above.');
      notify?.(message);
      setResult(message);
    } else if (result.source) {
      renderSourceDiagnostic(result.source, operation.kind === 'source_configure');
      setResult(currentCopy.get(ui['source-state']), ui['source-state'].dataset.error === 'true');
    } else if (result.exit_code === 0 && operation.kind === 'status' && !result.status) {
      setResult(copy('安装器没有返回可识别的状态，请刷新后重试。', 'The installer returned an unknown status. Refresh status and try again.'), true);
    } else if (result.exit_code === 0) {
      setResult(done[operation.kind]);
      notify?.(done[operation.kind]);
      if (operation.kind === 'workspace_save') ui['default-workspace'].value = status?.workspace_root ?? '';
      if (operation.kind.startsWith('uninstall_')) closePurge();
    } else {
      const message = copy('操作未完成。请查看诊断，处理后可以重试。', 'The operation did not finish. Review Diagnostics and try again.');
      setResult(message, true);
      notify?.(message, true);
    }
    return result;
  } catch (error) {
    if (operation.kind === 'status' || operation.kind === 'install') setStatusUnknown();
    const message = reportHostError(error);
    if (operation.kind.startsWith('source_')) {
      showCopy(ui['source-state'], message);
      ui['source-state'].dataset.error = 'true';
      ui['source-details'].hidden = true;
      lastSourceChecks = undefined;
    }
    notify?.(message, true);
    setResult(message, true);
  } finally {
    busy = false;
    reconcile();
  }
}

function setStatusUnknown() {
  status = undefined;
  ui['instance-directory'].textContent = '—';
  ui['default-workspace'].value = '';
  ui['workbench-address'].hidden = true;
  setWorkbenchStatus(copy('请刷新本机状态，确认服务就绪。', 'Refresh local status to check that the service is ready.'));
  showCopy(ui['service-state'], copy('未确认', 'Unconfirmed'));
  ui['service-state'].dataset.tone = 'warning';
  showCopy(ui['service-detail'], copy('请刷新本机状态。', 'Refresh local status.'));
  renderHarnessTable();
  renderHarnessDialog();
}

function closePurge() {
  ui['purge-form'].hidden = true;
  ui.confirmation.value = '';
  ui['show-purge'].setAttribute('aria-expanded', 'false');
  reconcile();
}

function setPortOptions(open) {
  ui['port-settings'].hidden = !open;
  ui['startup-options'].setAttribute('aria-expanded', String(open));
}

ui['startup-options'].addEventListener('click', () => setPortOptions(ui['port-settings'].hidden));
ui.port.addEventListener('invalid', () => setPortOptions(true));
ui.refresh.addEventListener('click', () => {
  ui['startup-feedback'].hidden = true;
  return perform({ kind: 'status' });
});
ui.port.addEventListener('input', reconcile);
ui['harness-refresh'].addEventListener('click', () => perform({ kind: 'status' }));
ui['harness-profile'].addEventListener('change', () => {
  renderHarnessDialog();
  reconcile();
});
ui['harness-installation'].addEventListener('change', reconcile);
ui['service-form'].addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy || ui.start.disabled) return;
  const firstStart = status?.phase === 'absent' && !status.installed && !status.running;
  const port = Number(ui.port.value);
  const feedback = ui['startup-feedback'];
  feedback.hidden = false;
  feedback.dataset.error = 'false';
  showCopy(feedback, labels.install);
  const tracker = startupTracker(firstStart);
  const result = await perform({ kind: 'install', port }, tracker);
  const recovery = tracker.finish();
  // A refresh may have observed an older service. Only trust this start's own receipt.
  const started = result?.status;
  if (result?.exit_code !== 0 || !started?.running || started.runtime !== 'windows-native'
      || !started.installed || started.port !== port || started.phase !== 'ready') {
    feedback.dataset.error = 'true';
    showCopy(feedback, recovery);
    if (tracker.checkPort) setPortOptions(true);
    return;
  }
  feedback.hidden = true;
  if (firstStart) await performWorkbench(workbenchTarget());
});
ui.stop.addEventListener('click', () => perform({ kind: 'stop' }));
ui['source-token'].addEventListener('input', reconcile);
ui['source-probe'].addEventListener('click', () => perform({ kind: 'source_status' }));
ui['source-form'].addEventListener('submit', (event) => {
  event.preventDefault();
  if (ui['source-save'].disabled) return;
  const token = ui['source-token'].value.trim();
  ui['source-token'].value = '';
  perform({ kind: 'source_configure', token });
});
ui['default-workspace'].addEventListener('input', reconcile);
ui['workspace-settings'].addEventListener('submit', (event) => {
  event.preventDefault();
  if (!ui['save-workspace'].disabled) perform({ kind: 'workspace_save', path: ui['default-workspace'].value.trim() });
});
ui['reset-workspace'].addEventListener('click', () => perform({ kind: 'workspace_save', path: null }));
ui['open-default-workspace'].addEventListener('click', () => perform({ kind: 'workspace_open' }));
renderHarnessTable();
ui['harness-close'].addEventListener('click', () => ui['harness-dialog'].close());
ui['harness-dialog'].addEventListener('close', () => {
  const client = activeClient;
  const action = activeAction;
  activeClient = undefined;
  activeAction = undefined;
  const buttons = Array.from(ui['harness-rows'].querySelectorAll('[data-client]')).filter((item) => item.dataset.client === client);
  (buttons.find((item) => item.dataset.action === action) ?? buttons[0] ?? ui['harness-refresh']).focus();
});
ui.attach.addEventListener('click', () => perform({
  kind: 'attach', client: activeClient, profile: activeClient === 'dsh' ? ui['harness-profile'].value : null,
  installation: ui['harness-installation'].value || null,
}));
ui.detach.addEventListener('click', () => perform({ kind: 'detach', client: activeClient }));
ui['workspace-open'].addEventListener('click', () => perform({ kind: 'client_workspace', client: activeClient, open: true }));
ui['workspace-copy'].addEventListener('click', () => copyField(ui['workspace-address'], setHarnessActionState));
ui['generic-name'].addEventListener('input', () => {
  ui['generic-connection'].hidden = true;
  ui['generic-config'].value = '';
  reconcile();
});
ui['generic-prepare'].addEventListener('click', () => perform({ kind: 'client_config', name: genericName() }));
ui['generic-revoke'].addEventListener('click', () => perform({ kind: 'client_revoke', name: genericName() }));
ui['generic-copy'].addEventListener('click', () => copyField(ui['generic-config'], setHarnessActionState));
ui.preserve.addEventListener('click', () => perform({ kind: 'uninstall_preserve' }));
ui['show-purge'].addEventListener('click', () => {
  ui['purge-form'].hidden = false;
  ui['show-purge'].setAttribute('aria-expanded', 'true');
  ui.confirmation.focus();
});
ui['cancel-purge'].addEventListener('click', () => {
  closePurge();
  ui['show-purge'].focus();
});
ui.confirmation.addEventListener('input', reconcile);
ui['purge-form'].addEventListener('submit', (event) => {
  event.preventDefault();
  if (!ui.purge.disabled) perform({ kind: 'uninstall_purge', confirmation: ui.confirmation.value });
});
ui['workbench-target'].addEventListener('change', () => {
  reconcile();
  try {
    localStorage.setItem(workbenchPreferenceKey, workbenchTarget());
    setWorkbenchStatus(copy('已保存默认打开方式。', 'Default opening method saved.'));
  } catch {
    setWorkbenchStatus(copy('无法保存偏好。本次选择仍可使用。', 'Could not save the preference. This session will use your selection.'), true);
  }
});

async function performWorkbench(action) {
  if (busy || !core) return;
  busy = true;
  ui['workbench-address'].hidden = true;
  setWorkbenchStatus(action === 'address' ? copy('正在检查工作台地址…', 'Checking the workspace address…')
    : copy('正在打开研究工作台…', 'Opening the research workspace…'));
  reconcile();
  try {
    const appearance = action === 'in_app' ? preferences.appearance() : undefined;
    const { status: observed, address, error } = await core.invoke('desktop_open_workbench', { action, appearance });
    if (observed) renderStatus(observed, { keepPortDraft: true });
    else setStatusUnknown();
    if (error) {
      setWorkbenchStatus(reportHostError(error), true);
      return;
    }
    if (action !== 'address') {
      setWorkbenchStatus(action === 'browser' ? copy('已在系统浏览器中打开工作台。', 'Opened the workspace in the system browser.')
        : copy('已在应用内打开工作台。', 'Opened the workspace in the app.'));
      return;
    }
    try {
      await navigator.clipboard.writeText(address);
      setWorkbenchStatus(copy('已复制工作台地址。', 'Workspace address copied.'));
    } catch {
      ui['workbench-address'].value = address;
      ui['workbench-address'].hidden = false;
      ui['workbench-address'].focus();
      ui['workbench-address'].select();
      setWorkbenchStatus(copy('剪贴板不可用。请按 Ctrl+C 复制已选中的地址。', 'Clipboard unavailable. Press Ctrl+C to copy the selected address.'), true);
    }
  } catch (error) {
    setStatusUnknown();
    setWorkbenchStatus(reportHostError(error), true);
  } finally {
    busy = false;
    reconcile();
  }
}

ui['open-workbench'].addEventListener('click', () => performWorkbench(workbenchTarget()));
ui['open-workbench-alternate'].addEventListener('click', () => performWorkbench(alternateWorkbenchTarget()));
ui['copy-workbench-address'].addEventListener('click', () => performWorkbench('address'));
ui.copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(ui['command-text'].value);
    showCopy(ui.copy, copy('已复制', 'Copied'));
    setTimeout(() => showCopy(ui.copy, copy('复制命令', 'Copy command')), 1200);
  } catch {
    ui['command-text'].select();
    setResult(copy('已选中命令。按 Ctrl+C 复制。', 'Command selected. Press Ctrl+C to copy it.'));
  }
});

reconcile();
if (core) {
  perform({ kind: 'status' });
  loadCloseBehavior();
}
else setStatusUnknown();

window.__TAURI__?.app?.getVersion?.().then((version) => {
  if (!version) return;
  showCopy(ui['desktop-version'], copy(`管理台版本 ${version}`, `Manager version ${version}`));
  ui['desktop-version'].hidden = false;
}).catch(() => {
  // Version display is optional when the host does not expose package metadata.
});
