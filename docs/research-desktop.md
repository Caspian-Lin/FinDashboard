# FinDashboard Windows 桌面研究版

## Windows 原生运行时（#597）

原生离线 MSI 携带 Python 3.12、PostgreSQL 16、研究 Web 和合成入门包。Windows x64
需要系统 WebView2。安装后从管理台启动服务，再在工作台的「数据基座 → 同步与发布 →
冻结发布包」预览并确认导入随包样例。

Rust 宿主用 Windows Job Object 托管私有数据库、Web/MCP 网关和 worker。数据库及
网关仅监听本机回环。系统进程列表中可见这些子进程，系统服务列表里无需新增 PostgreSQL 服务。
开发仓库仍可通过 `make dev` 独立启动并使用自己的数据库与工作区。

启用自定义研究代码时，Windows AppContainer 的文件访问限定在共享 Python 运行时、
本次冻结输入和独立输出目录。共享运行时和冻结输入只读。Windows 加载器使用唯一的
`registryRead` capability 读取系统程序集配置，网络能力保持关闭。Job Object 管理 CPU、
内存、进程数和墙钟限额。
宿主与沙箱共享 Windows 内核，隔离适用于个人本机研究；多租户需要独立虚拟机边界。
在工作台访问 `/api/research-edition/health` 可核对沙箱的配置状态和驱动类型。

## Docker 版参考

原 Docker 构建可生成离线 MSI 与在线 ZIP，用于兼容验证。离线 MSI 需提前安装 WebView2 和已切换至 Linux 容器的 Docker Desktop。离线包包含固定版本研究镜像、PostgreSQL 镜像和合成入门数据。在线 ZIP 可通过命令行接入 Codex、DSH 或 OpenCode，安装时从镜像仓库获取镜像。 [在线 ZIP 指南](research-edition.md)

## 安装和首次研究

