# FinDashboard 独立 Docker 研究服务

独立 Docker 部署适用于在 Linux 容器中运行研究 Web、HTTP MCP、后台 worker 和数据库。源码开发使用 `make dev` 和开发数据库，Windows 桌面使用原生离线 MSIX 及其私有数据目录。 [开发指南](dev-guide.md) · [Windows 桌面研究版](research-desktop.md)

## 启动服务

在支持 linux/amd64 容器的机器安装 Docker Engine 和 Compose。从源码仓库选定 `research-docker-vX.Y.Z` 版本，再在仓库根目录执行下列 Bash 命令。将示例中的镜像标签换成要部署的实际版本，固定投产版本时可使用镜像摘要。密码文件与 PostgreSQL 卷配套，首次启动后保留文件，并确保容器中的 `finboard` 用户（UID 1000）可读取它。

```bash
export FINBOARD_IMAGE=ghcr.io/caspian-lin/findashboard-research:research-docker-vX.Y.Z
export FINBOARD_DB_SECRET_FILE="$HOME/.config/findashboard-docker/postgres-password"
(umask 077
  mkdir -p "$(dirname "$FINBOARD_DB_SECRET_FILE")"
  if [ ! -s "$FINBOARD_DB_SECRET_FILE" ]; then
    openssl rand -hex 32 > "$FINBOARD_DB_SECRET_FILE"
  fi
)
docker compose -f docker/research/compose.yaml pull
docker compose -f docker/research/compose.yaml up -d --wait
```

默认在容器宿主机打开 `http://127.0.0.1:8176`。通过 `FINBOARD_PORT` 可改用其他本机端口。Compose 服务先等待 PostgreSQL 就绪，再应用迁移并启动网关和 worker。`/api/research-edition/health` 可核对研究服务和沙箱状态。部署端为外部 Harness 配置 HTTP MCP 及按客户端签发的 Bearer 凭据。 [外部 Agent 接入](agent-integration.md) · [MCP 客户端认证](mcp-client-auth.md)

首次部署使用空 PostgreSQL 卷。预览部署请先备份，在新 Compose 项目中启动首发版。迁移遇到预览期 revision 会停止，保留原卷内容。

```bash
docker compose -f docker/research/compose.yaml ps
docker compose -f docker/research/compose.yaml logs --tail=80 gateway worker
docker compose -f docker/research/compose.yaml stop
docker compose -f docker/research/compose.yaml up -d --wait
```

## 首次使用 Web

从首页点击「先看样例报告」即可离线阅读合成结果。无需安装助手、配置行情源或运行任务。要实际练习，请点「在本机复现」，逐步核对数据和目标、保存并发布无代码策略、预检输入、确认运行。重开后从「继续入门练习」或原课题进入本人报告。数据变化时先重新预览。另建课题请选「研究自己的问题」。[样例依据与重建方法](research/starter-exercise.md)

在「设置」中调整浏览器语言和主题，通过「系统诊断」核对研究 REST、数据库和沙箱，通过「数据同步」核对数据源。服务恢复后点击「刷新诊断」。

空实例可导入合成入门包，或在「数据基座」选择数据源、标的和研究窗口。提交数据任务后可打开原回执，检查质量、失败续补和新冻结发布。已有可用发布时，可以直接打开策略 Studio 或研究课题。

## 准备数据

### 离线入门包

Windows MSIX 自带 `synthetic-starter-v1`，从工作台的「数据基座 → 同步与发布 → 冻结发布包」预览并导入。独立 Docker 服务可使用发布候选提供的样例 ZIP，或在按开发指南安装源码依赖后运行 `uv run python scripts/build_research_starter.py .tmp/synthetic-starter-v1.zip` 生成，再从已运行的服务导入。

```bash
docker compose -f docker/research/compose.yaml exec -T gateway python /opt/finboard/entrypoint.py operator import \
  < .tmp/synthetic-starter-v1.zip
```

导入会验证发布清单、逐文件校验和和交易日轴，再原子登记发布、标的与日历。终端显示发布版本、来源、日期和校验和。重复导入复用原发布。入门包仅含合成行情，包含 8 只样例标的、1 个仅作基准的指数和预热历史。

也可以经已授权的外部助手手工执行。使用 `FBDEMO01.SH` 至 `FBDEMO08.SH` 和基准 `FBDEMOIDX.SH`，锁定 `synthetic-starter-v1` 发布。在策略 Studio 保存并发布使用 `momentum` 与 `volatility_20d` 的无代码规格。样例标的是合成股票，样例规格设 `universe.exclude_st=false`。在课题下预览 2024-01-02 至 2024-02-23、每周调仓、有至少一个尾部交易日的数据范围。将预览返回的 `resolution_id` 与 scope 一起提交 `finboard_topic_run_start`，沿用原 `BJ-` 等待，再读取原 `RR-` 的摘要和冻结依据。固定复测规格见 `scripts/smoke_research_distribution.py`。

### 自备数据源

Windows 桌面使用管理台的「Tushare 数据源」。独立 Docker 服务通过容器内 operator 配置。Bash 从隐藏输入读取自己的 Tushare Token，服务保存凭据后重启网关和 worker。

```bash
read -rsp 'Tushare Token: ' tushare_token
printf '\n'
printf '%s\n' "$tushare_token" | \
  docker compose -f docker/research/compose.yaml exec -T gateway python /opt/finboard/entrypoint.py operator source-configure
unset tushare_token
docker compose -f docker/research/compose.yaml restart gateway worker
docker compose -f docker/research/compose.yaml exec -T gateway python /opt/finboard/entrypoint.py operator source-status
```

