# FinDashboard Windows 桌面研究版

## Windows 原生运行时（#597）

Windows 桌面研究版以原生离线 MSIX 发行，支持带系统 WebView2 的 Windows 11 x64。
MSIX 携带 Python 3.12、PostgreSQL 16、研究 Web 和合成入门包。系统 WebView2 可用时，首次安装、启动和样例研究均可断网完成。

Rust 宿主用 Windows Job Object 托管私有数据库、Web/MCP 网关和 worker。数据库及
网关仅监听本机回环。系统进程列表中可见这些子进程，系统服务列表里无需新增 PostgreSQL 服务。
从 MSIX 实际启动服务时，管理台会在受保护的本机目录复制并校验数据库、研究计算和版本管理组件。
开发仓库通过 `make dev` 独立启动并使用自己的数据库与工作区。独立 Docker 研究服务采用自己的 Compose 项目、服务镜像和数据卷。 [Docker 服务部署](research-edition.md)

启用自定义研究代码时，宿主以安装包清单校验并复制一份共享 Python 运行时，供 Windows AppContainer 使用。
AppContainer 可只读访问该运行时和本次冻结输入，并写入独立输出目录。Windows 加载器使用唯一的
`registryRead` capability 读取系统程序集配置，网络能力保持关闭。Job Object 管理 CPU、
内存、进程数和墙钟限额。
宿主与沙箱共享 Windows 内核，隔离适用于个人本机研究；多租户需要独立虚拟机边界。
在工作台访问 `/api/research-edition/health` 可核对沙箱的配置状态和驱动类型。

## 安装和首次研究

发行列表中只有带原生 MSIX 附件的研究版可用于这条安装路径。未提供附件时请等待对应发行，其他预览版及源码归档不能覆盖安装本机研究版。

