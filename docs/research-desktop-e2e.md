# Windows 桌面研究版端到端验收

## Windows 原生离线候选

在带 WebView2 的干净 Windows x64 环境固定 Git 提交、MSI 产品版本、字节数和 SHA-256。
断开外网，双击 MSI 安装。用管理台启动私有 PostgreSQL、应用迁移、Web 网关和 worker。
记录首次就绪时间及健康接口返回的研究版、沙箱开关和 `win_native` 驱动。

1. 在数据基座预览并确认导入随包合成样例，完成一次无代码 ResearchRun。记录样例导入、
   worker 运行及结果可读时间。核对样例校验和与之前冻结版本一致。
2. 使用发布包自带的 Python 和沙箱启动器测试回环及外网隔离、输入只读、私有资料不可读、
   输出可写、Job Object 内存与进程限额、超时和取消。另用原生驱动跑已有冻结研究 E2E，
   比较因子与逐期策略输出、PIT 清单、质量门、验证链路及校验和。
3. 测试正常停启与管理台强制终止后的子进程回收。复核系统无本实例 PostgreSQL 服务。
   保留数据卸载、重装或升级后读回相同 `RT-`、`RR-` 和发布校验和。
4. 在另一隔离实例执行彻底卸载，检查实例目录、WebView2 配置和本机接入清理。复核
   `make dev` 的数据库与工作区，以及其他实例的数据仍可读。

在干净测试机的 PowerShell 7.4 或以上版本，可以复测已安装运行时完整性、NTFS 权限、样例和原生沙箱。
管理台脚本通过 Windows UI Automation 在交互会话操作真实 WebView2，并支持把同渠道较低版本覆盖升级到当前候选。两个脚本都要求测试机没有已有研究版实例。证据中的 `start_seconds` 从 GUI 点击计至管理台可用，包含接入检测。底层启动计时另外记录。测试机管理员可写安装目录时记录完整 SHA 校验耗时，便于与普通用户的受保护目录启动比较。

```powershell
uv sync --locked --all-packages --no-install-workspace
npm ci --prefix web
./scripts/test_research_native_msi.ps1 -Msi C:/test/current.msi -EvidenceDirectory .tmp/install-evidence
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -UseWindowsUia -PreviousMsi C:/test/previous.msi `
    -Msi C:/test/current.msi -EvidenceDirectory .tmp/upgrade-evidence
```

原生契约回归可复用仓库的冻结研究用例。`scripts/smoke_research_native.py --sandbox-tests` 还运行原生因子的 #57 样本外验证与晋级证据回读。测试使用独立 PostgreSQL 数据库。

```powershell
$env:FINBOARD_SANDBOX_NATIVE_E2E_ROOT = 'C:\path\to\edition'
uv run pytest --no-cov tests/integration/test_research_sandbox_docker_e2e.py -q
```

退回 Docker 基线对照见下文。#555 在最终发布候选上另行核对干净环境图形安装和真实
Codex 会话，正式发布等待原生阶段与上述验收完成。

## Docker 版参考

在 Windows x64 运行脚本前，启动 Docker Desktop 的 Linux 引擎。准备同一版本离线 MSI 的 `edition` 资源目录。可直接使用打包脚本生成的目录，也可使用已安装版本的资源目录。运行脚本需要 Python 3.10 或以上。

```powershell
python -m scripts.smoke_research_desktop --run-isolated `
    --resources "C:\path\to\edition" --port 18377
```

传入 `--with-codex` 时，脚本还会用真实 Codex CLI 安装并移除本地插件。测试使用仓库 `.tmp` 中的新配置目录和合成项目，关闭客户端分析并固定凭据存储为文件，过程无需登录。脚本使用插件对应的 stdio 桥，验证只读拒绝提交、写入档完成合成研究、切回只读后再次拒绝，并查询隔离数据库确认旧凭据已撤销。

每次运行随机创建独立 Docker 项目和数据卷，另创建一个控制项目的卷检查卸载范围。端口必须空闲。脚本使用同一离线归档启动、导入样例并复用研究版首次运行测试。随后停启、保留卸载、重装并读回原课题、运行及冻结发布校验和。正常退出时清理本次测试的容器、网络和卷，证据写入终端打印的 `.tmp` 目录。如果运行期间中断，请从该目录的 `state` 中确认本次生成的项目名，再继续清理同一个隔离实例。

报告记录归档体积和 SHA-256、镜像身份、首次就绪、导入、研究结果可读时间、保留重装回读和隔离校验。首次就绪时间包含实例预检和状态复核。记录当时是否已有相同镜像标签以及机器运行负载，便于复测时比较。

## 未安装版启动验收

在 `desktop/src-tauri` 用 `cargo build --release --features standalone` 构建未安装版。将打包资源 `edition/` 放在可执行文件同级的可写目录，直接启动程序，确认启动器可见且同级生成 `webview2-profile/`。

## Docker MSI 图形验收

上述脚本覆盖 Windows 宿主命令、真实 Docker 和可选 Codex CLI。安装程序界面、工作台 WebView2、重开 Codex 后的真实对话以及 Windows 卸载界面须在单独的干净 Windows x64 环境验证。

### 固定预览候选