`source-status` 区分缺少凭据、认证失败、权限不足、请求配额和探针窗口覆盖不足，并分别检查日线、复权因子、指数、每日指标和财务因子。Tushare 单源多资产行情发布会逐标的核对来源。在数据基座同步标的目录，将基准纳入行情补数标的，核对来源、覆盖窗口和质量预检后显式提交。把发布版本及校验和绑定进策略规格，再按同一数据范围预览并提交研究。 [桌面数据源设置](research-desktop.md#tushare-数据源)

### 自定义代码

独立 Docker 服务默认关闭自定义代码执行。开发者可使用支持 Docker 研究沙箱的开发部署，指定相应版本的研究沙箱镜像及 `FINBOARD_RESEARCH_SANDBOX_IMAGE`。自定义代码持续受 PIT、screen、OOS 和晋级门约束。 [开发研究代码沙箱](dev-guide.md#研究代码沙箱issue-216可选)

## 备份、恢复和换版

先停止此 Compose 项目，备份 `finboard-research_postgres`、`finboard-research_research` 两个卷及配套密码文件，再更换镜像标签。保持 Compose 项目名一致并重新运行 `pull`、`up -d --wait`。网关依次等待数据库健康检查及迁移成功。恢复后从同一 `RT-` 回查原 `RR-` 和冻结发布校验和。两个卷用来保存课题、运行、授权、冻结数据、文件及数据源设置。手动归档可使用[冻结发布包](research/release-bundles.md)跨部署传递发布数据。

## 构建与复测

从源码构建并运行合成样例，使用与现有服务隔离的 Compose 项目、密码文件和空闲端口。以下命令供本地验证 Linux amd64 镜像。独立 Docker 标签 `research-docker-v*` 的工作流使用空库验证迁移、HTTP MCP、离线入门包、只读拒写、研究运行和重启回查。

```bash
export FINBOARD_IMAGE=finboard-research:local
export COMPOSE_PROJECT_NAME="finboard-research-smoke-$(openssl rand -hex 4)"
export FINBOARD_DB_SECRET_FILE="$(mktemp)"
export FINBOARD_PORT=18176
openssl rand -hex 32 > "$FINBOARD_DB_SECRET_FILE"
docker build --platform linux/amd64 --build-arg FINBOARD_SOURCE_REVISION="$(git rev-parse HEAD)" \
  -f docker/research/Dockerfile -t "$FINBOARD_IMAGE" .
uv run python scripts/build_research_starter.py .tmp/synthetic-starter-v1.zip
FINBOARD_SMOKE_OFFLINE=1 python scripts/smoke_research_distribution.py .tmp/synthetic-starter-v1.zip
docker compose -f docker/research/compose.yaml -f docker/research/compose.offline.yaml down --volumes
rm -- "$FINBOARD_DB_SECRET_FILE"
```

复测记录镜像、数据版本、启动、导入、入队、worker 起止与结果可读时间。性能对比须使用同一候选池、日期范围和调仓频率，镜像下载另计。

### 首版性能记录

2026-11-19 在 Windows x64、Core i9-13900H（20 逻辑处理器）、Docker Desktop 4.85.0（约 7.75 GiB VM 内存）实测。样例为 8 只合成股票、1 个合成指数、7 个周频决策。入门包压缩后 70,245 字节，发布校验和为 `581d1fcdb3f25f39313d1f2bbf92fcc8fdaa117122ef5035529364055bb575ae`。

| 计量项 | 基线 | 研究版 |
| --- | ---: | ---: |
| PostgreSQL linux/amd64 冷拉取压缩层 | 161,363,956 字节（bookworm） | 116,235,896 字节（alpine） |
| 必需镜像去重压缩层总量（本地复压估计） | 348,853,760 字节 | 332,113,714 字节 |
| 已有库启动至 HTTP MCP 响应 | 17.40 秒 | 15.89 秒 |
| 入门包复核及登记 | 8.63 秒 | 8.56 秒 |
| 入队请求往返 | 4.14 秒 | 3.47 秒 |
| 任务队列等待 | 0.48 秒 | 0.26 秒 |
| worker 执行 | 17.33 秒 | 1.69 秒 |
| 从提交至可读结果 | 26.00 秒 | 10.38 秒 |

对照运行以 `FINBOARD_RESEARCH_MIN_POOL_SYMBOLS=0` 启用原进程池。研究版默认在发布少于 32 个标的时复用进程内特征计算，较大的发布沿用原进程池。两次样例的策略/基准收益、回撤、期末权益、决策数、成交数与对账状态的合并摘要校验和一致。优化后整栈停止、启动及 MCP 就绪用时 18.83 秒，原课题、运行及发布校验和可回读。这是同机各一次测量，下载耗时单独计量。

复测时设 `FINBOARD_SMOKE_OFFLINE=1` 在隔离 Docker 网络运行样例，先用门槛 `0` 跑对照，再用默认门槛跑研究版。CI 使用空库迁移，样例 worker 预算 10 秒。原复测的必需镜像冷拉取去重压缩层预算为 384 MiB。可选沙箱镜像单列。用 `scripts/measure_research_images.py` 读取镜像发布后的 amd64 层清单。

同日完成真实 Tushare 验证。同步标的目录和沪深交易日历后，以 8 只股票和 `000001.SH` 为样例冻结 qfq 发布，运行 2024-06-03 至 2024-06-28 的周频研究。发布为 `DR-bars-qfq-BF-F040D84748D84E32`，运行 `RR-8db262f16501f747ad50eeca` 已完成。凭据和真实数据不随分发包发布。

冻结发布迁移与离线导入见[冻结发布包](research/release-bundles.md)。