1. 从同一个 `research-vX.Y.Z` Release 下载 `FinDashboard-Research-Native-X.Y.Z-windows-amd64.msix` 和 `SHA256SUMS`。用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 核对安装包校验和。双击已签名的 MSIX 安装，再从开始菜单打开 FinDashboard Research。 [GitHub Releases](https://github.com/Caspian-Lin/FinDashboard/releases)
2. 首次点击「初始化并打开工作台」。管理台校验离线组件，准备本机研究数据库，确认服务就绪后按偏好打开工作台。离线练习无需配置 Tushare 或外部助手。以后可以分别启动服务和打开工作台。端口被占用时展开「启动选项」，正式版默认 `8276`，预览版默认 `8376`。
3. 在工作台首页先看只读样例报告。要自己运行时，选择「在本机复现」，依次确认合成数据、练习目标、策略版本和预检结果。也可手工从「数据基座 → 同步与发布 → 冻结发布包」选择「预览随包合成样例」，核对 `synthetic-starter-v1` 和冻结发布校验和后确认导入。任务成功后，用合成候选 `FBDEMO01.SH` 至 `FBDEMO08.SH` 和基准 `FBDEMOIDX.SH`，按研究版指南中的周频样例保存、发布无代码策略并发起研究。
4. 想用自己的数据或助手时，再展开「接入真实行情数据源」或「外部助手（Agent 接入）」。选定客户端后按提示接入、验连并检查授权。 [固定样例的输入与步骤](research-edition.md#离线入门包)

### 等待本机服务就绪

启动时请保持管理台开启。服务区会显示当前在检查安装文件、准备哪一组组件、启动数据库还是确认工作台状态。准备多个组件时可能需要几分钟。文件计数只表示**当前这一组**已经核验的数量。进入下一组时会重新计数。准备数据库、启动服务等步骤仅显示阶段。最后一组文件核验完后，还要等待管理台确认服务就绪。

如果启动未确认，请先查看服务区的提示。端口冲突时可以在「启动选项」中换一个端口。准备文件失败时检查磁盘可用空间和目录访问权限。数据库阶段失败时先保留原数据并检查诊断，避免清空实例。切换端口失败后，刷新状态核对原服务是否恢复。

「运行诊断」显示当前操作、退出码和耗时。展开「日志与命令」可查看脱敏输出并复制等价 PowerShell 命令。端口占用时填写其他本机端口。安装包校验失败时重新下载同一 Release 的 MSIX。

管理台顶部可切换中英文及浅色、深色主题，重开管理台时沿用上次选择。向下滚动可访问数据源、诊断和维护。研究工作台的语言和主题在工作台内设置。如果服务不可用，内嵌窗口的恢复页使用创建窗口时的管理台偏好。管理台主标题下方显示当前版本，安装预览版后可用它核对下载文件中的版本号。

「研究工作台」提供应用内打开、系统默认浏览器和复制地址，默认使用独立的 WebView2 窗口。「默认打开方式」保存于当前控制台。每次打开或复制都会重新检查本实例和已生效的回环端口。修改端口后先点击「应用端口」，再用工作台入口打开新地址。若浏览器无法打开，可检查系统默认浏览器或复制地址。如果剪贴板不可用，控制台会选中可手动复制的地址。主机操作由管理窗口提供。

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

Codex 按研究版渠道显示插件。连接成功后完全退出并重新打开 Codex，再新建本机项目会话，使会话加载更新后的插件配置。

## 重启、备份与卸载

同一渠道升级前，先记下一个已完成的课题、运行和数据发布版本。备份完成后直接安装同渠道、更高版本的已签名安装包。升级后在原课题打开同一份报告，核对版本和数据校验和。源码环境可按[工作台全流程验收](research-workbench-acceptance.md#同渠道升级前后回读)生成只读核对摘要。

关闭工作台不会停止研究服务。管理台的「备份、恢复与卸载」显示当前实例目录，操作前核对目录与安装渠道。先确认后台任务，再彻底退出管理台并备份整个目录，单独的数据发布包不包含课题与运行报告。重装后先在工作台核对原课题、运行和数据版本，再按需重新接入外部助手。

同一 Windows 会话中重复打开同一个桌面研究版时，会恢复并聚焦已经运行的管理台，包括最小化或收进托盘的窗口。重复启动不会再次启动研究服务。退出管理台后可以重新打开，并继续使用原来的课题与运行。

桌面研究版与仓库 `make dev` 各用自己的数据和端口。`make dev` 默认前端使用 `5173`，开发数据库由仓库的 `.env` 配置。两个入口可按任意顺序启动，管理台中的停止操作只作用于当前桌面实例。

管理台「Agent 接入」按客户端汇总本机安装方式和 MCP 配置状态。接入或解除的具体步骤显示在对应客户端的操作窗口。通用接入先准备配置，客户端实际生效须以它的 MCP 列表为准。ZCode、Cursor、Copilot 与 Claude Desktop 支持检测常用用户级配置，无法确认的手动配置显示为待确认。 [ZCode MCP 配置](https://zcode.z.ai/cn/docs/mcp-services)

安装方式下方显示实际路径。同一客户端装有多个版本时，在接入窗口先选择安装位置。OpenCode 会使用所选版本的项目级 MCP 格式。Claude Desktop 可通过 Windows MSIX 包识别，模型服务或订阅设置由客户端自行管理。

DeepSeek Harness 的 `desktop` 用于桌面应用，`web` 用于浏览器界面，`headless` 用于无图形界面的命令和脚本，`acp` 用于编辑器或其他 ACP 客户端。桌面接入前先完全退出 DeepSeek Harness，接入后重新打开，在「插件 → 已安装」查看 FinDashboard Research。旧版直接连接固定端口的配置可点击「修复接入」，改用自动找到当前实例端口的本机桥接。 [DeepSeek Harness Desktop](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/desktop/README.md) · [DeepSeek Harness MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

Antigravity Desktop 单独检测，接入写入所选工作区的 \`.agents/mcp_config.json\`。在桌面应用中把对应目录作为项目打开。使用同一工作区的 Antigravity 客户端会遵循 Google 的工作区配置规则。 [Antigravity 配置发现](https://antigravity.google/docs/customization-discovery/)

默认工作区位于 Windows「文档」中的 `FinDashboard Research`（预览版使用 `FinDashboard Research Preview`）。在 Harness 中把这个目录作为项目打开，再开一个会话让 Agent 在项目里开展研究。管理台可保存其他本地目录或恢复默认位置。已经接入的 DeepSeek Harness 和 OpenCode 保留自己的工作区，并在该客户端的使用说明中显示路径。

默认点击右上角关闭按钮会把管理台收进 Windows 托盘。左键点托盘图标可恢复管理台，研究服务和 MCP 在驻留期间继续运行。在「窗口设置」可将关闭按钮改为「退出并停止研究服务」。托盘右键「彻底退出」也执行这一操作，保留当前实例的研究数据。

彻底退出前，管理台会查询仍在排队、执行、等待重试或等待取消的后台任务。如果有任务，或者暂时无法取得队列状态，Windows 会弹窗确认，默认保留应用。重新启动后在 Web 的「任务中心」查看各任务的恢复结果。

### 原生实例

- 正式版数据位于 `%LOCALAPPDATA%\FinDashboard\ResearchDesktop`，预览版位于 `%LOCALAPPDATA%\FinDashboard\ResearchDesktopPreview`。退出管理台后备份完整实例目录，把数据库和实例私有配置保存在同一份备份。需要还原时先停止服务，使用原 Windows 用户恢复到对应渠道的目录，再核对原课题、运行和冻结发布校验和。更换 Windows 用户或电脑后重新接入 Harness，DPAPI 凭据依赖原 Windows 用户。
- 「卸载并保留研究数据」会解除本实例的 Harness 接入、停止研究服务并移除应用包。重装同渠道后可用原 Windows 用户回读研究数据。
- 「彻底卸载」会先显示当前实例清理范围。确认后关闭研究服务，清理该实例的数据、接入和 WebView2 配置，再移除应用包。手动导出的包与其他文档由用户管理。
- Windows「已安装的应用」会移除包注册和 Windows 管理的应用数据。研究实例目录和外部 Harness 配置需要在管理台清理。 [MSIX 卸载行为](https://learn.microsoft.com/windows/msix/desktop/desktop-to-uwp-behind-the-scenes#uninstallation)

首次安装正式版之前，在预览版管理台卸载并按需保留研究数据。旧 MSI 预览和 MSIX 使用不同的 Windows 安装身份。迁移前先在 MSI 预览的管理台保留数据卸载，再在 Windows 设置移除旧 MSI。安装 MSIX 后继续使用对应渠道的研究目录。

首发初始化使用独立的空库并执行 Alembic 首发基线。Windows 预览版管理台可从末版 MSI 使用的 `b7d1e94c3a26` 升级到首发基线，保留同一实例的研究记录和文件。迁移前先停止服务并备份实例。含行内因子序列的旧库会停止升级并保留数据，`gateway.log` 记录 `native_preview_inline_factor_series`。正式版和其他旧 revision 仍使用独立数据库。

## 构建与验收

在 Windows x64 工作树运行：

```powershell
make research-desktop
make research-desktop VERSION=250.0.18043 OFFLINE=1
make research-desktop PRODUCTS=starter
```

`make research-desktop-native` 使用同一构建入口。省略 `VERSION` 时从本地预览构建的最新版本递增。三段产品版本在 MSIX 清单中追加 `.0`。本机签名热更新可传 `-Version X.Y.Z-alpha.N`，对应 MSIX `X.Y.Z.N`。覆盖安装须沿用当前包的发布者证书和包名。可用 `PRODUCTS` 选择 `msix`、`starter` 和 `bundle`，以逗号分隔。`OFFLINE=1` 只适用于依赖已齐全的缓存。默认产物位于 `.tmp/desktop-native-msix/<版本>/`，包含 MSIX、合成样例、候选清单和内部验收用 ZIP。ZIP 内附 `SHA256SUMS`。

可从普通 PowerShell 构建。脚本在仓库目录先检查 `uv.lock`，再组装 Python 运行时。可用 `UV` 指定绝对的 `uv` 路径。脚本查找 Cargo 和 x64 C++ 工具链，最后使用 Windows SDK 的 MakeAppx 打包。

本地预览默认不签名，仅用于 Windows 11 测试。可在管理员 PowerShell 执行 `Add-AppxPackage -Path <MSIX绝对路径> -AllowUnsigned`，再从开始菜单打开 FinDashboard Research Preview。正式构建从当前用户的证书存储签名，可通过 `FINBOARD_MSIX_SIGNING_THUMBPRINT` 指定证书。 [Microsoft 无签名 MSIX 测试说明](https://learn.microsoft.com/windows/msix/package/unsigned-package)

正式发行由 `research-vX.Y.Z` 定版。签名 CI 使用 `FINBOARD_MSIX_SIGNING_PFX` 和 `FINBOARD_MSIX_SIGNING_PASSWORD`。GitHub Release 附件包含已签名的 MSIX、`SHA256SUMS` 和发布清单，也可提供合成样例 ZIP。

验收在干净的 Windows 11 x64 机器上进行，用系统 WebView2 验证断网首装、首次研究、停启回读和卸载。使用同一个 MSIX 候选记录构建提交、安装包校验和、结果标识和脱敏证据。 [桌面端到端验收](research-desktop-e2e.md#windows-原生离线候选)
