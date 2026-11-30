# Windows 桌面研究版端到端验收

## Windows 原生离线候选

在干净的 Windows 11 x64 测试机或虚拟机上使用系统 WebView2。开始前确认系统没有研究版安装及实例状态。固定候选的 Git 提交、MSI 产品版本、字节数和 SHA-256。从 `windows-native-research-msi` 取候选时，使用同一执行的内部验收 ZIP。正式候选使用同一 `research-vX.Y.Z` Release 的 MSI、`SHA256SUMS` 和 `desktop-local-candidate.json`。若单独下载了合成样例，也核对其文件校验和。

1. 断开外网后双击 MSI，完成图形首装并打开管理台。核对管理台版本和当前渠道。在管理台启动私有 PostgreSQL、应用迁移、研究 Web/MCP 网关和 worker。记录首次就绪时间以及 `/api/research-edition/health` 返回的版本、沙箱状态和驱动。
2. 在「数据基座 → 同步与发布 → 冻结发布包」预览并确认导入随包合成样例。复核第二次导入返回同一发布 ID 和校验和。完成一次无代码 ResearchRun，记录课题 `RT-`、运行 `RR-`、冻结数据校验和、导入耗时、worker 运行耗时及结果可读时间。
3. 停止服务并重新打开工作台，确认启动后能读取同一课题、运行和冻结发布。测试退出管理台、重新启动与强制终止后的子进程回收，核对该实例使用私有 PostgreSQL 进程。
4. 在管理台执行「卸载并保留研究数据」，再通过 Windows「已安装的应用」卸载。在同一 Windows 用户下用同一个候选重新安装，检查原研究记录和发布校验和，再重新接入测试客户端。
5. 在另一个测试快照执行「彻底卸载」，验证当前实例目录、WebView2 配置、MCP 接入与 Windows 产品已清理。用独立控制实例核对开发数据库、工作区和其他实例的研究数据仍可读。手动导出的研究包亦可重新打开。

在有 GUI 的测试会话检查管理台和内嵌工作台的中英文、浅色和深色、最窄窗口、键盘焦点与诊断入口。检查研究入口、主题切换与窗口控制同处一行，验证最小化、最大化、还原、关闭、拖拽、双击以及 Windows 贴靠布局。外部浏览器使用普通网页工具栏。中断研究服务后，验证恢复页打开、拖动与关闭。

离线证据记录安装、启动和合成研究。需要登录模型服务时另行恢复联网，用真实 Codex 会话验证当前渠道插件与 MCP 能读回原课题和运行。连接设置与退出重开后的工具可用性各留一份脱敏记录。

## 自动复测

在 PowerShell 7.4 或更新版本上运行下列脚本。测试使用可丢弃的 Windows 11 x64 环境，Windows UI Automation 需要交互桌面。MSI 冒烟验证安装布局、权限、资源、样例与沙箱。管理台测试验证真实 WebView2、研究服务停启和卸载。证据中的 `start_seconds` 从 GUI 启动计至管理台就绪，底层启动另行计时。

```powershell
uv sync --locked --all-packages --no-install-workspace
npm ci --prefix web
./scripts/test_research_native_msi.ps1 -Msi C:/test/current.msi -EvidenceDirectory .tmp/install-evidence
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -UseWindowsUia `
    -Msi C:/test/current.msi -EvidenceDirectory .tmp/tauri-evidence
```

使用候选自带的 Python 和沙箱启动器检查回环及外网隔离、冻结输入只读、私有资料隔离、输出可写、Job Object 资源限额、超时和取消。复用冻结研究 E2E 比较因子与逐期策略输出、PIT 清单、质量门、验证链路及产物校验和。`scripts/smoke_research_native.py --sandbox-tests` 还覆盖原生因子的样本外验证与晋级证据回读。测试使用独立 PostgreSQL 数据库。

```powershell
$env:FINBOARD_SANDBOX_NATIVE_E2E_ROOT = 'C:\path\to\edition'
uv run pytest --no-cov tests/integration/test_research_sandbox_docker_e2e.py -q
```

独立 Docker 部署的镜像、空库迁移、Compose 停启及样例研究另行验证。 [Docker 构建与复测](research-edition.md#构建与复测)