1. 从同一 Release 获取 MSI 和校验清单，核对文件的 SHA-256 后安装并打开 FinDashboard Research。原生版使用 `SHA256SUMS`。旧 Docker 版使用 `SHA256SUMS-desktop`。
2. 在管理窗口确认本机端口后点击「安装并启动」。正式版默认 `8276`，预览版默认 `8376`。原生版校验离线运行时，初始化或恢复私有 PostgreSQL，再启动网关与 worker。若使用旧 Docker 包，先启动 Docker Desktop 的 Linux 引擎。安装器校验归档及镜像身份，通过 Compose 的禁止拉取模式启动服务并迁移数据库。
3. 打开「研究工作台」，在「数据基座 → 同步与发布 → 冻结发布包」选择「预览随包合成样例」，核对 `synthetic-starter-v1` 和冻结发布校验和后确认导入。任务成功后，用合成候选 `FBDEMO01.SH` 至 `FBDEMO08.SH` 和基准 `FBDEMOIDX.SH`，按研究版指南中的周频样例保存、发布无代码策略并发起研究。
4. 打开「Agent 接入」，展开「检测本机客户端」。在「一键接入」选择客户端，点击「接入并验连」，按客户端旁的步骤打开项目或启用插件。 [固定样例的输入与步骤](research-edition.md#离线入门包)

「运行诊断」显示进度、退出码和耗时。展开「日志与命令」可查看脱敏输出并复制等价 PowerShell 命令。端口占用时填写其他本机端口。Docker 不可用时先恢复 Docker，再刷新状态并重试。归档校验失败时重新下载同一 Release 的 MSI。

管理台顶部可切换中英文及浅色、深色主题，重开管理台时沿用上次选择。向下滚动可访问数据源、诊断和维护。研究工作台的语言和主题在工作台内设置。如果服务不可用，内嵌窗口的恢复页使用创建窗口时的管理台偏好。管理台主标题下方显示当前版本，安装预览版后可用它核对下载文件中的版本号。

「研究工作台」提供应用内打开、系统默认浏览器和复制地址，默认使用独立的 WebView2 窗口。「默认打开方式」保存于当前控制台。每次打开或复制都会重新检查本实例和已生效的回环端口。修改端口后先点击「应用端口」，再用工作台入口打开新地址。若浏览器无法打开，可检查系统默认浏览器或复制地址。如果剪贴板不可用，控制台会选中可手动复制的地址。主机操作由管理窗口提供。桌面版的 Docker 项目默认为 `finboard-research-desktop`，在线 ZIP 使用 `finboard-research`。

如果打开或复制时发现服务已停止，研究服务和工作台会同时更新。服务恢复后点击「刷新状态」，就绪时可直接重试。浏览器、内嵌窗口或剪贴板失败时，工作台会显示对应原因，研究服务仍显示已确认的状态。

应用内工作台共用一条顶栏，右侧依次是研究入口、主题切换、最小化、最大化和关闭。窗口按钮沿用管理台样式。可拖动顶栏留白，双击最大化或还原。拖到屏幕边缘，或使用 Windows 的贴靠快捷键，即可使用系统布局。旧版 WebView2 若缺少拖拽区域能力，会使用独立的 Windows 标题栏。 [Microsoft WebView2 拖拽区域](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2settings9?view=webview2-1.0.3912.50)

## Tushare 数据源

在「Tushare 数据源」输入获准使用的 Token，再点击「保存并重启研究服务」。研究版在保存前检查日线权限并登记沪深交易日历。凭据保存在当前实例的受限文件中。日志、等价命令和接口检查结果只显示脱敏状态。

「检查权限」无需重新输入 Token。展开检查结果可分别查看股票日线、复权、指数、每日指标、财务数据及配置时的交易日历状态。若界面提示配置已保存、服务重启未确认，请刷新状态，再启动研究服务。Web 的数据源状态用于查看配置并继续同步、发布。 [研究数据同步示例](research-edition.md#自备数据源)

## Agent 接入

展开「检测本机客户端」可查看桌面版、命令行和 Codex 编辑器扩展，以及 Microsoft Store、npm、WinGet、Scoop 等安装来源。

| 一键客户端 | 接入后使用 | 解除接入 |
|---|---|---|
| Codex | 完全重开桌面版或 CLI。打开插件列表，启用当前渠道的桌面研究插件，再打开本机项目并新建会话。同一 Codex 配置目录下的桌面版、CLI 和 IDE 扩展共用接入。 | 点击「解除接入」，或在 Codex 的插件列表移除当前渠道的桌面研究插件，再重开会话。 |
| DeepSeek Harness | 使用所选 profile，打开管理台提供的工作区。需要时检查 FinDashboard MCP 和 skill-filesystem。 | 点击「解除接入」，或在所选 profile 的插件列表移除 FinDashboard MCP。 |
| OpenCode | 用桌面版打开管理台提供的工作区，或在同一目录运行 OpenCode CLI。 | 点击「解除接入」，或在工作区的 opencode.jsonc 移除对应条目。 |
| Claude Code | 重开 Claude Code，在本机项目用 /mcp 确认。 | 点击「解除接入」，或移除用户级配置中的该服务器。 |
| Gemini CLI | 重开 Gemini CLI，在本机项目用 /mcp 确认。 | 点击「解除接入」，或从用户 settings.json 移除该服务器。 |

在「通用 MCP 客户端」选择客户端，点击「显示接入配置」再复制。配置用本机 stdio 桥接。

| 手动客户端 | 接入后使用 | 解除接入 |
|---|---|---|
| ZCode | 在「设置 → MCP 服务器 → 新建」选 JSON 和用户范围，粘贴后开新会话。当前会话可用 /reload。 | 打开该服务器的编辑页，点击删除。 |
| Cursor | 在 Customize 的 MCP 管理打开用户配置，将条目合并到 ~/.cursor/mcp.json，随后启用。 | 在 Customize 移除服务器，或从同一文件删除该条目。 |
| VS Code | 在本机 Copilot 会话打开 Chat: Open Customizations → MCP Servers，使用 Copilot Global，将条目合并到 ~/.copilot/mcp-config.json 后启动。 | 从 MCP Servers 卸载，或从 Copilot Global 移除该条目。 |
| GitHub Copilot CLI | 合并 ~/.copilot/mcp-config.json 后重开 CLI。使用 Copilot Global 的 VS Code 可共用。 | 删除同一文件中的条目，再重开 CLI。 |
| Claude Desktop | 在 Settings → Developer → Edit Config 合并 claude_desktop_config.json，完全退出后重开。 | 从该文件删除同名条目，再重开客户端。 |
| 其他本机客户端 | 添加 stdio 服务器，填写命令和参数，保存并启用。 | 从客户端 MCP 列表删除同名服务器。 |

管理台的「解除本机连接」会停用接入凭据。对于 ZCode、Cursor、Copilot Global 和 Claude Desktop，管理台也会移除常见用户级配置中指向当前实例的条目。安装在自定义位置或项目级的手动条目，可按表中步骤移除。重开客户端或会话后生效。桌面接入默认可读取研究数据、保存课题和提交研究运行，凭据由本机桥接保管。 [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [ZCode MCP](https://zcode.z.ai/cn/docs/mcp-services) · [Cursor MCP](https://cursor.com/docs/mcp) · [Copilot MCP 配置](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

原生版 Codex 验连成功后会替换同渠道的旧 Docker 桌面插件。独立 ZIP 接入使用自己的市场，若旧版仍显示同名，可在插件详情按市场辨认。新会话会加载重开 Codex 时启用的插件。

## 重启、备份与卸载

同一 Windows 会话中重复打开同一个桌面研究版时，会恢复并聚焦已经运行的管理台，包括最小化或收进托盘的窗口。重复启动不会再次启动研究服务。退出管理台后可以重新打开，并继续使用原来的课题与运行。

桌面研究版与仓库 `make dev` 各用自己的数据和端口。`make dev` 默认前端使用 `5173`，开发数据库由仓库的 `.env` 配置。两个入口可按任意顺序启动，管理台中的停止操作只作用于当前桌面实例。

管理台「Agent 接入」按客户端汇总本机安装方式和 MCP 配置状态。接入或解除的具体步骤显示在对应客户端的操作窗口。通用接入先准备配置，客户端实际生效须以它的 MCP 列表为准。ZCode、Cursor、Copilot 与 Claude Desktop 支持检测常用用户级配置，无法确认的手动配置显示为待确认。 [ZCode MCP 配置](https://zcode.z.ai/cn/docs/mcp-services)

安装方式下方显示实际路径。同一客户端装有多个版本时，在接入窗口先选择安装位置。OpenCode 会使用所选版本的项目级 MCP 格式。Claude Desktop 可通过 Windows MSIX 包识别，模型服务或订阅设置由客户端自行管理。

DeepSeek Harness 的 `desktop` 用于桌面应用，`web` 用于浏览器界面，`headless` 用于无图形界面的命令和脚本，`acp` 用于编辑器或其他 ACP 客户端。桌面接入前先完全退出 DeepSeek Harness，接入后重新打开，在「插件 → 已安装」查看 FinDashboard Research。旧版直接连接固定端口的配置可点击「修复接入」，改用自动找到当前实例端口的本机桥接。 [DeepSeek Harness Desktop](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/desktop/README.md) · [DeepSeek Harness MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

Antigravity Desktop 单独检测，接入写入所选工作区的 \`.agents/mcp_config.json\`。在桌面应用中把对应目录作为项目打开。使用同一工作区的 Antigravity 客户端会遵循 Google 的工作区配置规则。 [Antigravity 配置发现](https://antigravity.google/docs/customization-discovery/)

默认工作区位于 Windows「文档」中的 `FinDashboard Research`（预览版使用 `FinDashboard Research Preview`）。在 Harness 中把这个目录作为项目打开，再开一个会话让 Agent 在项目里开展研究。管理台可保存其他本地目录或恢复默认位置。已经接入的 DeepSeek Harness 和 OpenCode 保留自己的工作区，并在该客户端的使用说明中显示路径。

默认点击右上角关闭按钮会把管理台收进 Windows 托盘。左键点托盘图标可恢复管理台，研究服务和 MCP 在驻留期间继续运行。在「窗口设置」可将关闭按钮改为「退出并停止研究服务」。托盘右键「彻底退出」也执行这一操作，保留当前实例的研究数据。

### 原生实例

- 正式版数据位于 `%LOCALAPPDATA%\FinDashboard\ResearchDesktop`，预览版位于 `%LOCALAPPDATA%\FinDashboard\ResearchDesktopPreview`。退出管理台后备份完整实例目录，把数据库和实例私有配置保存在同一份备份。需要还原时先停止服务，使用原 Windows 用户恢复到对应渠道的目录，再核对原课题、运行和冻结发布校验和。更换 Windows 用户或电脑后重新接入 Harness，DPAPI 凭据依赖原 Windows 用户。
- 在「安装维护与卸载」选择「卸载并保留研究数据」，再从 Windows「已安装的应用」卸载管理程序。该操作会解除当前实例的 Harness 接入，重装后可重新接入并继续使用原研究数据。同渠道直接升级会保留接入。旧 Docker 版数据保留在原状态目录与卷中，冻结发布包可由用户在原生工作台导入。
- 「彻底卸载」会先显示当前实例清理范围。确认后关闭研究服务，清理该实例的数据、接入与 WebView2 配置，再从 Windows 卸载管理程序。手动导出的包与其他文档由用户管理。
- 直接从 Windows「已安装的应用」卸载时，安装程序会以当前普通用户身份尝试解除接入。使用管理员终端或系统账户静默卸载时，先在对应用户的管理台解除接入。

### Docker 兼容实例

- 停止后重新启动，原课题、研究运行与冻结发布可继续读取。升级前备份桌面项目的 `finboard-research-desktop_postgres`、`finboard-research-desktop_research` 卷和 `%LOCALAPPDATA%\FinDashboard\Desktop`。其中数据库口令与卷配套，选用同一份备份。Codex 的 DPAPI 凭据只供原 Windows 用户使用，迁移后重新接入。
- 在「安装维护与卸载」选择「卸载并保留研究数据」，以保留卷与恢复配置。随后可从 Windows「已安装的应用」卸载管理程序。重装同版或兼容新版本后点击「安装并启动」，接着恢复 Codex 接入。
- 彻底卸载会列出清理范围，并要求输入确认文字。它同时清理本实例的卷与本机状态，适用于确认无需恢复或已经备份的情况。清理会报告并保留被其他容器使用或身份无法证实的镜像标签。Docker 不可用或操作中断时，窗口报告未完成的步骤，恢复依赖后可重试。

## 构建与验收

### 原生离线 MSI

在 Windows x64 工作树运行 `make research-desktop-native VERSION=250.0.18042` 生成预览包。版本参数必须是尚未产出的 Windows Installer 三段版本。使用 `OFFLINE=1` 从已填充的下载、npm 和 Cargo 缓存构建。默认产物写入 `.tmp/desktop-native-msi/<版本>/`，包含 MSI、合成样例、候选清单和完整产物 ZIP。候选 ZIP 内提供 `SHA256SUMS`。

PR 运行常规检查和独立的 Windows AppContainer 检查。完整构建与安装验证按需执行。正式原生发行以 `research-vX.Y.Z` 的三段版本生成。验收记录安装包字节数和 SHA-256，分别计量首次就绪、样例导入、worker 运行和结果可读时间。 [桌面端到端验收](research-desktop-e2e.md#windows-原生离线候选)

### Docker 兼容包

`scripts/package_research_desktop.py` 将从 Release 构建取得的研究镜像、固定 PostgreSQL 镜像、Windows 安装器及合成包打入 MSI 资源。镜像归档使用流式 gzip。发布工作流记录两个镜像 ID、归档字节数、MSI 及 SHA-256。Windows 构建执行 `cd desktop`、`npm ci`、`npm run build`。首次启动计量从点击「安装并启动」至状态就绪，另记归档导入、合成数据导入、worker 运行和结果可读时间。

Windows 11 与 Docker Desktop 29.6.2 的一次本地复测中，原始镜像归档为 989,140,992 字节，流式压缩后为 365,537,205 字节。冷载、空库迁移至 loopback 就绪共 147.832 秒，同机还有构建与基准任务。另一轮隔离测试的合成研究运行耗时 1.908 秒，提交至可读 2.142 秒，停启至就绪 13.878 秒。

- Windows 桌面和接入脚本的 PR 运行 Tauri、界面与宿主测试。旧版 Docker 研究镜像只在显式推送 `research-docker-v*` 标签时构建。宿主测试使用隔离配置验证归档、端口和卸载恢复。
- 本仓库以 `feat/research-desktop-` 开头且命中 Docker 兼容工作流路径的 PR 会产出 `research-desktop-pr-msi`。预览包用独立的 Windows 产品、Docker 项目、本机状态和 `8376` 端口，构建版本区分运行及重试。正式版的默认端口为 `8276`。
- 用已有的匹配资源调试桌面壳时，可单独下载同一次执行的 `research-desktop-pr-app`。产物包含程序和候选清单，在隔离目录中验证 `desktop_app.sha256` 后与本机 `edition` 资源配合使用。需要验证完整安装或升级时使用 MSI。
- 本地端到端脚本在独立 Docker 项目中复测离线导入、真实研究、重装和 Codex CLI 权限切换。 [桌面端到端验收](research-desktop-e2e.md)
- 发布验收在具备前置依赖的干净 Windows x64 环境阻断 Docker Hub 和 GHCR。安装 MSI，从管理界面导入合成包并在工作台完成运行。分别验证真实 Codex 的只读、课题与研究运行、切回只读三次授权。
- 用同一 `RT-`、`RR-` 与冻结发布校验和复核停启、升级和保留卸载再重装。另启第二个 Docker 项目，验证两种卸载和故障重试只作用于选中的桌面实例。这覆盖 `phase1_doc.md` §3.4 第 11 项的恢复要求。

### 本地 Docker 预览 MSI 和 ZIP

正式 MSI 的 Windows Installer 产品版本取发布标签 `research-vX.Y.Z` 的 `X.Y.Z`。GitHub PR 预览使用 `250.minor.patch`，其中 `minor = floor((run_number - 1) / 256)`，`patch = ((run_number - 1) % 256) × 256 + run_attempt - 1`。文件名和候选清单记录 MSI 内部读到的 `ProductVersion`。

在 Windows x64 的仓库工作树运行。`make research-desktop` 默认使用 Windows 自带的 Windows PowerShell 5.1，也可以用 `DESKTOP_POWERSHELL=pwsh` 选择已安装的 PowerShell 7。脚本使用主工作树的 Python 环境、本机已有研究镜像和 `%LOCALAPPDATA%\FinDashboard\DesktopBuild` 下的构建缓存。构建 MSI 时还需要 Visual Studio x64 C++ 编译环境、Node.js、Rust MSVC、npm/Cargo 依赖缓存和 WiX。需要 Docker 时请使用 Linux 容器模式。

```powershell
make research-desktop
make research-desktop PRODUCTS=starter,zip
```

每次调用预留一次版本号。默认取已安装预览版、现有版本目录和上一次预留版本的最大值，再加一。只打部分产物或中途失败也占用该版本号。可用 `VERSION` 显式指定更高的预览版本，也可用 `APP_IMAGE` 指定另一张本机研究镜像。

四种产物写到**主工作树**的 `.tmp/desktop-msi-local/<版本>/`。

| `PRODUCTS` | 产物 |
| --- | --- |
| `msi` | 内含 Docker 镜像和样例数据的离线 Windows MSI |
| `starter` | 可单独导入的 `synthetic-starter-v1.zip` |
| `bundle` | 完整产物 ZIP，包含同一 MSI、样例 ZIP、`SHA256SUMS` 和候选 JSON |
| `zip` | 从仓库脚本、Compose 与研究 Skill 打包的 Windows 运行模式 ZIP，使用本机同版本 Docker 镜像 |

默认生成全部四种。只选 `bundle` 仍会构建 MSI 和样例，外层只输出完整产物 ZIP。缓存、版本记录和中间文件放在产物目录之外，失败时会保留已经生成的产物。

可用 `STARTER_ZIP` 复用已有样例、`DESKTOP_PYTHON` 指定 Python、`CARGO_TARGET_DIR` 指定带 `.tauri/WixTools314` 的 Cargo 目标目录、`DESKTOP_CACHE` 指定缓存、`DESKTOP_OUTPUT` 指定产物目录。没有 GNU Make 时，可直接运行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_research_desktop_local.ps1`。

只改 Web 时，可在 `web` 中用缓存依赖构建研究版，再用 `WEB_DIST` 覆盖镜像里的静态文件。后端、迁移或镜像依赖有变化时，先构建对应的研究镜像，再传入 `APP_IMAGE`。

```powershell
Push-Location .\web
npm ci --offline
$env:VITE_FINBOARD_RESEARCH_EDITION = 'true'
npm run build
Pop-Location
make research-desktop WEB_DIST=web/dist
```

从数据基座的「同步与发布」可打开[冻结发布包](research/release-bundles.md)操作。