从同一个 Actions 执行下载 `research-desktop-pr-msi`，安装包文件名包含 `Preview` 和 Windows Installer 的产品版本。`desktop-pr-candidate.json` 记录实际检出的提交和 Git 树、来源 PR 提交、执行编号及重试次数、镜像身份、MSI 产品版本，以及 MSI 和离线资源的字节数与 SHA-256。比较 Git 树可确认预览内容对应准备验收的里程碑版本。里程碑内容变化后使用重新构建的候选。安装后，在管理台主标题下方核对版本。

升级预览版之前，在 Windows「已安装的应用」确认当前 `FinDashboard Research Preview` 产品及版本，再与候选版本比较。旧预览包曾共用同一个文件名，历史记录应按候选清单或 MSI 的 `ProductVersion` 区分。正式版和预览版使用各自的安装产品、数据卷与端口。

```powershell
$candidate = Get-Content -Raw -LiteralPath .\desktop-pr-candidate.json | ConvertFrom-Json
$msi = Get-Item -LiteralPath $candidate.msi.file
$starter = Get-Item -LiteralPath $candidate.starter_file
$starterExpected = $candidate.installed_resources.'starter.zip'
if ($msi.Length -ne $candidate.msi.bytes -or
    (Get-FileHash -LiteralPath $msi.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -cne $candidate.msi.sha256 -or
    $starter.Length -ne $starterExpected.bytes -or
    (Get-FileHash -LiteralPath $starter.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -cne $starterExpected.sha256) {
    throw 'MSI 或合成样例与候选记录不一致。'
}
$candidate | Select-Object checkout_commit, source_tree, run_id, run_attempt, images
```

Actions 的 WiX 与 MSI 管理安装只验证打包、布局和资源一致性。记录 `administrative_install_verified` 时，将资源验证和图形验收分别记账。执行 #567 的预览构建已通过 Windows 原生测试、WiX 与 MSI 管理安装，后续图形验收按所选候选重新留证。[预览工作流](https://github.com/Caspian-Lin/FinDashboard/actions/runs/46041518329)

Windows CI 另用 MSI 管理安装验证安装布局与镜像归档 checksum。Rust 回归测试用实际 Windows PowerShell 验证含空格的安装路径可解析 `$PSScriptRoot`。在默认尺寸和最窄窗口分别检查管理台的深色、浅色和中英文。关闭后重开，核对管理台恢复所选偏好，应用内与外部浏览器工作台各自保留原偏好。用 Tab 检查焦点、状态刷新、诊断展开与卸载确认，检查日志和复制命令是否可读。

在启动器和研究工作台分别验证右上角的最小化、最大化与还原和关闭按钮，以及拖动和双击各自顶栏的留白。工作台关闭后应能从启动器重新打开。在默认和最窄窗口确认研究入口、主题切换和三个窗口按钮从左到右共用一行，分别能打开弹层、切换主题和改变窗口状态。Windows 11 上将窗口拖至屏幕边缘，并按 Win+Z 验证系统贴靠布局。外部浏览器继续使用普通 Web 顶栏。断开研究服务后重载工作台，确认本机恢复页面仍可正常移动和关闭。在最窄管理窗口用滚轮和键盘访问底部维护区。

让两个窗口反复跨过窄布局断点，再最大化和还原。检查窗口按钮横排、外框顶边仍能缩放。确认以系统浏览器打开时保持常规网页工具栏。

在 Windows 11 中，悬停内嵌工作台的最大化按钮并按 Win+Z 分别检查系统贴靠布局。从顶栏留白拖至屏幕边缘，确认可贴靠后重新拉出。用系统浏览器打开同一研究工作台，确认浏览器中的工具栏使用常规布局。

1. 在干净 Windows x64 测试机登记 Windows、Docker Desktop、WebView2 版本及镜像缓存。准备已校验产物和前置依赖，阻断 Docker Hub 与 GHCR，再通过 MSI 图形界面安装。从管理窗口启动服务，在工作台打开「数据基座 → 同步与发布 → 冻结发布包」，预览并确认导入随包样例。记录首次就绪和导入耗时，第二次导入应复用相同发布 ID 和校验和。
2. 在应用内及系统默认浏览器分别打开研究工作台，核对本机端口和合成发布校验和。用合成输入完成一次研究运行，记录 worker 领取、完成与结果可读时间。工作台访问限定为研究功能，管理操作从控制台进入。
3. 在已登录的实际 Codex 对话以「只读」读取课题并验证拒写，切为「课题与研究运行」后在隔离实例创建课题和运行，切回只读后再次验证拒写。每次切换按提示重开客户端，记录脱敏的拒绝码、运行状态和课题标识。复测后撤销测试凭据。
4. 停启并重开工作台，复核原 `RT-`、`RR-` 和冻结发布校验和。用 Windows「已安装的应用」验证系统卸载入口，保留数据后重新安装，复核相同证据。彻底卸载另用一个独立测试实例，确认外部控制项目的容器、卷和接入仍可使用。
5. 候选通过后记录正式发布所用提交和镜像摘要。分别核验同一 Release 的在线 ZIP、离线 MSI、合成样例和校验和，登记实际包体与备份回退路径。正式在线 ZIP 需要对应的仓库镜像地址和摘要，从正式发布流程取证。
