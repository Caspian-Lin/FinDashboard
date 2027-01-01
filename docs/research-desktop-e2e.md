# Windows 桌面研究版端到端验收

已有数据的同渠道升级请先阅读[研究工作台全流程验收](research-workbench-acceptance.md)，在停机前记录代表性运行的摘要，保留完整备份，升级后从原课题回读。本文涉及故障注入、卸载和删除的步骤只用于可丢弃的测试环境。

## 启动期间的反馈

在独立 Windows 测试环境分别覆盖初始化和已有库重启，记录点击、首次阶段变化、网关就绪和实际打开工作台的时间。安装版还要准备受保护的运行文件。直接运行解包副本时不会走完整的安装版准备路径，两种时长分开记录。

- 在服务区观察数据库、研究服务、计算组件、版本管理工具和启用时的隔离环境。计数按组重置，分母来自当前清单对应的文件集合。每组已核验数只增不减，核验失败的文件不能计为成功。切换语言后保持当前数值。
- 没有文件总数的阶段只显示说明。文件计数到达本组总量时，工作台仍需等待本次启动返回正确实例、端口与就绪状态。失败时按对应阶段提示检查，不自动重试或误开。
- 使用模拟宿主注入丢失回执、端口冲突、旧回调和恢复原端口的情形。Windows 单测使用临时文件制造校验和错误。不要修改已安装包的内容或权限。通过 `node --test desktop/tests/*.test.cjs` 和 `cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml --target x86_64-pc-windows-msvc` 复测。

## Windows 原生离线候选

在干净的 Windows 11 x64 测试机或虚拟机上使用系统 WebView2。开始前确认系统没有研究版安装及实例状态。固定候选的 Git 提交、MSIX 包版本、字节数和 SHA-256。从 `windows-native-research-msix` 取候选时，使用同一执行的内部验收 ZIP。正式候选使用同一 `research-vX.Y.Z` Release 的 MSIX、`SHA256SUMS` 和 `desktop-local-candidate.json`。若单独下载了合成样例，也核对其文件校验和。

1. 断开外网后安装 MSIX 并从开始菜单打开管理台。核对管理台版本和当前渠道。点击「初始化并打开工作台」，确认本机服务就绪前不会打开窗口，就绪后仅打开一次。修改端口时展开「启动选项」。记录首次就绪时间以及 `/api/research-edition/health` 返回的版本、沙箱状态和驱动。
2. 在「数据基座 → 同步与发布 → 冻结发布包」预览并确认导入随包合成样例。复核第二次导入返回同一发布 ID 和校验和。完成一次无代码 ResearchRun，记录课题 `RT-`、运行 `RR-`、冻结数据校验和、导入耗时、worker 运行耗时及结果可读时间。
3. 停止服务并重新打开工作台，确认启动后能读取同一课题、运行和冻结发布。测试退出管理台、重新启动与强制终止后的子进程回收，核对该实例使用私有 PostgreSQL 进程。
4. 在管理台选择「卸载并保留研究数据」。确认 MSIX 已移除、研究目录仍在、客户端接入已解除。重装同渠道，读回同一个课题和冻结发布。再执行「彻底卸载」，核对当前实例目录、WebView2、接入及 MSIX 注册均已清理。另用测试实例从 Windows 设置直接卸载，检查研究目录仍可用于重装。

后台任务验收使用同一台测试机。在样例导入或研究运行期间尝试彻底退出，确认窗口给出任务提示，选「否」后任务继续。再次退出并确认，重开后通过同一个 `BJ-` 查询恢复状态。请求取消后刷新任务中心，核对状态收敛到「已取消」。在冻结发布提交前取消，核对发布列表和工件目录。在提交完成后终止进程，重启后核对发布校验和及任务终态。

批量导入使用两份不同版本的合成 ZIP、一份重复 ZIP 和一份损坏 ZIP。确认前核对各包的预览结果，勾选两份有效包，再一次提交。取消其中一个作业，重新打开面板后核对两个原作业 ID、已完成发布 ID 和校验和。重试已取消的包，核对新作业与原发布身份。

在有 GUI 的测试会话检查管理台和内嵌工作台的中英文、浅色和深色、最窄窗口、键盘焦点与诊断入口。检查研究入口、主题切换与窗口控制同处一行，验证最小化、最大化、还原、关闭、拖拽、双击以及 Windows 贴靠布局。外部浏览器使用普通网页工具栏。中断研究服务后，验证恢复页打开、拖动与关闭。

离线证据记录安装、首次启动、合成研究、停启回读和卸载。需要登录模型服务时另行恢复联网，用真实 Codex 会话验证当前渠道插件与 MCP 能读回原课题和运行。连接设置与退出重开后的工具可用性各留一份脱敏记录。

## 自动复测

在 PowerShell 7.4 或更新版本上运行下列脚本。测试使用可丢弃的 Windows 11 x64 环境，Windows UI Automation 需要交互桌面。自动复测覆盖真实 MSIX 安装、沙箱权限、WebView2、研究服务停启和管理台彻底卸载。CI 支持 `verify-native-msix` 标签触发并留存 `tauri-verification.json`。断网验收用可丢弃的 Windows 测试机或虚拟机，提前准备安装包和 Python 测试依赖。

```powershell
uv sync --locked --all-packages --no-install-workspace
./scripts/test_research_native_tauri.ps1 -IsolatedRunner `
    -Msix C:/test/current.msix -EvidenceDirectory .tmp/tauri-evidence
