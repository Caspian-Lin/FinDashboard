# FinDashboard 内部开发指南

> 本文档是 FinDashboard 的**内部开发指南**(原仓库主 README,2026-09-04 随公开
> 改版迁入 docs/),包含完整的本地部署、测试隔离、Worker 运维与研究平台细节。
> 面向外部读者的项目总览见根目录 [README.md](../README.md)。

可实盘交易的模块化单体量化交易系统。设计目标见 [`phase1_doc.md`](../phase1_doc.md),
agent 必读约束见 [`AGENTS.md`](../AGENTS.md)。

> **当前阶段：研究回测里程碑收尾，QMT 真机验证暂缓。**
> 端到端实盘链路、研究数据/因子/无代码策略/统一 ResearchRun 和与实盘隔离的
> 持久化模拟盘均已建立；恢复实盘前仍须完成 QMT 权限和真机验证。

---

## 技术栈

| 维度 | 选型 |
|------|------|
| 语言 / 运行时 | Python 3.12 |
| 包管理 / monorepo | [uv](https://github.com/astral-sh/uv) workspace |
| 形态 | 模块化单体(asyncio 全异步单进程) |
| 持久化 | PostgreSQL 16 + SQLAlchemy 2.0 + Alembic |
| 日志 / 可观测性 | structlog(JSON) |
| Broker 接口 | QMT(A股 / xtquant)、CTP(期货)、Mock(本地/CI) |
| API 后端 | FastAPI + WebSocket(目录 `packages/finboard-api/`) |
| 前端 | React 19 + Vite + TypeScript + Tailwind CSS + TanStack Query(目录 `web/`) |
| 测试 | pytest + pytest-asyncio |
| 静态检查 | ruff(lint+format)、mypy(strict) |
| CI | GitHub Actions(lint + typecheck + unit test) |

---

## 仓库结构

```
FinDashboard/
├── packages/                      # uv workspace 成员
│   ├── finboard-shared/           # 跨模块的枚举、数据模型、ID 类型
│   ├── finboard-broker/           # BrokerAdapter / MarketDataAdapter 抽象 + Mock 实现
│   ├── finboard-broker-qmt/       # QMT (xtquant) 交易 + 行情实现
│   ├── finboard-broker-ctp/       # CTP (期货) 实现
│   ├── finboard-persistence/      # SQLAlchemy ORM + Repository
│   ├── finboard-core/             # 事件总线 / 订单 / 持仓 / 账户 / 状态机 / 策略运行器
│   ├── finboard-risk/             # 下单前检查 / Kill Switch
│   ├── finboard-reconcile/        # 本地 ↔ 券商核对 + 重启恢复
│   ├── finboard-simulation/       # 持久化隔离模拟账户 / 撮合 / 账本 / 恢复
│   ├── finboard-app/              # 进程入口 + CLI + 配置 + 策略工厂
│   └── finboard-api/             # FastAPI REST + WebSocket API(人工交易控制台后端)
├── web/                           # React 前端(Vite + Tailwind + TanStack Query)
├── migrations/                    # Alembic 迁移脚本
├── tests/                         # 跨包测试(unit / integration)
├── docker/                        # 构建镜像
├── .github/                       # issue / PR 模板 + CI
├── pyproject.toml                 # workspace 根 + 工具配置
├── alembic.ini
├── Makefile
└── phase1_doc.md / AGENTS.md
```

---

## 快速开始

### 0. 前置

- Python 3.12+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Node.js 18+(前端开发)
- PostgreSQL 16+(任选其一):
  - 本机已装 PostgreSQL(推荐,启动快)
  - Docker / Docker Desktop(`make db-up` 用)

### 1. 安装依赖

```bash
make install          # 后端: uv sync --all-packages
make web-install      # 前端: cd web && npm install
```

### 2. 准备数据库

#### 方式 A:本机已装 PostgreSQL(推荐)

用 `postgres` 超级用户创建专用账户与库:

```bash
sudo -u postgres psql <<'SQL'
CREATE USER findashboard WITH PASSWORD 'CHANGE_ME';
CREATE DATABASE findashboard
    OWNER findashboard
    ENCODING 'UTF8'
    LC_COLLATE 'C.UTF-8'
    LC_CTYPE 'C.UTF-8'
    TEMPLATE template0;
GRANT ALL PRIVILEGES ON DATABASE findashboard TO findashboard;
\c findashboard
GRANT ALL ON SCHEMA public TO findashboard;
ALTER SCHEMA public OWNER TO findashboard;
SQL
```

把 `CHANGE_ME` 换成强密码,然后填入 `.env`(见下)。

#### 方式 B:docker compose

```bash
make db-up            # 起 postgres:16 容器,用户/密码/库默认 findashboard
```

#### 配置 `.env`

```bash
cp .env.example .env
# 编辑 .env,把 FINBOARD_DB_URL 里的 CHANGE_ME 替换为上面设置的密码
```

### 3. 应用迁移 + 跑测试

首发使用空 PostgreSQL 数据库。`alembic upgrade head` 直接建立首发结构 `d32a17e8b649`，后续 schema 演进继续通过 Alembic。遇到旧预览库时迁移会停止，请保留原库并为首发创建并配置独立数据库。

```bash
make migrate          # alembic upgrade head
make lint             # ruff check
make typecheck        # mypy strict
make test             # unit + smoke(默认跳过 integration)
make test-integration # 需要 PostgreSQL 已就绪
```

### 3.1 并行运行 `make dev` 与集成测试(issue #166 / #167)

本地可以一边开着 `make dev` 一边跑全量测试,互不干扰:

- **独立测试库**:集成测试默认连 `findashboard_test`(与 dev 的
  `findashboard` 完全隔离),首次运行由 conftest 自动 `CREATE DATABASE`
  (本地角色需要 CREATEDB 权限,或手动 `createdb findashboard_test`)。
  测试库内 `clean_tables()` 全清;仅当显式用 `FINBOARD_DB_URL` 覆盖测试
  连接(共享开发库场景)时才保留 `instruments` / `research_dataset_releases`
  / `dataset_manifests` 等用户数据。
- **连接切换**:`FINBOARD_TEST_DB_URL` 优先,回退 `FINBOARD_DB_URL`,再
  回退默认测试库。CI 的 postgres 服务用户是 superuser,自动建库即可。
- **端口**:`make dev` 启动 API(:8000)+ 后台 worker + Vite,并在 `.env` 配成非
  stdio 传输(`streamable-http` / `sse`)且 `mcp_enabled=true` 时托管 MCP
  (默认 8765,受 `FINBOARD_MCP_PORT` 控制;issue #544)。多 worktree 的 `.env` 默认
  关掉 MCP,不会互抢端口;`stdio` 传输与手动 `make mcp-serve-http` 不代管(端口已被
  占用时 dev 只告警跳过);测试用 ASGITransport 不占端口。
- **挂死兜底超时**:pytest-timeout(thread 方式,Windows 无 signal)兜底
  sync 挂死(超时后 dump 堆栈并退出进程);asyncio 挂死由 conftest 的
  `asyncio.timeout` 守卫优雅打断(单测试失败,进程继续)。默认超时
  unit 60s / integration 300s,长用例 `@pytest.mark.timeout(N)` 调大或
  `timeout(None)` 豁免。验收挂死探针(标记豁免,默认不跑):
  `uv run pytest tests/unit/test_hang_guard.py -m hang_guard`,预期
  ~10s 内 1 passed(sync 进程级兜底)+ 1 xfailed(async 优雅失败)。
- **僵尸锁排查**:测试被 `DELETE`/`UPDATE` 卡住时先查
  `pg_stat_activity` 的 `idle in transaction` 会话并 terminate,完整指引
  见 `docs/memory/pg-lock-hygiene.md`。

### 4. 一键启动开发环境

```bash
make dev              # API(:8000) + Vite(:5173) + 后台 Worker + MCP(默认 8765,条件见下)
make dev DEV_ARGS=--no-mcp    # 或 --no-worker,逐个关闭
```

打开浏览器访问 `http://localhost:5173` 即可使用交易控制台。
Vite dev server 自动代理 `/api` 和 `/ws` 到后端。

`make dev` 默认同时托管一个后台 **Worker 子进程**(研究/数据 job 的消费端)和一个
**MCP 研究服务**(issue #544;仅当 `.env` 的 `mcp_transport` 不是 `stdio` 且
`mcp_enabled=true` 时启动 —— `.env.example` 默认是 `stdio`,所以新 clone 默认不起
MCP)。MCP 只是控制面,真正的执行依赖这一轮的 DB 与 worker,所以完整栈一条命令即可。
退出 dev 时 MCP、Worker 与 Vite 一起回收,不留给下一个会话
(Ctrl-C 先向子进程组发优雅停止信号、按宽限等 in-flight 收尾后强杀兜底,issue #307);
二次 Ctrl-C 不会跳过后续进程的回收。如 MCP 起不来(端口被占 / 无凭据 / 非 loopback),
dev 只告警并继续跑 API/worker —— 看启动日志里的 `警告: MCP …` 具名原因。
前端「任务中心」页(`/jobs`)可查看全部任务、过滤、详情与取消。

启动时会检查 `FINBOARD_RESEARCH_SANDBOX_WORKSPACE_ROOT`。已结束的沙箱挂载闲置**超过 30 天**后，
只回收 `data/` 和 `data-cut-YYYY-MM-DD/` 清单中列明的 Parquet 输入。
同一物理缓存目录下的 worktree 共用挂载锁，挂载构建、容器执行和 PIT 审计读写期间会跳过。
回收保留 `mount_manifest.json`、`out/`、日志、校验和与正式 `FS-` 工件。

闲置期以挂载最后一次正常退出使用的时间为准。旧版唯一容器目录须有对应挂载路径的完整退出归档，
且归档时间须晚于挂载输入。旧版容器截断挂载还须核对归档中的挂载清单 SHA256。
缺少可核对终态的旧版进程内因子目录、截断挂载与可复用的旧版研究决策目录会保留。
启动日志列出扫描数、回收文件数、释放字节与跳过原因，包括
`active_mount`、`completion_unconfirmed`、`file_unavailable` 和 `unsafe_path`。
需要禁用自动回收时，设置 `FINBOARD_RESEARCH_SANDBOX_CLEANUP_ON_DEV=false`。
再次运行时，输入由原冻结发布重新物化，仍经过原有 PIT 约束。

> `finboard --env-file X dev` 的覆盖只作用于父进程:worker/MCP 子进程按 CWD 的
> `.env` 自行读配置。需要换配置就跑 `make dev`(或先 `cd` 到目标目录)。

也可以分别启动:

```bash
make serve            # 仅后端(带 --reload 热重载)
make web-dev          # 仅前端
make worker           # 仅后台任务 Worker(独立部署形态)
```

### 5. 启动交易核心(CLI 模式,不带 API)

```bash
make run              # 等同于 uv run finboard run
```

CLI 入口(`uv run finboard --help`)提供 `run / serve / reconcile / migrate / kill-switch / worker` 等子命令。

### 6. 启动后台 Worker(统一任务队列,issue #117)

API 进程只做参数校验、创建任务和查询状态,所有研究/数据/回测域的耗时任务
(批量行情拉取、数据集发布、特征快照、回测、数据同步、ResearchRun 等)都由
独立的 **Worker 进程**从 PostgreSQL 持久化队列领取执行。开发期 `make dev`
已默认附带 Worker;独立部署时另起终端:

```bash
make worker                               # 等同于 uv run finboard worker run
uv run finboard worker run                # 默认:轮询全部队列,2s 间隔,最多 4 并发
uv run finboard worker run \
    --poll-interval 1.0 \
    --max-concurrent 8 \
    --queues research,data                # 只消费 research / data 队列
uv run finboard worker run \
    --maintenance-interval 5 \
    --retry-backoff 60                    # 调周期维护 / 重试退避秒数
uv run finboard worker run --workers 4    # 多进程:父进程拉起 4 个独立 worker 子进程
uv run finboard worker run --shutdown-grace 30
                                          # 停机宽限 30s:停止信号后先等 in-flight 跑完(issue #307)
uv run finboard worker recover            # 仅回收过期 lease(running→interrupted),不常驻
```

**多进程 worker(issue #286)**:CPU 密集的回测 / research_run 计算段虽已
`asyncio.to_thread` 卸载(事件循环不被长计算阻塞、心跳正常续约),但 Python
GIL 之下单进程同一时刻仍只有一核在算。`--workers N`(或 settings
`FINBOARD_WORKER_PROCESSES`,默认 1)让 `worker run` 作为**父进程监管者**
拉起 N 个独立 worker 子进程(各自 engine / session_maker / worker_id),
把并行边界从 1 核扩到 N 核;任务领取靠 PostgreSQL `FOR UPDATE SKIP LOCKED`
+ `claim_next` 的 SQL 级约束(含 `kind_concurrency` 单并发,跨进程全局生效,
经事务级 advisory lock 串行化),无需任何消息队列中间件。子进程经 CLI 单
worker 形态重新拉起(spawn 天然安全),显式 CLI 覆盖项转发给子进程;Ctrl-C
时父进程先向各子进程组发优雅停止信号、按 settings 宽限等子进程自行收敛后
强杀兜底(宽限对齐 `FINBOARD_WORKER_SHUTDOWN_GRACE_SECONDS`,默认 0 即立即
terminate,主动停止退出码 0,issue #307);子进程崩溃不自动重启 —— 未完成
任务由 lease 过期回收后重排,重新执行命令即可。回滚 = `--workers 1`(默认)
+ revert。

**优雅停机与退出码(issue #307)**:收到停止信号后 worker 停止领取新任务并
收尾 in-flight —— 宽限 `FINBOARD_WORKER_SHUTDOWN_GRACE_SECONDS`(默认 0 =
立即取消 in-flight,即时停机)内未完成任务继续跑完、超时才取消;等待中第二
次 Ctrl-C 立即强退。**退出码约定:优雅完成 0(含宽限超时后的取消兜底),
强退/异常非 0(强退 = 130)**。被取消 / 硬杀的未完成任务不丢:统一由 lease
过期回收 → `interrupted` → 退避重排(attempt 上限内)。`finboard dev` 停机
同样先优雅后强杀:向 worker 子进程组发 CTRL_BREAK(Windows)/ SIGTERM(POSIX)
并给同一宽限(settings 为 0 时给 10s 兜底窗口),超时才 `taskkill`/kill。
`--shutdown-grace <秒>` 可临时覆盖宽限,多进程形态下同步转发子进程。

不启动 Worker 时,提交端点仍会返回 `202 + job_id`,但任务会停留在 `queued`
直到 Worker 上线。Worker 崩溃后,过期租约由 Worker 启动与**周期性维护**
(默认每 10s)自动回收为 `interrupted`,并在退避窗口(默认 30s)过后自动
重排回 `queued` 重新消费;重试次数(`max_attempts`,默认 3)耗尽的任务置为
`failed`(`error_code=max_retries_exceeded`)。Worker 不触及实盘下单/撤单/
持仓/Kill Switch ——这些由交易内核专用 `finboard-scheduler` 执行,不进入统一队列。

### 研究代码沙箱(issue #216,可选)

agent 经 MCP 提交的因子代码(`finboard_research_code_submit`,issue #215)可在
一次性 Docker 容器内执行(`kind=research_code_run` 任务,worker 单并发):
`--network none` / `--read-only` / `--cap-drop ALL` / 非 root / CPU 与内存限额 /
墙钟超时 kill;数据面为按 `decision_at` 物化的只读挂载(PIT 物理隔离)。
成功输出过质量门(NaN 比例 / 覆盖率,默认各 0.5,不合格 `quality_gate_failed`
且错误指明阈值)后落库为 feature snapshot(issue #217):因子观测名
`u_<name>`,策略规格按名引用(仅 artifact active 且 promotion_status=passed 可引用),run report 携带
`factor_screen` 筛选指标(IC/IR/分层收益/换手率/与既有因子相关性矩阵)。
issue #218 起策略代码同样进入回测:`strategy_kind=user_code` 规格引用
kind=strategy 的 active 且 promotion_status=passed artifact,`finboard_run_queue`(multi_period)逐
决策日在沙箱执行 `decide(ctx) -> 目标权重`(当前权重回显 + 约束视图),
复用组合管线,report 附 `sandbox_provenance`(code commit + 镜像 digest)。
默认关闭,启用前置(Docker Desktop 运行):

```bash
docker build -f docker/research-sandbox/Dockerfile -t finboard-research-sandbox:0.3.2 .
# .env: FINBOARD_RESEARCH_SANDBOX_ENABLED=true
```

开发环境默认使用 `FINBOARD_RESEARCH_SANDBOX_DRIVER=docker`。启用研究沙箱后，
`make dev` 在 Docker 确认镜像缺失时自动构建。若镜像检查因
Docker 未启动或访问受限而失败，启动器会显示 Docker 返回的错误并跳过构建，
开发服务继续启动。Windows 上，若终端可以访问 Docker，但 `uv run` 报命名管道
或 Buildx 锁文件权限错误，请检查工作区的 Python 执行环境是否继承了低完整性标签。

容器级加固验收(参照一致/断网/只读/超时/OOM/PIT)默认跳过:

```bash
FINBOARD_SANDBOX_E2E=1 uv run pytest tests/integration/test_research_sandbox_docker_e2e.py -v
```

Windows 原生研究版由宿主设置 `FINBOARD_RESEARCH_SANDBOX_DRIVER=win_native`，并传入
`FINBOARD_RESEARCH_SANDBOX_NATIVE_ROOT` 指向已安装的 `edition` 目录。它与开发版各用
自己的数据库、端口和工作目录。原生路径使用同一份 `SandboxRunSpec` 和冻结输出契约。
代码和数据在低权限 AppContainer 内读取，运行限额由 Windows Job Object 施加。
公共 Python 运行时共享只读，应用代码、凭据和数据库保持私有。

后续 macOS 和 Linux 适配见 #561。分别通过同一驱动接口评估系统原生隔离。
Linux 需验证命名空间、只读挂载、网络和资源上限。macOS 需验证受支持的沙箱
或虚拟化边界。选择尚未实现或当前宿主不可用的驱动时，研究代码执行返回
`sandbox_unavailable`。历史运行保留原校验和。

### 研究代码验证门与晋级链路(issue #219)

`finboard_research_code_submit` 通过静态校验后只登记 `draft/pending`,不会替换
当前正式版本。`finboard_research_code_promote` 必须将同一 artifact 的 screen
运行与 #57 `validated_oos + final_test_unsealed=true` 实验绑定,并通过
`abs(rank_ic) >= 0.02`、平均换手率 `<= 0.80`、相关性绝对值 `<= 0.80`、至少
2 期的机器门,才转为 `active/passed`;失败证据保留在 draft,旧 commit 回滚也
重新从 draft 开始。

首次晋级的运营闭环(issue #233 + #234):#57 实验经
`finboard_validation_experiment_run` 任务化执行(walk-forward + 一次性揭盲,
揭盲不可重做);draft 产物经规格声明的 `screen_artifact_bindings`
显式绑定进入 screen ResearchRun(入队实绑校验 + manifest 冻结,
promote 四向校验兜底),非 screen 引用门行为不变。

```text
submit -> draft(pending) -- screen + #57 OOS --> active(passed)
                         \-- gate failed --------> draft(failed)
active(passed) -- 新版本晋级或显式退役 --> retired
rollback(old commit) -----------------------> draft(pending)
```

晋级/运行审计固定保存 code commit、dataset release/checksum、参数/checksum、
output checksum 四向引用以及容器日志和资源；模拟盘仍只接受已发布策略和
completed `ResearchRun` 的结构化目标，所有模拟状态写独立 `simulation_*` 表，
不连接 broker,不自动晋级影子盘或实盘。

---

## 统一后台任务队列(issue #117)

研究/数据/回测域的所有耗时任务统一走持久化 `background_jobs` 表(`BJ-` ID),
与实盘 `orders`/`fills`/`positions`/`audit_logs` 完全隔离、无外键。API 只
负责登记任务并立即返回,Worker 用 PostgreSQL `FOR UPDATE SKIP LOCKED` + 租约
+ 心跳从队列安全领取,支持多 Worker、API 重启、Worker 重启和进程恢复。

### 提交契约(202 + job_id)

以下端点提交后立即返回 **`202` + `JobOut`**(不在 HTTP 请求内等待计算):

| 端点 | kind | `result_ref` |
|------|------|--------------|
| `POST /api/data/bulk-download` | `bulk_download` | — |
| `POST /api/data/fetch-all` | `fetch_all` | — |
| `POST /api/data/sync` | `data_sync` | — |
| `POST /api/data/quality/repair` | `quality_repair` | — |
| `POST /api/instruments/datasets/releases` | `dataset_publish` | `release_id` |
| `POST /api/backtest/run` | `backtest_run` | `str(run_id)` |
| `POST /api/research/factors/features/jobs` | `feature_snapshot` | `snapshot_id` |
| `POST /api/research/runs` | `research_run` | `run_id` |

通用入口 `POST /api/jobs`(`kind=echo` 自检)同样返回 `202 + JobOut`;重复
`idempotency_key` 返回 `200` + 已有任务(幂等)。

### 查询与取消

```http
GET  /api/jobs?kind=bulk_download&status=running&queue=data&limit=100   # 列表(可重复参)
GET  /api/jobs/{job_id}                                                  # 单任务详情
POST /api/jobs/{job_id}/cancel                                           # 取消(协作式)
```

取消是**协作式**:`running → cancel_requested`,executor 在下一个 checkpoint
退出后置 `cancelled`;还没被 Worker 领取的 `queued` / `retry_waiting` 任务
直接置 `cancelled`(终态);任务已在终态时返回当前状态不报错。Worker 崩溃/
lease 过期时 `running → interrupted`,由 Worker 周期性维护在退避后自动重排。

前端「任务中心」页(`/jobs`)基于以上 REST 实现全量列表、状态/kind 过滤、
详情与取消,刷新后自动从服务端恢复(不依赖页面内存)。

### 任务状态机(8 态)

```
queued ─▶ running ─▶ succeeded
                  └▶ failed
                  └▶ retry_waiting ─▶ queued(退避后自动重排;attempt 耗尽 → failed)
running ─▶ cancel_requested ─▶ cancelled(协作式取消)
running ─▶ interrupted ─▶ queued(lease 过期回收后自动重排)
queued / retry_waiting ─▶ cancelled(取消还没被领取的任务)
```

`progress_done`/`progress_total`/`phase` 反映执行进度,`result_ref` 按上表
引用产物 ID(前端/Agent 终态后据此查详情),`error_code`/`error_summary` 记录
失败分类与摘要。同 `idempotency_key` 不会创建重复任务。

前端 / 外部研究 Agent 拿到 `job_id` 后,用 `GET /api/jobs/{job_id}` 轮询直到
终态(`succeeded`/`failed`/`cancelled`/`interrupted`),再按 `result_ref`
取产物详情——刷新、切页或关闭浏览器后仍可凭 `job_id` 重新定位任务。

### 边界

- 统一队列只服务**研究/数据/回测**任务;实盘交易内核(盘前检查、收盘撤单、
  日终核对、Broker 心跳、Kill Switch)由专用 `finboard-scheduler` asyncio 调度
  执行,**不进入**统一队列、不暴露为 MCP 工具。
- Worker payload 不含 Tushare token、LLM API key 等敏感凭据。
- 回滚:关闭 Worker 进程即回退到不执行;`background_jobs` 表迁移可 downgrade。


---

## 策略参数与预设

控制台的“策略配置”页面只管理随应用发布、经过测试的内置策略。它不会上传或执行
Python 代码,保存预设也不会启动策略或修改实盘运行配置。

策略参数的单一真值来源位于
`packages/finboard-app/src/finboard_app/strategies/schema.py`:

1. 每个内置策略使用 Pydantic 模型声明参数类型、默认值、必填项、范围/枚举和跨字段约束。
2. `strategies/__init__.py` 的 `StrategyDefinition` 将策略类与参数模型、展示信息和
   `supports_backtest` 能力关联。
3. `GET /api/backtest/strategies` 自动把模型 JSON Schema 转换成前端表单契约;
   策略实例化、回测运行和预设保存复用同一模型校验。

新增内置策略时,只需新增参数模型并登记 `StrategyDefinition`,不要在 API 或 React
页面中按策略名称添加条件分支。未知字段、类型/范围错误和跨字段错误会以结构化
HTTP 422 返回。

策略预设保存在 PostgreSQL `strategy_presets` 表中,应用 `0004_strategy_presets`
迁移后可使用以下 API:

| 方法 | 路径 | 作用 |
|------|------|------|
| `GET` | `/api/strategy-presets` | 列出预设 |
| `POST` | `/api/strategy-presets` | 校验并创建预设 |
| `GET` | `/api/strategy-presets/{id}` | 获取单个预设 |
| `PUT` | `/api/strategy-presets/{id}` | 校验并更新预设 |
| `DELETE` | `/api/strategy-presets/{id}` | 删除预设 |

预设还可保存独立的 `selection` 因子候选池配置。它不混入具体策略参数,因此同一套
过滤和排名规则可供不同内置回测策略消费。该配置默认关闭,保存或载入预设都不会
启动策略。

`POST /api/backtest/run` 接受同样的 `selection` 对象。响应及历史详情包含
`selection_snapshots`、聚合后的 `dataset_versions` 和 `factor_version`;
每个快照给出决策/生效日期、入选标的、发布或跳过状态、跳过原因和校验和。启用
选股但研究数据质量不足时会跳过当日调仓,不会使用部分数据。

回测请求还可传 `benchmark`(issue #184:`{"symbol": "000300.SH"}` 显式基准,
指数日线由 akshare 免积分接口提供,基准不在回测 universe 时引擎单独拉取;
不传时用等权候选池兜底)。基准缺失时 `metrics.benchmark_return` /
`excess_return` 为 `null` + 具名 warning,不再静默 0.0;
`backtest_runs.benchmark_config` 如实归档请求配置。

回测结果的 `fills[].date`(REST / MCP 响应及 `backtest_runs.fills` 落库 JSON)
自 issue #205 起取该笔成交**实际发生的交易日**(与引擎决策时点同一 Asia/Shanghai
收盘约定),此前旧记录落的是任务运行日,历史数据不回填、以 `created_at` 区分;
`equity_curve` 的日期一直是真实交易日,不受影响。

### 静态候选池与策略层 Bar 规则选股

回测请求的 `symbols` 始终是**静态候选池硬上限**:

* **因子选股**(`selection`):由回测引擎在 T 日收盘后从研究数据库冻结 T+1 生效的
  候选池,需要数据契约、版本管理和质量校验。详见 `packages/finboard-backtest/README.md`。
* **Bar 规则选股**(`ma_cross` 策略的 `universe_*` 参数):策略内部消费已到达 Bar
  的研究级轻量过滤,无 I/O、不依赖研究数据,适合快速验证流动性/动量规则。

两者的输出都只能是静态 `symbols` 的子集,不能添加新标的或触发数据下载。Bar 规则
选股的参数随策略 schema 暴露,前端表单自动生成;默认 `universe_mode="all"` 保持
既有回测语义,显式切换为 `liquidity_momentum` 后才启用平均成交额 / 区间动量过滤,
并在 `universe_exit_clear=True` 时通过策略上下文对已有持仓发出卖出意图(仍走完整
风控链路)。行业、市值、基本面和跨截面排名不在 Bar 规则选股范围内,需要使用因子
选股。

在线代码编辑、动态模块导入和运行时执行用户代码不在当前能力范围内。此类能力必须
另行设计隔离与审批,并经过研究、回测、样本外、行情回放、模拟/影子交易和小资金
实盘验证,不能从网页直接进入实盘进程。

### 无代码研究策略规格

研究/回测域提供版本化 `ResearchStrategySpec`,把候选池、因子图、买卖/中性信号、
目标仓位、退出风控、成交假设和样本外验证计划放入一个闭环配置。#60-#64 与
`ma_cross` 均有统一模板;draft、publish、supersede、rollback 和结构化 diff 保留
只读历史。

该能力不是网页 Python 编辑器。API 只接受后端白名单因子、算子和参数,拒绝源码、
模块路径、模板与可执行表达式;保存或发布不会启动回测、模拟盘或实盘。完整 schema、
API、迁移和三个示例见 [无代码研究策略规格](research_strategy_spec.md)。

### 版本化研究数据发布

回测可用 `finboard data release`，也可在数据基座「数据集 → 分类操作 → 行情」
中选择本地缓存的标的和日期范围，把可变 Parquet 缓存冻结为指定
`release_id`;`finboard data release-verify` 可复核 manifest 与全部文件
SHA-256。发布清单会登记到 PostgreSQL `research_dataset_releases`,API
`POST/GET /api/instruments/datasets/releases` 及详情端点提供多资产能力、
逐标的覆盖、`available_at` 和手数/T+N/税费/期货乘数与保证金快照。

发布采用 fail-closed 语义:必需资产能力、元数据、事件、覆盖或 checksum 任一
不完整就不登记可用版本,之前的发布保持不变;冻结 Provider 不会回退到可变缓存或
联网数据源。当前正式覆盖股票以及宽基/跨境/黄金/债券 ETF;可转债和期货只有在
合约元数据与生命周期事件完整时才允许发布。详见
[`packages/finboard-data/README.md`](../packages/finboard-data/README.md#不可变研究数据发布issue-77)。

### 因子实验室与风险模型

研究 API 现在提供版本化因子目录、不可变 `FeatureSnapshot`、alpha
`FactorSignal` 和可追溯实验记录。分析覆盖 Rank/Pearson IC、ICIR、分位收益、
显著性、衰减、换手/成本、参数邻域和市场状态;风险模型独立提供 beta、行业、
资产类别、规模、波动率、流动性、收缩协方差与风险贡献。利率/债券、汇率、黄金、
市场宽度和波动状态以 PIT 市场输入参与分层,不会直接成为买卖信号。

只有与 #57 样本外实验的真实持久化结果一致时,研究信号才可标为
`validated_oos`;网页或 API 不能靠声明 `passed_oos` 绕过验证。所有因子实验室
端点均为离线研究边界,不访问 Broker、账户、订单、持仓或实盘 Risk Manager,
也不提供 Python 策略编辑器。方法、接口和局限详见
[`packages/finboard-backtest/README.md`](../packages/finboard-backtest/README.md#因子实验室风险模型与跨市场特征issue-78)。

### 统一研究回测生命周期

`ResearchRun` 将冻结数据、因子快照、无代码策略规格、标准化信号、约束前后目标
仓位、风险退出状态、10/20/50 万可行性、离散调仓计划、研究订单/成交、成交驱动
持仓/盈亏和绩效报告保存为一条可递归查询的血缘。long-only 研究通过正式
`PortfolioPipelineAdapter` 生成这些阶段，不能由调用方预拼装目标/订单/持仓；
同版本重放会比较与 run ID 无关的结果 checksum。

单资产风险贡献上限现在是硬约束：只减小超限资产敞口，不重新放大其它资产；缺少
协方差、数学不可行或求解不收敛时，ResearchRun 以
`hard_constraint_rejected` 失败关闭且不生成研究订单 artifact。

运行状态覆盖 `queued / running / completed / failed / interrupted / rejected /
cancelled`。逐阶段 PostgreSQL checkpoint 支持重启恢复，run/decision/trace ID
可从成交回溯到候选池和冻结输入。研究表与实盘账户、订单、成交、持仓完全隔离，
持仓只能由研究成交推导。

API 只提供排队、历史、血缘、取消和重放登记，没有同步 `/run` 或 `/execute`
端点。网页仍只编辑结构化策略，不提供 Python
策略代码。完整架构、状态机、artifact/API 契约、错误语义、复现步骤和
`phase1_doc.md` §3.4 映射见
[统一研究回测生命周期](research_run_lifecycle.md)。

固定样本复现:

```bash
uv run pytest tests/unit/research_run tests/unit/test_api_research_runs.py -v
uv run pytest tests/integration/test_research_run_persistence.py -v
```

### 持久化产品模拟盘

已发布且完成机器验证的无代码策略可以进入独立产品模拟盘。模拟账户、会话、决策、
订单、成交、持仓、账本、行情事件和审计均使用 `SIM-*` ID 与 `simulation_*` 表；
后端不导入 Broker/QMT/CTP，也不提供直接创建订单端点。目标仓位必须引用会话批准
的 `ResearchRun` 和真实 signal trace，再经过模拟风险预占、next-bar 撮合和
成交驱动记账。

它与 `MockBroker` 的用途不同：MockBroker 用于开发/CI 验证实盘内核接口，状态以
测试场景为中心；产品模拟盘面向可恢复的长期会话，冻结策略/数据版本，持久化市场
时钟、资金、持仓和审计，并提供独立 REST/WebSocket 查询。模拟结果不代表未来收益，
`eligible` 只是一条审计状态，不会自动启动影子盘或实盘。

架构、撮合与资产假设、换月规则、恢复流程、API 契约和操作步骤见
[持久化模拟交易环境](simulation_trading.md)。

### 配置项说明（InfoHint）

回测、行情数据、设置和策略配置页使用
`web/src/components/InfoHint.tsx` 展示就地说明。公共说明文案集中在
`web/src/lib/infoHints.ts`;后端 schema 生成的策略参数则根据字段描述和约束自动
生成说明。

新增说明时遵循以下约定:

1. 使用 `InfoHint` 展示术语说明,或使用 `HintLabel` 将表单标签、控件和说明关联;
   不在页面中复制自定义 tooltip 定位逻辑。
2. `title` 使用用户看到的术语,`description` 说明作用与操作逻辑,`detail` 补充单位、
   典型范围或安全边界。典型值是示例而不是投资或交易建议。
3. 触发器必须保留可访问名称和原生 `button` 键盘行为。组件支持 hover、focus、
   Enter/Space、Escape 和 click/touch,浮层通过 portal 渲染以避免被滚动容器裁剪。
4. 说明只用于展示,不得在打开/关闭时修改字段、提交表单、启动策略或触发交易动作。
5. 长文案应保持简洁;需要多段操作指南时使用页面正文或文档,不要把 tooltip 变成
   可交互面板。

---

## QMT(迅投 xtquant)实盘接入

> **仅 Windows + miniQMT 环境**。Linux/macOS/CI 使用 mock broker。

### 前置条件

1. 安装 QMT 客户端(券商提供),启动 **miniQMT** 模式并登录资金账号
2. 确认 `xtquant` 可导入:QMT 安装目录下的 `userdata_mini` 文件夹包含 `xtquant` 包
3. 将 `userdata_mini` 路径加入 `PYTHONPATH`,或安装 `xtquant` 到 Python 环境

### 配置

编辑 `.env`:

```ini
FINBOARD_BROKER=qmt
FINBOARD_ACCOUNT_ID=12345678        # QMT 资金账号
FINBOARD_QMT_PATH=C:\QMT\userdata_mini  # userdata_mini 完整路径
FINBOARD_QMT_SESSION_ID=1            # 会话号,多进程须唯一
```

### 运行

```bash
# Windows PowerShell / cmd
uv run finboard run           # 启动 → 连接 → 查询 → reconcile → 等待 Ctrl-C
uv run finboard reconcile     # 单独执行一次本地 ↔ 券商核对
```

### A 股交易规则提醒

- **T+1**:当日买入的股票次日才能卖出;系统通过 `available_quantity`(券商查询)自动校验
- **最小单位**:买入须为 100 股整数倍;卖出可不足 100 股(零股)
- **价格变动单位**:A 股 0.01 元;ETF 0.001 元
- **涨跌停**:超出涨跌停价的订单会被券商拒单
- **集合竞价**:9:15-9:25 / 14:57-15:00,不支持撤单

### session_id 选取规则

`session_id` 是 xtquant 用来区分不同策略进程的标识:

- 同一台机器上同时运行多个进程时,每个进程用不同的 `session_id`
- 单进程重启可以复用同一 `session_id`
- 取值范围:正整数(建议 1-999)

---

## 交易链路

```
Strategy (P5) → Order Intent
        ↓
Risk Manager (下单前检查 + Kill Switch)
        ↓
Order Manager (本地订单状态机 + client_order_id 唯一性)
        ↓
Broker Adapter (QMT / CTP / Mock)
        ↓
券商 / 交易所
        ↓
回报(委托/成交/拒单) → 更新订单 → 更新持仓/资金 → Reconcile
```

**交易安全红线**(改动须先与用户确认,详见 `AGENTS.md`):

- `client_order_id` 必须本地生成且全局唯一
- 下单请求超时禁止无条件重试,须先进入 `UNKNOWN` 再查券商确认
- 持仓的真实来源是券商查询,禁止策略直接改持仓
- 重启后须先完成核对,通过前禁止发新单
- Kill Switch 由交易内核执行,不能只依赖网页按钮

---

## 外部 Agent 接入(issue #108 / #517 / #519 / #520)

FinDashboard 不内置 LLM,也不托管 Agent 运行时:#520 已退役内置 OpenCode
容器、iframe 工作台与 `/api/opencode` 网关。研究 Agent 由**外部 Harness**
(Codex / DeepSeek Harness / ZCode / 外部 OpenCode 等)承担,经 `finboard-mcp`
受控工具层访问研究能力。FinDashboard 仍是数据 / 权限 / 任务 / 审计 / 产物的
唯一事实来源。

### 架构

```
外部 Harness(客户端自管模型 / 会话 / 本地权限)
  ↓ streamable-http + Authorization: Bearer <per-client token>
finboard-mcp(受控 MCP 工具;唯一漏斗 run_tool 强制作用域,#517)
  ↓
FinDashboard service / repository(唯一事实来源)
```

研究工作台入口 = Web `/research/agent-connect`。旧 `/research/workbench`
永久跳转到该页并保留 `?topic=RT-…` 交接上下文(#520)。

### 启动与接入

```bash
# 1) 独立 MCP HTTP server(不依赖交易内核 / Docker / OpenCode)
FINBOARD_MCP_ENABLED=true \
FINBOARD_MCP_TRANSPORT=streamable-http \
FINBOARD_MCP_HOST=127.0.0.1 \
FINBOARD_MCP_PORT=8765 \
uv run python -m finboard_mcp

# 2) 为每个客户端签发可撤销凭据(明文 token 只打印一次)
uv run finboard mcp client create --name codex --preset topic-writer
uv run finboard mcp client list
uv run finboard mcp client revoke MC-xxxxxxxxxxxx
```

Makefile 等价入口:`make mcp-serve-http`(loopback)、
`make mcp-serve-http-remote`(非 loopback,显式 `ALLOW_REMOTE=true` + TLS
反向代理)、`make mcp-client-create`(签发凭据)。stdio 用 `make mcp-serve`
或 `uv run python -m finboard_mcp`,默认只有 `research.read`;需要写操作必须
显式 `FINBOARD_MCP_STDIO_SCOPES`(重启生效)。

| 预设 | 作用域 | 用途 |
|---|---|---|
| `readonly` | `research.read` | 只读研究 / 解释 / 复核 |
| `topic-writer` | `research.read` + `research.write` + `research.run` | 日常研究 Agent(写课题 / 起运行) |
| `data-operator` | 上述 + `data.write` | 数据运维(拉取 / 发布 / 补数) |

- **网络边界**:HTTP 传输必须有凭据;非 loopback 绑定必须
  `FINBOARD_MCP_ALLOW_REMOTE=true` 且置于 TLS 反向代理之后。MCP server
  自身不终结 TLS,也不提供多用户隔离。
- **客户端配置**:逐客户端安装 / 配置 / 排障 / 已验与待验见
  `docs/agent-integration.md`;客户端无关 Skill =
  `.agents/skills/finboard-research/`(`SKILL.md` + `references/` + `presets/`)。
  外部 OpenCode 的仓库级配置仍在 `.opencode/`(项目配置 + agent md),其他
  Harness 自管配置;服务端只按凭据作用域强制。
- **凭据管理**详见 `docs/mcp-client-auth.md`。

### 课题交接(所有客户端一致)

| 场景 | 做法 |
|---|---|
| 用户给 `RT-` 或深链 `/research/topics?topic=RT-…` | 先 `finboard_topic_read(view="context")`:目标版本 / 生命周期 / 开放问题 / 最近轮次 / 断链引用 / `next_actions` |
| 只有标题 / 关键词 | `finboard_topic_read(limit=…, offset=…, view="list")` 找候选,再进 `context` |
| 续等原 `BJ-` | `finboard_job_wait(job_id="BJ-…")`;超时 `completed=false` 续同一 job,不重新入队 |
| 引用原 `RR-` | `finboard_run_get(run_id="RR-…")` 读冻结输入与状态;课题内运行用 `finboard_topic_run_list` |
| 精确证据分页 | `finboard_topic_read(view="refs")` / `finboard_memory_page` / `finboard_decision_projection` |
| 收尾 | `finboard_topic_write(operation="append")` 追加轮次 + `finboard_memory_remember(tags=["research-round"])`;canonical 结论仍写 `docs/research/` 经 PR 维护 |

### 升级 / 回退 / 迁移(#520)

**演练状态(2026-11-10)**:实际演练了「legacy `FINBOARD_OPENCODE_*` 环境变量启动
(告警 + 不崩溃)」「无 OpenCode 配置且无 Docker 时启动并服务研究端点」
「`/research/workbench` 深链跳转保留 `?topic=`」「`/api/opencode/*` 返回 404」。
**升级(已有容器/卷)与回退未演练**——本机 Docker daemon 不可用
(`npipe://./pipe/dockerDesktopLinuxEngine` 不存在),无法创建/验证旧容器与卷;
回归只覆盖「代码路径不再创建/删除任何容器或卷」的静态守卫。完整记录见
`docs/research/rounds/2026-11-10-retire-opencode-520/`。

- **命名卷不自动删除**:旧版本可能留下 `opencode-data`(会话 + `auth.json`)与
  `opencode-config`。FinDashboard 代码**永不删除**这两个卷,升级/回退都不删
  (由 `test_issue_520_opencode_retirement.py` 守卫);需要清理时先只读导出备份:

  ```bash
  docker run --rm -v opencode-data:/d:ro -v "$PWD:/out" alpine \
    sh -c 'cp -a /d /out/opencode-data-backup'
  docker run --rm -v opencode-config:/d:ro -v "$PWD:/out" alpine \
    sh -c 'cp -a /d /out/opencode-config-backup'
  ```

  外部 OpenCode 可自行把数据目录指向解压后的备份(或直接挂载同一命名卷)继续
  使用原会话 / auth;FinDashboard 不再代管该运行时。

- **旧配置键**:`FINBOARD_OPENCODE_*` 已全部退役。升级时 API 启动打印一行
  `api.opencode_settings_retired` 警告并列出仍存在的键名(不阻断启动),随后从
  `.env` / 环境变量删除即可。`FINBOARD_OPENCODE_IMAGE` 等键不再影响任何行为。
- **旧深链**:`/research/workbench?topic=RT-…` → `/research/agent-connect?...`,
  参数原样保留;不存在 404 或空白页。
- **回退(预期行为,未演练)**:回退到 #520 之前的版本时,旧托管容器会按旧配置
  重新创建,卷内会话预期仍在;本版本不会自动启动或删除容器/卷。研究与手工流程
  不依赖任何 OpenCode 进程 —— 缺席时 Web 全功能可用。回退未实跑(本机 Docker
  daemon 不可用),不能当作已验证结论。

### 研究代码沙箱(保留)

`docker/research-sandbox/` 与其 CI job(`sandbox-image`)是研究代码执行的**安全
边界**(一次性容器、`--network none`、只读根、cap-drop ALL、非 root、资源与
墙钟限额),与已退役的 OpenCode 运行时无关,不得随 #520 删除。执行入口仍是
`finboard_research_code_run` / `finboard_factor_series_build`。

### MCP 审计与工具契约

- 每次 MCP 工具调用记录审计事件(structlog + 内存副本;`FINBOARD_MCP_AUDIT_PERSIST=true`
  时追加到独立 `mcp_audit_events` 表,`GET /api/mcp/audit` 可查询);作用域
  拒绝同样进审计,`caller` 记录客户端 ID;
- 工具清单与边界同步规范见 #123:`_INSTRUCTIONS` / Skill
  `.agents/skills/finboard-research/`(`SKILL.md` + `references/tools.md`)/ `ROADMAP.md`
  必须与注册表同步。**唯一事实源 = `finboard_mcp/scopes.py` 的 `TOOL_SCOPES`**;契约
  测试锁定"集合相等",文档不再写死工具总数(#519);
- 按客户端授权(#517):`mcp_clients` 可撤销凭据 + 五个作用域 + 唯一漏斗
  `run_tool` 强制;详见 `docs/mcp-client-auth.md`。

### 回退

- 关闭 MCP 入口:`FINBOARD_MCP_ENABLED=false`(未设置时默认启用,#517)
- 回退 MCP 凭据迁移:`alembic downgrade -1` 删除 `mcp_clients`,可临时回退
  `FINBOARD_MCP_AUTH_TOKEN` 旧共享 token
- 内置 OpenCode 托管已删除,没有可回退的 `opencode_*` 开关;如确需旧工作台,
  回退到 #520 之前的版本(预期可用,未演练;命名卷不会被本版本删除)
- 审计持久化:`FINBOARD_MCP_AUDIT_PERSIST=false`(默认)+ 迁移 downgrade
- 均不影响现有 REST 入口与研究产物。

---
## Git 工作流

详见 `AGENTS.md` 的 *Git 工作流* 与 *Issue / PR 规范* 章节。简要:

- 从 `dev` 切 `feat/<issue-slug-id>`,本地通过 CI 后用 `gh pr create` 提 PR
- **合并 PR 是唯一需要用户确认的步骤**
- 提交信息格式 `<分类>: <修改点描述>`,禁用任何 `Co-Authored-By` 署名

---

## License

Proprietary. 内部使用,未获得授权不得外传。