```

### 小规模发布的首轮研究

Windows 原生研究版的 worker 和 [Docker 研究版](research-edition.md#构建与复测)沿用相同的 32 个标的门槛。行情主发布少于 32 个标的时，用进程内路径预建价格特征。达到 32 个时沿用原来的进程池设置。门槛按发布清单计数，不能按本次勾选的股票数推断。若启动 worker 时已设置 `FINBOARD_RESEARCH_PRICE_FEATURE_PROCESS_MIN_SYMBOLS`，沿用所给值。设为 0 可以恢复原门槛。独立的进程数为 0 时仍不启动进程池。通用源码配置保持不变。

核对时分开报告启动、导入、排队、worker 与结果可读时间。先在隔离环境导入一次入门样例，保留实际运行的冻结 manifest、发布内容和数据版本。参照[研究运行性能复测](research/research-run-performance.md)，对同一底库制作独立副本，使用相同的 `--run-key` 和 `--cache-state uncontrolled`，将 `scripts.benchmark_research_run` 的 `--process-workers` 依次设为 4、0、0、4、4、0，后五轮都以首轮结果作 `--compare`。另用 `scripts.smoke_research_native` 验证包内 worker 的实际默认值和结果。不可把研究计算的耗时当作应用的启动耗时。

2027-01-01 的 [#657](https://github.com/Caspian-Lin/FinDashboard/issues/657) 对照使用 Windows 11、PostgreSQL 16、入门样例的 8 只合成股票与 1 个基准。两条计算路径各 3 轮。首决策计时到首个账本进度回调，端到端计时覆盖协调器执行。P95 按样本中相邻次序统计量线性插值，进程树 RSS 每 0.25 秒采样。样本很小，缓存未控制，结果仅描述本机这组输入。

| 计算路径 | 首决策中位数 | 执行耗时中位数 / P95 | 各轮峰值 RSS 的中位数 | 每轮产物载荷 |
|---|---:|---:|---:|---:|
| 4 个进程 | 3.123 秒 | 3.371 / 3.629 秒 | 753.16 MiB | 81,103 字节 |
| 进程内 | 0.198 秒 | 0.407 / 0.457 秒 | 164.92 MiB | 81,103 字节 |

6 轮各 7 个决策，92 个产物的阶段、决策标识后缀及校验和逐项一致。冻结输入摘要为 `b3a7af1e97431e9b183314796969a87767f900aadbd6805b5768daccde768a0d`，结果摘要为 `1c6537f2639edd00927313c222ebc17499c7f04479d17283650fbd508b450813`。无实盘写入。未修改预取、分批、重试、账本或组合约束。

### 启停和卸载性能复测

附加 `-PreserveAndReinstall` 覆盖从管理台保留卸载、同渠道重装并读回研究工件，再彻底卸载。安装时间从调用部署开始至当前用户注册到目标版本。管理台时间从应用进程启动至主题控件可操作。首次启动和已有库重启分别记录启动点击到 HTTP 网关就绪、迁移及恢复耗时、状态文件就绪。工作台从点击打开到 WebView2 读出课题空态或已保存的样例课题。停服务从点击至监听关闭及本实例子进程退出分别计时。两种卸载从点击确认至注册移除及目录状态符合预期。

`-Samples` 控制独立实例样本数，每个样本均从无已注册实例开始。文件页缓存由操作系统管理，样本标记实例冷启动和已有库重启。需要受控冷缓存对照时，在相同测试机快照上启动每组。记录相同网络状态、候选 SHA-256、包大小、Windows 版本、CPU、内存和样例口径。JSON 保留单样本和按线性插值计算的 p50/p95，`n` 为实际取得该阶段的样本数。

先在同渠道基线测定稳定场景预算，然后将指标名和允许的 p95 秒数写入 JSON 对象，随复测传入 `-TimingBudget`。例如可使用 `first_gateway_seconds`、`stop_reaped_seconds`、`preserve_uninstall_seconds`。预算内指标须在每个样本取得实测值。若样本缺测或 p95 超限，脚本先写证据再退出失败。现有安装、端口、子进程和卸载超时仍负责判断功能失败。

`restart_action_ready_seconds` 记录停服务的进程回收检查结束后，管理台恢复可用启动按钮的等待时间。`restart_gateway_seconds` 从触发启动到网关返回就绪。`first_workbench_action_ready_seconds` 和 `restart_workbench_action_ready_seconds` 在网关与实例状态均已就绪后，记录管理台启用工作台入口的耗时。工作台渲染仍从触发打开动作时开始计时。

保留卸载先保存研究实例状态，再由同包辅助进程等待管理台退出并解除当前用户的包注册。卸载分段单独记录包注册、实例目录、数据库和保留状态。管理台卸载超时且数据库处于已保留状态时，隔离测试机可用系统卸载继续验证重装回读。系统卸载、后续重装和彻底卸载单独保留功能证据，性能汇总只采用按原路径完成的样本。管理台卸载超时仍会判定验收失败。

```powershell
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -PreserveAndReinstall -Samples 5 `
    -Msix C:/test/current.msix -EvidenceDirectory .tmp/lifecycle-candidate `
    -TimingBudget C:/test/lifecycle-baseline-budget.json
```

使用候选自带的 Python 和沙箱启动器检查回环及外网隔离、冻结输入只读、私有资料隔离、输出可写、Job Object 资源限额、超时和取消。复用冻结研究 E2E 比较因子与逐期策略输出、PIT 清单、质量门、验证链路及产物校验和。`scripts/smoke_research_native.py --sandbox-tests` 还覆盖原生因子的样本外验证与晋级证据回读。测试使用独立 PostgreSQL 数据库。

```powershell
$env:FINBOARD_SANDBOX_NATIVE_E2E_ROOT = 'C:\path\to\edition'
uv run pytest --no-cov tests/integration/test_research_sandbox_docker_e2e.py -q
```

独立 Docker 部署的镜像、空库迁移、Compose 停启及样例研究另行验证。 [Docker 构建与复测](research-edition.md#构建与复测)
