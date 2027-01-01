# FinBoard MCP 工具扩展路线图

本文件记录 `finboard-mcp` 包的 MCP 工具分阶段扩展计划。每个阶段对应一个 issue,
按研究流程顺序(数据 → 因子 → 策略 → 回测 → 模拟 → portfolio)推进。

## 同期参照与研究工作台 (#657)

- `finboard_opportunity_single` 增加 D 的五档本金、按年和近期对照、选股时已知平仓记录，以及低频策略的连续账户比较。用 `flat_interval` 分页核对 D 区间初空仓的独立记录、连续账户和同等市值重算。[计算与限制](../../docs/research/rounds/2027-01-01-opportunity-review/report.md)
- 正式研究报告的 `finboard_run_diagnostics(view="capital")` 按冻结决策对照三档资金的可执行性。单列缺失、解除与新增阻塞，保留首次受阻日期供 `finboard_run_day` 继续复核。无撮合或重算。
- `finboard_opportunity_carry_scan` 的分页与排名按本金隔离。`finboard_opportunities` 支持独立目标价试算、五档预算对比、整手预算区间与下一手的成本、自填卖价的净盈亏与达标差额、分期净达标及跟踪进度。
- `finboard_run_diagnostics(view="performance")` 与 `finboard_backtest_history_get(include_performance=true)` 按同一估值区间对照冻结基准与现金参照。
- `finboard_data_catalog_presence` 通过逐标的索引反查发布。以上均使用 `research.read`，不启动研究或变更账户。

## 多因子单持仓复核 (#647)

#655 复用 `finboard_opportunity_single(study="selective")`，按组只读查询[5 万元低频单持仓比较](../../docs/research/rounds/2026-12-18-selective/report.md)。同时核对扣费达标、分段、空仓、资金回撤与长时间未恢复的风险。B1 附全部决定日。限已用历史的探索。

`finboard_opportunity_carry_scan` 在本机最新共同交易日或指定日期，分页复排主板 D 方案。保持四份发布身份，完整扫描后返回空仓假设排名。

#653 复用 `finboard_opportunity_single(study="large_move")`，按组只读查询[20% 目标核算](../../docs/research/rounds/2026-12-18-large-move/report.md)。区分净盈利和净赚至少 20%，对照 5,000 和 50,000 元单次上限、量价确认与前十日大单条件。限历史研究。

#651 在 `finboard_opportunity_single` 补齐 252 日年化、日历年化、夏普和固定费用假设。双倍费用按重算后的权益单列，空仓参考价与账本持仓目标分开显示。

`finboard_opportunity_single` 默认展示连续分红 D 的滚动账本，原留段 O 用 `study=original`。末日空仓假设与连续账户分列。`finboard_opportunities` 的 scan 在同一服务进程收齐各页后返回 C 筛选的 F 多因子前三名与评分拆分。仅用于历史解释。

`finboard_opportunity_single` 通过 `research.read` 分页读取冻结的排名理由和 5000 元账户明细，见[核算报告](../../docs/research/rounds/2026-12-17-single-rank/report.md)。研究观察不进入正式组合、模拟或实盘。

## 手动做多观察 (#641)

`finboard_opportunities` 通过 `research.read` 提供固定历史报告、主板按股复盘、分页扫描与后续行情复核。外部 Harness 可直接解释或返回深链。观察结果不进入交易内核或正式验证。见[试验与边界](../../docs/research/rounds/2026-12-17-opportunities/report.md)。

## 外部助手访谈建题（#640）

`finboard_topic_interview_preview` 用已有答案逐问，`finboard_topic_interview_save` 保存草稿、
激活或修订。`finboard_source_check` 检查归档目标版本，`finboard_topic_read` 供跨会话交接。
不接入模型或启动任务。详见 [课题契约](../../docs/research/workspace-contract.md)。

## 历史阶段索引(2026-08;当前能力见末尾新增阶段及注册schema)

**该阶段已实现以下工具族(当前数量以实际注册schema为准)**(issue #108 / #110 / #124 / #125 / #126 / #127 / #128 / #136 / #137 / #138 / #139 / #140 / #141;#170 / #171 / #172 / #173 / #174 / #175 / #183 / #184 / #186 / #189 / #190 / #203 / #214 / #215 / #216 / #217 / #218 / #219 / #221 为既有工具的执行语义与契约增强 / 新增网格工具):

| 命名空间 | 工具数 | 工具 | 能力 |
|----------|--------|------|------|
| `finboard.run.*` | 7 | list / get / artifacts(只读);queue / cancel / replay / lineage(写) | ResearchRun 查询 + 生命周期(3 只读 + 4 写,✅ #127;list/get/queue 返回 execution_mode single_shot\|multi_period,#183;queue 入队 universe 候选池非空预检,空池秒级 invalid_argument 附排除统计与缺失字段,#186;single_shot 缺冻结快照入队秒级拒绝附 execution_mode 与缺失因子源,multi_period 使用 decision_schedule，旧频率字段拒绝，#613;组合可行性预检——静态池 < ceil(1/生效 max_risk_contribution) 秒级拒绝 + risk_config.overrides 接线风险退出(两分区键位:组合约束在 portfolio_config、风险退出在 risk_config),#303) |
| 研究代码与沙箱 | 7 | research_code submit / list / get / rollback / promote、research_code_run enqueue / get | 代码静态校验与版本化(5 个,✅ #215/#219);一次性沙箱执行(2 个,✅ #216),研究域不连 broker;screen 显式绑定通道(✅ #234,无新工具) |
| `finboard.memory.*` | 7 | remember / list / get / forget / correct / confirm / archive | 研究长期记忆 |
| 数据查询 | 9 | instrument list/get/search、dataset_release list/get、dataset_manifest_list、data_cache_status、data_quality_check、tushare_quota | 标的元数据 / 数据集发布 / 缓存状态 / 数据质量 / Tushare 配额(✅ #124) |
| 因子实验室 | 12 | factor_catalog、feature_snapshot list/get/create/job_start/job_status、factor_signal list/get、factor_experiment list/get/create/sync_validation | 因子目录 / 特征快照 / 因子信号 / 因子实验(8 只读 + 4 写,✅ #125;job_start/status 在 #136 迁移到持久化队列;factor_catalog 为唯一因子事实来源,v1 选股目录自其投影生成,#214) |
| 策略规格 | 16 | strategy registry/template/list/history/version_get/diff、preset list/get(只读);strategy validate/draft_create/supersede/publish/rollback、preset create/update/delete(写) | 无代码版本化生命周期(8 只读 + 8 写,✅ #126);validate 返回 universe_precheck(依赖字段缺失 warning + 空池预览,#186) |
| 回测 | 7 | backtest_strategy_list、backtest_history_list/get、backtest_grid_get(只读);backtest_run(同步/异步 + strategy_spec 路由)、backtest_history_delete、backtest_grid_submit(写) | 行情回放 + 纸面撮合 + 批量参数网格(4 只读 + 3 写,✅ #127 + #175;strategy_spec 形态多期再平衡回放 execution_mode,#183;benchmark_symbol 显式基准 + 基准缺失 null,#184;strategy_spec 形态入队 universe 候选池预检,#186;strategy 形态 run_async=true 或按估算工作量自动切换入队 backtest_run 后台任务返回 job_id,#189;selection.factor_version 报错列合法枚举 + grid_get 默认不返回曲线(显式 equity_mode 才返回),#190;因子目录收敛为 FACTOR_LAB_CATALOG 唯一事实来源,v1 选股目录为投影层,#214) |
| 模拟盘 | 21 | sim_account list/get/create、sim_session list/get/create/start/pause/stop/archive/reset、sim_orders/fills/positions/ledger/audit/report(只读);sim_decision_submit、sim_market_event、sim_session_evaluate、sim_order_cancel(写) | 持久化隔离模拟盘(10 只读 + 11 写,✅ #127 + #139) |
| portfolio | 4 | portfolio_allocate / sizing / feasibility / attribution | 组合计算(纯计算,无 DB 写入,✅ #128) |
| `finboard.job.*` | 6 | job list/get(只读);job enqueue/cancel/archive/unarchive(写) | 统一后台任务队列监控与提交(2 只读 + 4 写,✅ #136;archive/unarchive 归档隐藏不删除 + `archived=exclude\|only\|all` 列表过滤 + 批量归档回计数,✅ #221) |
| 数据写操作 | 12 | data_fetch(同步)、fetch_all/sync_universe/bulk_download_start/quality_repair/dataset_release_publish(任务化)、data_config_get/update、etf_sync/batch_confirm/update/review_queue | 数据准备闭环:拉取/批量下载/同步/质量修复/数据集发布/调度配置/ETF 元数据(2 只读 + 10 写,✅ #137) |
| #57 验证实验 | 7 | validation_experiment create/list/get/reject/add_trial/delete/run | OOS 样本外验证实验元数据 CRUD(2 只读 + 4 写,✅ #138)+ 执行入队(1 写,✅ #233:walk-forward + 一次性揭盲任务化) |
| 自选股 | 7 | watchlist list/get(只读);create/update/delete/add_symbols/remove_symbol(写) | 用户标的组管理:保存常用回测标的集合(2 只读 + 5 写,✅ #140) |
| 报告聚合与导出 | 3 | report_run / report_backtest(只读聚合);report_export(导出 CSV/Markdown 文件) | 可交付报告:聚合 ResearchRun/回测报告并导出文件(3 只读,✅ #141) |

## Planned 阶段(#128)

### ✅ #124 数据查询工具(已完成)
9 个只读工具:instrument list/get/search、dataset_release list/get、
dataset_manifest_list、data_cache_status、data_quality_check、tushare_quota。
复用 `InstrumentRepository` / `ResearchDatasetReleaseRepository` /
`ParquetCache` / `BarQualityChecker` / `shared_tushare_budget`。

### ✅ #125 因子工具(已完成)
11 个工具(7 只读 + 4 写):
- 只读:factor_catalog、feature_snapshot list/get、job_status、
  factor_signal list/get、factor_experiment list/get
- 写:feature_snapshot create(同步构建)/ job_start(异步任务)、
  factor_experiment create(冻结实验)/ sync_validation(同步 #57 终态)

复用 `factor_lab_catalog` / `FeatureSnapshotRepository` /
`FactorSignalRepository` / `FactorExperimentRepository` /
`FactorExperimentValidationService` / `build_price_feature_snapshot` /
`FeatureSnapshotJobManager`。`FeatureSnapshotJobManager` 从 `finboard-api`
迁移到 `finboard-backtest`(纯标准库实现,API 与 MCP 共享,避免循环依赖)。

### ✅ #126 策略规格工具(已完成)
16 个工具(8 只读 + 8 写):
- 只读:strategy registry/template/list/history/version_get/diff、
  preset list/get
- 写:strategy validate(纯计算,不持久化)/ draft_create / supersede /
  publish / rollback、preset create/update/delete

复用 `compile_registered_strategy_spec` / `build_strategy_template` /
`list_strategy_capabilities` / `structured_diff` /
`ResearchStrategySpecRepository` / `StrategyPresetRepository` /
`get_strategy_definition`。MCP 层直接调用 repository + 编译函数(无 FastAPI
依赖);preset 参数校验复用 `get_strategy_definition(kind).params_model`,
绕开 API 路由的 `validate_strategy_params_for_api`(HTTPException 耦合)。
版本生命周期完整:draft → publish → supersede → rollback。

### #127 回测 + 模拟盘 + 研究运行工具(已完成)
26 个工具(12 只读 + 14 写):
- **回测**(5,3 只读 + 2 写):backtest_strategy_list(可用策略 + 参数 schema)、
  backtest_run(同步运行,返回 metrics/equity/fills/snapshots)、
  backtest_history_list/get、backtest_history_delete
- **模拟盘**(18,10 只读 + 8 写):sim_account list/get/create、
  sim_session list/get/create/start/pause/stop/reset、
  sim_orders/fills/positions/ledger/audit/report(只读);
  sim_decision_submit(结构化目标仓位 → 生成订单,不直接创建订单)、
  sim_order_cancel(写)
- **研究运行写**(4,扩展 ``finboard.run.*``):queue(冻结 + 登记 queued)、
  cancel、replay(复制 completed)、lineage(artifact 血缘)

复用 `BacktestEngine` / `BacktestRunRepository` / `SimulationService` /
`SimulationRepository` / `ResearchRunCoordinator` /
`SqlAlchemyResearchRunStore`。模拟盘边界(#83)不变:只接受结构化目标仓位
(不直接创建订单)、不连 broker、不自动晋级实盘。模拟域异常
(``SimulationNotFoundError`` / ``SimulationConflictError`` /
``SimulationTransitionError`` / ``SimulationRiskError``)映射为对应
``McpToolError`` kind(not_found / conflict / invalid_argument)。
ResearchRun 写工具(queue/cancel/replay/lineage)复用与 API 路由相同的
manifest 冻结 + coordinator 模式,不在 HTTP/MCP 请求内执行回测本身(由
离线 worker 调 ``ResearchRunCoordinator.execute`` 完成)。

### #128 portfolio 计算工具(已完成)
4 个纯计算工具(无 DB 写入,无副作用):
- `finboard_portfolio_allocate` —— 目标权重分配(equal_weight /
  inverse_volatility / erc)+ 约束 + 风险报告
- `finboard_portfolio_sizing` —— 离散手数 sizing(目标权重 → 可执行手数 +
  费用 / 保证金 / 滑点)
- `finboard_portfolio_feasibility` —— 固定资金档位(10万/20万/50万)可行性评估
- `finboard_portfolio_attribution` —— 绩效归因分解(需协方差,≥30 观测)

复用 `finboard_backtest.portfolio`(`build_portfolio` / `solve_sizing` /
`evaluate_capital_tiers` / `compute_attribution`),输入参数与 REST
`POST /api/portfolio/*` 一致。组合计算使用 `research.read` 作用域。
`AllocationError` / `SizingError` / 协方差失败 / `ValueError` 映射到
`invalid_argument`。`to_jsonable` 对嵌套
dataclass 列表逐元素序列化(顶层是 list 时 `dataclasses.asdict` 不递归)。

### ✅ #136 任务队列工具(已完成)
4 个工具(2 只读 + 2 写),把 #117/#142/#143/#144 建立的持久化
`background_jobs` 队列以受控 MCP 工具暴露:
- 只读:`finboard_job_list`(list_recent,可选 kind/status/queue 过滤)、
  `finboard_job_get`(查单个任务详情,含 result_ref 产物引用)
- 写:`finboard_job_enqueue`(登记 queued 任务,kind 白名单全是研究/数据域)、
  `finboard_job_cancel`(协作式取消,终态幂等返回当前状态)

复用 `BackgroundJobRepository` + `JobOut` schema + `generate_background_job_id`,
不裸 SQL。`enqueue` 的 `_ALLOWED_KINDS` 白名单:`echo` / `research_run` /
`feature_snapshot` / `bulk_download` / `dataset_publish` / `backtest_run` /
`data_sync` / `fetch_all` / `quality_repair`(全是研究/数据域,不含实盘能力)。

同时把 `feature_snapshot_job_start/status`(#125)从已弃用的进程内
`FeatureSnapshotJobManager` 迁移到持久化队列(复用 `enqueue_job` +
`BackgroundJobRepository.get`),与 #144 落地的 REST 口径一致。

边界:任务队列只服务研究/数据/回测类任务;交易内核(盘前检查/收盘撤单/
日终核对/Broker 心跳/Kill Switch)由专用 `finboard-scheduler` asyncio 调度
执行,不进入统一队列。回滚:移除 4 个 `finboard_job_*` 工具即可,不影响
#142/#143/#144 的 worker/任务表/REST 接口。

**#221 扩展(归档,2 写 + list 过滤)**:新增 `finboard_job_archive`(单个
job_id 或按 kinds/statuses/finished_before 批量,批量只回 archived_count,
#206 精神)与 `finboard_job_unarchive`;`finboard_job_list` 加
`archived=exclude(默认)|only|all`。归档是 `background_jobs.archived_at`
展示维度:隐藏不删除、单查始终可达、仅终态可归档、归档即冻结(worker
`requeue_due` 跳过)。回滚:移除 2 个新工具 + archived 参数即可。

### ✅ #137 数据写操作工具(已完成)
12 个工具(2 只读 + 10 写),补全 #124 只读数据查询之外的数据准备能力,
打通「数据→因子→策略」闭环第一步:

- **任务化长耗时(5,写)**:`data_fetch_all` / `data_sync_universe` /
  `data_bulk_download_start` / `data_quality_repair` /
  `dataset_release_publish` —— 复用 `BackgroundJobRepository.create_or_get`
  登记 `queued` 任务并立即返回 202 + `job_id`,与 REST 语义端点口径一致
  (idempotency_key 公式相同 → agent 与 REST 提交同一任务命中同一 job_id)。
  进度/状态/取消统一走 `finboard_job_get` / `finboard_job_cancel`(#136)。
- **同步短任务(1,写)**:`data_fetch` 拉单个标的(主源失败 fallback),直接写
  `ParquetCache`,不进队列(与 REST 一致)。
- **配置读写(2)**:`data_config_get`(只读,读 `data_config.json`)/
  `data_config_update`(写,合并字段)。
- **ETF 元数据闭环(4)**:`etf_sync`(默认 `dry_run=True` 预览)/
  `etf_batch_confirm` / `etf_update`(人工覆盖,写审计流水)/
  `etf_review_queue`(只读)。

复用 `EtfMetadataRepository` / `ParquetCache` / provider /
`ResearchDatasetReleaseCreate`(schema 校验)。`data_config_*` 复刻 REST 的
`_load_config` / `_save_config`(在 `asyncio.to_thread` 内执行避免阻塞事件循环)。
不实现 `bulk_download_status` —— #117 已合并,REST 状态端点已下线,状态查询走
`finboard_job_get`。

边界:由 `run_tool` 校验客户端作用域。
`config_get` / `etf_review_queue` 只读自动允许。`requested_by` 统一用
`mcp:<kind>` 前缀(审计区分入口,REST=`api:`,MCP=`mcp:`)。不连 broker /
账户 / 订单 / 持仓。回滚:移除 `register_data_write_tools(mcp)` 调用 +
`data_write.py` 即可,不影响 REST / 现有只读 MCP 工具 /
#117 队列。

### ✅ #138 验证实验工具(已完成)
6 个工具(2 只读 + 4 写),把 REST `/api/research/experiments`(#57 OOS
样本外验证实验系统)的 6 个端点暴露为 MCP 工具,补齐 OOS 过拟合控制闭环:

- 只读:`finboard_validation_experiment_list`(可选 status 过滤)、
  `finboard_validation_experiment_get`(详情 + 全部 trial,含 FAILED/REJECTED)
- 写:`finboard_validation_experiment_create`(假设/计划/门一次性冻结,
  thresholds/robustness 全部有默认值)、`reject`(REJECTED + 原因,
  终态冲突 → conflict)、`add_trial`(登记 trial,预算/终态冲突 → conflict)、
  `delete`(级联删除 trial)

复用 `ResearchExperimentRepository` / `ResearchTrialRepository` /
`new_experiment` / `transition_status` / `increment_trials_used`。
与因子实验(`finboard.factor.experiment.*`,#78/#125)是**两套独立但耦合的
系统**:因子实验通过 `validation_experiment_id` 引用本批工具创建的 #57 实验,
再经 `factor_experiment_sync_validation` 同步终态 —— agent 现在能跑通
「创建验证实验 → 登记 trial → 因子实验引用 → sync 终态」完整链路。

边界:元数据 CRUD 不触发 `ValidationRunner` 执行;**执行入口见 #233**
(`finboard_validation_experiment_run`,`kind=validation_experiment` 后台
任务,含一次性揭盲)。trial_id 用 `{experiment_id}-mcp-{uuid}` 前缀
(审计区分入口)。不触及交易安全红线。回滚:移除
`register_validation_experiment_tools(mcp)` 调用 + `validation_experiments.py`
即可,不影响 REST 端点 / 因子实验工具 / 研究产物。

### ✅ #233 验证实验执行任务化(已完成)

补齐 #219 晋级门 OOS 半边的运营入口 —— 在此之前 `ValidationRunner` 只有
单测调用,任何实验都到不了 `validated_oos + final_test_unsealed`,
`finboard_research_code_promote` 的 validation 门永远不可满足:

- 新增 `finboard_validation_experiment_run`(`research.run`):入队 `kind=validation_experiment` 后台任务(worker 单并发)。
  入队预检秒级拒绝:实验不存在(not_found)/ 终态或已揭盲(conflict)/
  预算耗尽(invalid_argument);执行端重放同一组检查(双保险 fail-closed)。
- `ValidationExperimentExecutor`:`run_in_sample`(候选来自
  `strategy_params_space` 网格,逐 trial 落库,失败也算试验,逐 trial 提交
  无半写)→ `run_walk_forward`(OOS 门 + 稳健性 + DSR/PSR/PBO)→
  `unseal_final_test`(一次性揭盲)。`JobResult`:validated_oos → succeeded
  (result_ref=experiment_id);rejected → failed 附可读阈值原因。
- **揭盲不可重做**:实验终态 / 已揭盲后重复执行抛具名
  `experiment_not_runnable`(ExecutorError,不可重试),不产生第二次最终
  测试集评估;`max_attempts` 默认 1(自动重试只会重复消耗预算)。
- **断点续跑安全**:trial_id 由 (experiment_id, 候选序号) 确定性生成、
  按 trial_id upsert;重入预载已持久化 trial 并只跑缺失候选,
  `trials_used` 不重复递增。
- runner 工厂注入:默认按实验 `version_stamp.selection_config[
  "validation_trial_runner"]` 声明的 `{strategy, symbols, provider?,
  params?, capital?}` 构建注册表策略回测(直驱 BacktestEngine,不落
  backtest_runs);未声明执行期报具名 `trial_runner_unconfigured`
  (fail-visible,不猜测回测语义)。
- 回滚 = 移除 executor 注册与 `finboard_validation_experiment_run`;实验
  仍可走手工 runner 路径。

### ✅ #139 模拟盘补全工具(已完成)
3 个写工具(2 写生命周期 + 1 行情投递),补全 #127 之后的模拟盘生命周期缺口,
agent 现在能跑通完整生命周期:创建账户+会话 → start → 投 K 线撮合 → 提交
决策 → stop → evaluate → archive:

- `finboard_sim_session_archive` —— `POST /api/simulation/sessions/:id/archive`:
  stopped → archived,账户同步归档(`account.status=ARCHIVED`),记
  `session_archived` 审计;归档后仅 reset 可用。
- `finboard_sim_market_event`(⭐)—— `POST /api/simulation/sessions/:id/
  market-events`:投递单条 OHLCV K 线(`SimulationBarIn`)驱动撮合引擎,
  仅 running 会话接受;按 `source_event_id` 幂等(同 id + 同 checksum →
  `duplicate=true`,同 id 不同内容 → conflict),市场时钟禁止倒退;返回
  `SimulationProcessOut`(duplicate/fill_ids/rejected_order_ids/equity/
  clock_at)。**这是 agent 推进模拟盘撮合的唯一入口。**
- `finboard_sim_session_evaluate` —— `POST /api/simulation/sessions/:id/
  evaluate`:仅 stopped 会话,计算交易日数 + failed 事件 + max_drawdown,
  设 `promotion_status=ELIGIBLE/FAILED`;`minimum_trading_days` 默认 2;
  `automatic_live_promotion` 恒 False(遵守 #83 边界,不自动晋级实盘/影子盘)。

复用 `SimulationService.process_bar / evaluate_session / transition_session`
+ `simulation_schemas` 的 `SimulationBarIn / SimulationProcessOut /
`SimulationEvaluateIn`。写工具受 `_require_write_enabled` 守卫。批量行情
回放(如回测数据驱动模拟)不在本批,后续可扩展批量工具或接入 #117 任务化。
不触及交易安全红线。回滚:移除 `sim_session_archive` / `sim_market_event` /
`sim_session_evaluate` 三个工具即可,不影响 REST 端点 / 领域服务 / 既有工具。

### ✅ #140 自选股工具(已完成)
7 个工具(2 只读 + 5 写),把 REST `/api/watchlists`(routes/watchlist.py)的 7 个
端点暴露为 MCP 工具,agent 可管理「用户标的组」—— 保存常用回测标的集合,
为回测 / 研究准备标的池(前端 Backtest.tsx 已用 watchlist 作为回测标的
选择器,#39):

- 只读:`finboard_watchlist_list`(全部标的组 + 成员数)、
  `finboard_watchlist_get`(详情 + 成员列表 symbols)
- 写:`finboard_watchlist_create`(name + description?)、`update`(partial:只更新
  提供的字段,不传保持原值 —— 比 REST PUT 全量语义更安全)、`delete`(DB
  外键 `ondelete=CASCADE` 级联删除成员)、`add_symbols`(输入按序去重 +
  已存在跳过,不触发 `(watchlist_id, symbol_code)` 唯一约束冲突)、
  `remove_symbol`(不存在时为空操作,与 REST 一致)

复用 `WatchlistRepository`(REST 路由直接调用 repository,无独立 service 层,
MCP 与 REST 同层同行为);404 语义 → `not_found`;`symbol_code` 是普通
`String(20)` 代码(如 `000001.SZ`),无外键约束指向 instruments。写工具受
客户端作用域授权。自选股与 strategies /
simulation 无关联,是独立用户管理查找列表,不触及交易安全红线。回滚:
移除 `register_watchlist_tools(mcp)` 调用 + `watchlists.py` 即可,不影响
REST 端点 / 既有工具。

### ✅ #141 报告聚合与导出工具(已完成)
3 个只读工具,让 agent 能「生成可交付报告」—— 聚合研究运行 / 回测报告并导出
为文件(全仓此前无任何 PDF/CSV/Excel 导出能力):

- `finboard_report_run` —— 聚合单个 ResearchRun:run 元信息 + `result` 指标
  (ResearchRunReport 扁平字段)+ 全部 artifacts(含 report / equity / decisions
  各阶段 payload),结构化为 envelope.data
- `finboard_report_backtest` —— 聚合单条回测历史:运行元信息 + metrics +
  equity_curve + fills + summary(标准化结构)
- `finboard_report_export` —— 把聚合报告导出为 **CSV / Markdown** 文件,写入
  `FINBOARD_EXPORT_DIR`(缺省系统临时目录下 `finboard_exports`),返回绝对路径
  与文件元信息;只读(不写 DB)

聚合与渲染在 `finboard_mcp/reporting.py`(纯标准库 `csv` + 字符串模板,**零新
依赖**,PDF 留后续 issue);复用 `ResearchRunRepository` / `BacktestRunRepository`。
CSV 带 UTF-8 BOM(Excel 打开中文不乱码)、每节 `# 标题` 注释行 + 表头 + 行、
节间空行;Markdown 为 `##` 分节表格。模拟盘报告导出不在本批(`finboard_sim_report`
已覆盖生成,导出可后续扩展 `kind=sim`)。与 #117/#136 协同:报告生成若长耗时
(如含归因重算)可后续任务化。不触及交易安全红线。回滚:移除
`register_report_tools(mcp)` 调用 + `reports.py` / `reporting.py` 即可。

### ✅ #170 multi_factor 信号引擎(已完成)
已发布 multi_factor 规格经 `finboard_run_queue` → worker 端到端执行(信号引擎
+ 组合流水线 → 14 stage artifacts → COMPLETED);执行失败(如快照缺因子源)时
`finboard_run_get` 可见错误码与摘要,`research_runs` 不停留在 QUEUED。其余
strategy kind(etf_rotation 等)仍明确报 not_implemented。实现位于
`finboard_backtest.research_run.signal_engine`(FeatureGraph 算子 +
SignalRules comparator 求值 + universe 过滤 + 协方差估计),worker 侧
`build_signal_engine_adapter_factory` 按 kind 分发。

### ✅ #171 research_data_sync 任务(已完成;#392 起 kind 改名 dataset_sync)
`finboard_job_enqueue(kind=research_data_sync)` 编排 research 数据表
(估值 / 财务 / 行业)摄取:profiles 全量一次、daily 逐交易日、financial /
industry 逐标的;逐标的接口接入 tushare_budget 限流,确定性 dataset_version
断点续跑,单类失败不覆盖已发布数据,重复执行幂等。kind 白名单同步
`_INSTRUCTIONS` / Skill `tools.md` / REST `/api/jobs`。根元包启用
`finboard-data[tushare]` extra(未装 SDK / 未配 token fail-fast 报错可操作)。

### ✅ #172 回测返回体积控制(已完成)
`finboard_backtest_run` / `finboard_backtest_history_get` /
`finboard_report_backtest` 三处统一 `equity_mode: summary | full`(默认
summary):equity 降采样(首末点保留、时序单调、点数 ≤ max_points,默认 200),
`full` 与现状完全一致;`history_get` 支持 fills 分页(fills_limit /
fills_offset / fills_total)。降采样在 `finboard_mcp/downsample.py`,纯展示层
变换,落库仍存全量。

### ✅ #173 selection 输入模式(bars / snapshot)(已完成)
`backtest_run` 的 `selection.inputs_mode` 支持 `research_db`(默认)/
`bars` / `snapshot`:`bars` 模式纯价格因子(momentum / volatility_20d)从回测
行情计算,不要求 daily_metrics 发布,dataset 未发布降级为快照 warnings 而非
整日 SKIPPED;`snapshot` 模式用 `snapshot_ids` 直接消费冻结 FeatureSnapshot
观测(available_at <= decision_at 过滤)。`required_datasets` 按所选因子依赖
推导。`_INSTRUCTIONS` / Skill `tools.md` 已同步。

### ✅ #175 批量参数网格回测(已完成)
2 个新工具(1 写 + 1 只读),支撑「合理实验」:一个假设下多组参数对比择优,
替代逐个手跑 `backtest_run` 再人工对比:

- `finboard_backtest_grid_submit`(写)—— 一次提交 N 组参数:组合展开
  (显式列表 `params_list` 优先 / 笛卡尔积 `params_grid`)+ **上限封顶**
  (默认 20,硬上限 50,超限 `invalid_argument`,防误操作打爆队列)→
  逐组合参数校验(复用 `_validate_backtest_params`,任一组合非法即拒,不落库
  不入队)→ 网格定义与 N 个 `kind=backtest_run` job **同一事务**落库
  (全有或全无)→ 返回 grid_id + job 指针。网格定义持久化在新增
  `backtest_grid_runs` 表(独立产物表,不建外键;`grid_id` 为 `BTG-` 前缀),
  `grid_idempotency_key` 幂等重提交返回同一网格(组合定义不同 → conflict)。
  每个 job payload 带 `grid: {grid_id, combo_index}` 归属标记(executor 忽略)。
- `finboard_backtest_grid_get`(只读)—— 按 grid_id 聚合对比表:逐组合读 job
  状态 + result_ref 回测记录 → 指标矩阵(`metric_fields` 规范列序,收益/回撤/
  夏普/胜率/超额/换手/费用等)+ 关键指标竞争排名与最优标注(全部「越高越好」,
  max_drawdown 负值越高=回撤越小;同值同排名)+ **失败组合带错误码单列**
  (failed/cancelled/interrupted/产物缺失,不影响成功组合返回)。
  `complete=false` 表示还有组合未到终态。equity 曲线默认**不返回**(#190:
  `equity_mode=none`,只留 `equity_point_count` 点数提示,9 组合 x 200 点约
  100-200KB 不再默认灌爆响应);显式 `summary`/`full` 才降采样/全量返回
  (summary 复用 #172 降采样形态,默认 200 点,首末保留)。顺带修 worker 兜底日志:ExecutorError
  是 dataclass,`str()` 为空导致任务行 error_summary 丢失 —— 优先取
  `.summary`。

边界:研究域 only(#136)—— 只入队白名单内的 `backtest_run` 任务,不连
broker / 账户 / 订单 / 持仓;`_INSTRUCTIONS` / Skill `SKILL.md` +
`tools.md` 已同步(工具总数 113 → 115)。回滚:移除
`register_grid_tools(mcp)` 调用 + `grid.py` + 迁移 downgrade
(`drop_table backtest_grid_runs`)即可,不影响既有回测 / 队列工具。

### ✅ #187 冻结发布多数据集联合发布(已完成)
`dataset_release_publish` 的 `release_kind` 扩为 4 值,补上研究数据冻结发布
(工具契约已同步):

- `release_kind=daily_metrics|financial_indicators`:从 `research_*` 表
  (dataset_sync 摄取,#392 前称 research_data_sync)冻结基本面/财务指标发布——字段白名单
  (`DAILY_METRICS_FIELDS` / `FINANCIAL_INDICATORS_FIELDS`)、parquet 冻结
  (每标的按 kind 目录)、质量门(覆盖率 + 元数据完整;`all_null_fields` 仅作
  可见 warning)、同名 dataset 版本递增 `schema_version`。A 股校验要求
  `source=tushare`,`adjustment` 固定 `none`。
- 联合消费:因子快照可引用 bars 主发布 + research 发布的联合集,产出
  pb / 市值 / 换手 / ROE 等基本面因子;`strategy_validate` 的
  `dataset_release_ids` 可同时引用多份发布(universe 预检仍落 bars 主发布)。
- `_INSTRUCTIONS` / Skill `tools.md` 已同步。回滚:不接受新 release_kind
  即回退,不影响既有 bars 发布(REST/MCP 同源)。

### ✅ #206 研究/回测 MCP 返回瘦身(已完成)
按 P0→P3 逐级瘦身,默认响应从 MB 级降到 KB 级,决策信息量不变。全部为纯
展示层变换,不改语义、不动落库(与 #172 equity 降采样同先例):

- **P0 详情接口 `view=summary|detail`,默认 summary**:
  - `dataset_release_get`:summary 复用 `_release_summary_to_dict`(头部 +
    capabilities + 覆盖统计),**省略逐标的 instruments 数组**(全市场发布
    实测 ~97MB);detail 走 `as_dict()`(诊断用)。
  - `run_get` / `report_run`:summary 把 universe 逐标的判定聚合为
    `{total, included, excluded_by_reason}`(服务端聚合,与全量判定一致)、
    fills 按决策计数、metrics 剔除 equity_curve(以点数提示),不序列化
    manifest/result/UNIVERSE/FILLS 全量 payload;detail 保留现行为。
- **P0 fills 分页有界**:`backtest_history_get` 默认 `fills_limit=200`
  (`fills_total` 元数据已有);`report_backtest` 补 `fills_limit/offset`
  分页(默认 200,`null` 全量);REST/MCP 导出文件保持全量。
- **P1 写操作回显瘦身**:`run_queue` / `strategy_draft_create` /
  `strategy_publish` 返回精简回执(id/version/status/checksum/
  execution_mode/created_at + detail_hint),全文走对应 get;
  `backtest_run(strategy_spec)` 路由同步适配。
- **P1 grid 公共字段上提**:`grid_get` 网格级公共字段(strategy/symbols/
  start/end/capital/adjust/params=base_params)在头部只出现一次,combo 去掉
  params(组合差异由 label 承载,完整参数 = params + label)。
- **P2**:`backtest_history_list` symbols 前 10 只 + `symbol_count`;
  `job_get` 加 `view=none|summary|detail`(none=轮询最小集,summary 默认剥
  payload);信封 `ToolEnvelope` 挂 pydantic 自定义序列化,序列化时省略恒为
  null 的可选字段(MCP SDK structured content 路径生效,工具/测试拿到的仍是
  dataclass 实例)。
- **P3 幂等短路**:`job_get` 返回附 `data_hash`(状态指纹),轮询回传未变即
  `{unchanged: true, data_hash, status}` 不重发全量。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` 已同步。回滚:默认 view/fills
上限恢复全量即可(各参数均显式可传),信封序列化不影响 dataclass 消费方。

## 扩展原则(适用于所有阶段)

1. **复用现有 service / repository**,MCP 层不直接裸 SQL
2. **统一信封** `ToolEnvelope`(operation_id / status / data / error /
   provenance / idempotency_key)
3. **审计**:每次工具调用记录 structlog 结构化日志 + 内存副本,
   不记录 API Key / 原始凭证 / 未脱敏思考内容
4. **权限边界**:研究写操作 agent 自主执行(#122);实盘能力
   (下单 / 撤单 / 改持仓 / Kill Switch / 连接 broker / 凭证探测)**永久不注册**
5. **同步更新**:每个 issue 完成时必须同步更新
   - `server.py` 的 `_INSTRUCTIONS`(工具清单)
   - Skill `references/tools.md`(工具契约)
   - Skill `SKILL.md`(工具选择表)

## 回滚方案

MCP 是受控入口,回滚方案为**关闭 MCP 入口**(不启动 server),不影响现有
REST 入口与研究产物 / 审计。

### ✅ #215 研究代码仓库与服务端提交工具(已完成)

L3 路线第一环:外置研究 agent 直接编写策略/因子代码,以受控方式提交、
版本化,并在后续 issue 的沙箱中执行。边界改写:**web 通道仍禁代码,仅
MCP agent 通道开放受控代码提交**;本 issue 只做存储与版本化,**不执行
任何代码**(执行见后续沙箱 issue)。

- 代码仓库:本地 bare git repo(settings `research_code_repo_path`,暂不推
  远端);目录约定一因子/策略一目录 `factors/<name>/{factor.py,
  manifest.toml}`、`strategies/<name>/{strategy.py, manifest.toml}`。
  git 写操作收敛在服务端(`finboard-backtest/research_code/` 的
  `ResearchCodeRepo`),agent 容器文件系统保持只读。
- 静态校验(纵深防御第一层,硬边界在后续沙箱容器):manifest 必填
  (`manifest.entry`)、入口函数签名(factor.compute / strategy.decide)、
  AST import 白名单(pandas/numpy/polars/math/statistics/
  finboard_research_kit)、禁 subprocess/socket/os/sys/eval/exec/文件写模式
  open、文件数与单文件大小上限(settings 可调)、拒二进制。
- MCP 工具 5 个:`finboard_research_code_submit` / `_rollback` /
  `_promote`(需要对应客户端作用域)+ `_list` / `_get`(只读);
  审计照常落
  mcp_audit_events。OpenCode allowlist 已是 `finboard_*: allow` 通配,
  新工具自动放行,无需改权限配置。
- 持久化:`research_code_artifacts` 表(每次 submit 追加 draft/pending 行,
  不替换当前 active;晋级通过后同名旧版本自动 retired;rollback 把历史
  commit 重新登记 draft,git 历史不重写)。
- 回滚方案:迁移 downgrade 删表 + 移除 5 个工具;bare 仓库目录独立于研究
  产物,删除目录即彻底回退。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md 边界段已同步
(AGENTS.md 改写前后对照见 PR 描述)。

### ✅ #216 受限沙箱执行器与因子执行协议(已完成)

L3 沙箱路线第二环:让已提交的因子代码「能跑且跑不坏」。单形态(用户决策
2026-08-28):开发机与生产统一用 **Docker 一次性容器**,不做子进程降级,
本机前置要求 Docker Desktop。纯离线研究域,容器无网络无凭证。

- 执行器:`finboard-backtest/research_sandbox/` —— `ResearchSandboxRunner`
  (一次性容器跑完即焚:`--network none`、`--read-only` 根、`--cap-drop
  ALL` + `no-new-privileges`、非 root uid 65532、`--pids-limit`、CPU/内存
  限额(memory-swap=memory 禁 swap)、整跑墙钟超时 `docker kill`;
  运行期轮询 `docker stats` 采样峰值内存/CPU 归档);`data_mount`(冻结
  发布按 decision_at 物化只读挂载,**PIT 由物理隔离保证** —— 挂载内容即
  决策时点之前的数据,容器内不存在未来数据文件;provider 门控之上再设
  fail-closed 防线:任何数据日期晚于 decision_at 当日即拒绝生成挂载;
  附 `mount_manifest.json` 清单);executor(`kind=research_code_run`,
  #136 白名单扩展,worker 单并发,执行端重放 #215 静态校验)。
- 执行协议 v1(纯截面函数,无状态):`factor.compute(ctx) ->
  FactorResult`,ctx = `finboard_research_kit.FactorContext`(bars /
  daily_metrics / financial_indicators / symbols / decision_at / params 只读
  PIT 视图);输出 `/out/scores.parquet` + `metrics.json`(coverage /
  nan_ratio / 耗时 / kit_version);退出码 0/3/4(成功 / 输出契约 / 运行时)。
- 新包 `finboard-research-kit`(容器侧唯一 FinBoard 代码:协议 + harness
  `python -m finboard_research_kit.harness`);镜像 `docker/research-sandbox/`
  (pinned python + pandas/numpy/polars/pyarrow + kit,非 root 用户),
  **tag 与 kit `__version__` 绑定**(默认 `finboard-research-sandbox:0.2.0`),
  CI 单独 job 构建并冒烟(不推 registry);run 记录镜像 digest。
- 持久化:`research_code_runs` 表(`RCR-` 前缀)持有三向引用 code commit ×
  dataset release × 输出 scores checksum;stdout/stderr/退出码/超时/OOM/
  资源用量/metrics 归档 `<workspace>/<RCR-id>/`;失败分类 static_validation_
  failed / runtime_error / timeout / oom_killed / output_contract_violation /
  sandbox_unavailable。
- MCP 工具 2 个:`finboard_research_code_run`(写,入队;同步预检
  sandbox 开启 / kind=factor / active+passed 产物 / 发布存在且含 bars,秒级失败;
  显式 artifact_id 可为 draft 生成供 screen ResearchRun 使用的快照)
  + `finboard_research_code_run_get`(只读;detail 附 scores 预览与
  error.json);`finboard_job_enqueue` kind 白名单加 `research_code_run`。
- 配置:`research_sandbox_*`(enabled 默认 **false** —— 显式启用,
  需 Docker + 已构建镜像;image/timeout/memory/cpus/pids/user/docker_bin/
  workspace_root)。回滚方案:关 enabled(队列里该 kind 任务即刻
  sandbox_disabled 秒级失败)+ 迁移 downgrade 删表 + 移除 2 个工具与
  kind 白名单项;workspace 归档文件独立于研究产物,删目录即彻底回退。
- E2E(容器加固验收)默认跳过,`FINBOARD_SANDBOX_E2E=1` 显式跑
  (QMT 真机测试同款门控先例):样例因子与内置参照数值一致(容差断言)、
  断网 / 只读挂载 / 超时 / OOM kill / PIT 清单断言。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md 边界段已同步。

### ✅ #218 策略代码执行与回测接入(逐日决策函数,已完成)

L3 沙箱路线第四环:agent 编写的**策略**代码进入回测。用户决策
(2026-08-28):v1 只做逐日决策函数 `decide(ctx) → 目标权重`,不做事件
驱动 on_bar(日内形态需会话式流协议 + 订单意图语义 + 逐 bar 审计,
另行开 issue)。纯离线研究域,不触实盘。

- **协议 v1(kit 0.2.0)**:`StrategyContext` = PIT 数据视图 +
  **当前权重回显**(引擎回显上一决策成交后的实际持仓市值占比)+ 约束
  只读视图(`StrategyConstraints`)+ params;输出 `targets`({symbol:
  权重},和可 < 1 持现金、可空观望)+ 可选 meta。harness `--mode strategy`
  产出 `targets.parquet`。
- **规格**:`strategy_kind=user_code` + `code_artifact {name, commit?}`
  (引用 kind=strategy 的 active 且 `promotion_status=passed` artifact;
  StrategyCodeArtifactRef 只引用不携带代码,web 无代码边界不变);
  feature_graph/signal_rules 允许为空;registry 注册 capability
  (EQUITY,无 web 模板)。
- **执行**:`UserCodeStrategyAdapter` 与 multi_factor 共用
  `build_decision_load_contexts`(决策日推导/universe/价格/协方差同口径);
  每决策日经 `StrategySandboxCaller`(`research_sandbox/strategy_exec.py`,
  与 #216 共用 runner/data_mount/静态校验/失败分类)跑一次性容器
  (`--mode strategy`,挂载清单 v2 含 current_weights +
  strategy_constraints),不落 research_code_runs 行(provenance 由
  research run report 归档)。
- **targets 管线**:权重 → NormalizedSignal(score=权重,池外/缺执行元数据
  丢弃记 warning)→ `PortfolioPipelineAdapter` 新增 `direct_weights`
  分配路径(不重缩放;负权重/超上限由约束投影逐项截断审计;equal_weight
  兜底禁用)—— 复用 #91 全部约束/资金可行性/撮合/账本。
- **门控**:编译期 `compile_strategy_spec(user_code_sources=...)`;
  入队期 `user_code_reference_gate_error`(REST+MCP 共用:active/commit
  一致/沙箱开关/single_shot 缺快照),放行时 active commit 冻结进
  manifest(input_checksum 覆盖代码版本)。
- **report**:`ResearchRunReport.sandbox_provenance` 段(code commit +
  镜像 digest + 逐决策 targets checksum);与 multi_factor 同屏可比。
- 配置:无新增(reuse research_sandbox_*);镜像 tag 升 0.2.0(kit 版本
  三处同步)。回滚 = kit 0.1.0 + 移除 registry/dispatch/gate;无新工具名。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md / README 已同步。

### ✅ #219 研究代码验证门与晋级链路(已完成)

L3 沙箱路线第五环:研究代码必须经过可复核的 screen + #57 OOS 验证，
才能进入正式 composite / simulation whitelist。提交和回滚都只建立
`draft`，不会改变当前正式版本:

```text
submit -> draft(pending) -- screen + #57 OOS --> active(passed)
                       \-- gate failed -------> draft(failed)
active(passed) -- 新版本晋级或显式退役 --> retired
rollback(old commit) -----------------------> draft(pending)
active(passed) -> 正式 composite / simulation whitelist
```

- `finboard_research_code_promote` 同时校验同一 artifact/name/kind/commit
  的 screen 指标与 `validated_oos + final_test_unsealed=true` 实验，并按
  IC、平均换手率、相关性上限 fail-closed；失败证据保留在 draft，旧版本
  回滚也必须重新验证。
- 晋级与沙箱运行归档 code commit、dataset release/checksum、参数/checksum、
  output checksum 四向引用，以及镜像 digest、stdout/stderr、退出码和资源
  用量；报告与 `research_code_run_get` 可据此复核。
- 编译期、入队期和模拟盘创建期均只接受 `active + promotion_status=passed`；
  retired / 未晋级引用返回具名错误。模拟盘继续只写独立 `simulation_*`
  表，不导入 broker，也不自动晋级影子盘或实盘。
- 回滚方案:迁移 downgrade 删除晋级字段，移除 promote 工具及引用门控；不改
  实盘下单、持仓恢复或风控逻辑。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md / README 已同步。

### ✅ #234 screen 用途 draft 产物显式绑定通道(已完成)

L3 沙箱路线收尾:解除「draft 产物拿不到 screen 证据 → 永远无法第一次
promote」的死锁(factor/strategy 双通道)。安全设计不放松消费门,缺的是
一条**显式、可审计的 screen 专用通道**:

- **声明层**:规格新增 `screen_artifact_bindings`(`{kind:
  factor|strategy, name, artifact_id, commit?}`,`StrategyCodeArtifactRef`
  增加可选 `artifact_id`);编译期把绑定名并入**本规格**可引用名单 ——
  仅声明绑定的规格生效,普通规格引用门行为完全不变(retired/未晋级仍
  fail-visible)。
- **实绑层**:入队期(REST `POST /api/research/runs` 与 MCP
  `finboard_run_queue` 共用 `resolve_screen_bindings` /
  `screen_factor_snapshot_gate_error`,对齐 #186/#203 秒级失败风格)按 DB
  逐条校验存在 / 非 retired / kind·name 一致 / commit 一致;factor 通道
  另要求绑定产物的 RCR 快照已进入 `factor_snapshot_ids`(无证据的 screen
  run 完成后 promote 必失败,提前到入队暴露)。
- **冻结层**:strategy 绑定的 commit + artifact_id 冻结进 manifest 的
  `code_artifact`;factor 绑定由快照 `source_run_id → RCR` 追溯承载。
  顺带修复 #218 遗留缺陷:规格未声明 commit 时,冻结改变 payload 后
  manifest checksum 未重算导致入队必败 —— 现按冻结后规格重算。
- **兜底层**:promote 侧 `_screen_evidence` 四向一致性校验
  (name/kind/artifact_id/commit + 快照 source_run_id 追溯)不变,screen
  运行不可挪作他版代码的证据。
- 无新工具名(工具总数 125,`#233` 新增 run)。回滚 = 移除绑定字段与
  门控分支,行为回到 active+passed-only。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md 已同步。

### ✅ #217 沙箱因子接入快照/选股管线与 screen 指标(已完成)

L3 沙箱路线第三环:把 agent 自定义因子变成「可被选股引用的一等公民」,
并给出机器筛选指标,支撑自主因子挖掘闭环(假设→提交→执行→screen→
复合→OOS)。纯离线研究域,不触任何实盘表。

- **落库**:沙箱 run 成功输出过质量门后,有限值观测化为 `FeatureSnapshot`
  写入 `factor_feature_snapshots`(`dataset_release_id` 放宽可空,新
  `source_run_id` 锚定产出 run;`dataset_release_checksum` 承载挂载
  manifest checksum 做数据面 PIT 锚点);`research_code_runs.output_snapshot_id`
  回填引用,run × snapshot 双向可追溯。观测因子名 = `u_<artifact_name>`
  (`u_` 前缀与内置目录隔离,防重名,校验层统一判据)。
- **质量门**:`research_sandbox_max_nan_ratio` / `min_coverage`(默认各
  0.5)—— NaN 比例超上限 / 覆盖率不足 / 输出为空 → 拒绝入库,run
  failed=`quality_gate_failed`,错误信息指明阈值与实际值;结果(含阈值)
  记入 run `metrics.quality_gate`。
- **引用链**:编译期 `compile_strategy_spec(user_factor_sources=...)`
  校验 active 名单(REST validate / MCP validate / publish 共用);
  FeatureGraph 按 `{kind: factor, operator: identity, source: "u_<name>"}`
  引用;入队期 `user_factor_reference_gate_error`(REST+MCP 共用)——
  retired/不存在秒级拒绝,multi_period(decision_schedule)引用用户因子
  秒级拒绝(观测绑定单一 decision_at);沙箱快照按锚定 run 的发布集合
  校验 ⊆ 冻结清单。
- **catalog 混合视图**:`finboard_factor_catalog` 展示 builtin(26)+
  user_defined(标注 artifact commit/status/promotion_status,仅 active+
  passed 可引用;`include_user_defined=false`
  只看内置)。
- **screen 指标**:引用用户因子的 research run,report 携带 `factor_screen`
  段 —— rank_ic / rank_ic_ir(spearman 序列,≥2 期才有 IR)、分层收益
  (5 桶等权 forward return 跨期平均)、换手率(最高值桶成员变化率)、
  与既有因子的相关性矩阵(同截面 builtin 特征 spearman 跨期平均);
  forward 窗口 = 相邻决策时点 PIT close(末期为发布区间末);计算失败
  只记 warning 不阻塞 run(尽力而为)。
- 配置:`research_sandbox_max_nan_ratio` / `research_sandbox_min_coverage`。
  回滚 = 迁移 downgrade(删 2 列 + 恢复非空)+ executor 不落库(质量门
  阈值调 0 即全拒)+ 移除 compiler user_factor_sources 传参;无新工具名,
  工具总数 124（#219 新增晋级工具）。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md 边界段已同步。

### ✅ #218 策略代码执行与回测接入(逐日决策函数,已完成)

L3 沙箱路线第四环:agent 编写的**策略**代码进入回测。用户决策
(2026-08-28):v1 只做逐日决策函数 `decide(ctx) → 目标权重`,不做事件
驱动 on_bar(日内形态需会话式流协议 + 订单意图语义 + 逐 bar 审计,
另行开 issue)。纯离线研究域,不触实盘。

- **协议 v1(kit 0.2.0)**:`StrategyContext` = PIT 数据视图 +
  **当前权重回显**(引擎回显上一决策成交后的实际持仓市值占比)+ 约束
  只读视图(`StrategyConstraints`)+ params;输出 `targets`({symbol:
  权重},和可 < 1 持现金、可空观望)+ 可选 meta。harness `--mode strategy`
  产出 `targets.parquet`。
- **规格**:`strategy_kind=user_code` + `code_artifact {name, commit?}`
  (StrategyCodeArtifactRef;只引用不携带代码,web 无代码边界不变);
  feature_graph/signal_rules 允许为空;registry 注册 capability
  (EQUITY,无 web 模板)。
- **执行**:`UserCodeStrategyAdapter` 与 multi_factor 共用
  `build_decision_load_contexts`(决策日推导/universe/价格/协方差同口径);
  每决策日经 `StrategySandboxCaller`(`research_sandbox/strategy_exec.py`,
  与 #216 共用 runner/data_mount/静态校验/失败分类)跑一次性容器
  (`--mode strategy`,挂载清单 v2 含 current_weights +
  strategy_constraints),不落 research_code_runs 行(provenance 由
  research run report 归档)。
- **targets 管线**:权重 → NormalizedSignal(score=权重,池外/缺执行元数据
  丢弃记 warning)→ `PortfolioPipelineAdapter` 新增 `direct_weights`
  分配路径(不重缩放;负权重/超上限由约束投影逐项截断审计;equal_weight
  兜底禁用)—— 复用 #91 全部约束/资金可行性/撮合/账本。
- **门控**:编译期 `compile_strategy_spec(user_code_sources=...)`;
  入队期 `user_code_reference_gate_error`(REST+MCP 共用:active/commit
  一致/沙箱开关/single_shot 缺快照),放行时 active commit 冻结进
  manifest(input_checksum 覆盖代码版本)。
- **report**:`ResearchRunReport.sandbox_provenance` 段(code commit +
  镜像 digest + 逐决策 targets checksum);与 multi_factor 同屏可比。
- 配置:无新增(reuse research_sandbox_*);镜像 tag 升 0.2.0(kit 版本
  三处同步)。回滚 = kit 0.1.0 + 移除 registry/dispatch/gate;无新工具名。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` / AGENTS.md / README 已同步。

## 研究收束与解释（#499/#500）

已实现topic_read/write、memory_page、source_check、strategy_explain、decision_explain：稳定课题ID与版本目标，追加轮次与纠正，分页摘录，冻结规则与有界单标的决策证据。只研究元数据和读侧，不新增晋级或实盘能力。

课题组织与旧证据归档：entry_type=evidence+精确source_refs关联原run/记忆/实验，不改写原产物，可跨课题引用；entries分页作为当前逻辑目录，尚无聚合/反向归属API。完整MCP操作示例见docs/research/topic-organization.md与Skill；记忆UI共用Markdown阅读区、北京时间和按需证据核查。

## 研究验证与复核（#501–#505）

新增run_diagnostics/run_compare/decision_projection/research_stress，REST与MCP同源；SQL加载前护栏覆盖单决策detail和导出。正式验证kind=research_spec冻结已发布multi_factor基线，复用候选/排名/组合/风险/撮合/账本与逐操作store；预热不计绩效，覆盖/成交尾段预检，已用最终窗口拒绝，揭盲执行前持久化，子run逐阶段传递worker进度/取消。
新研究运行可显式冻结 `parameters.covariance_policy_version` 为 `lazy_effective_v2` 或 `lazy_effective_v3`。两版按目标覆盖决定是否计算首次协方差并审计生效矩阵。v3 使用二进制矩阵摘要和带舍入误差界的正定验证，边界矩阵继续用 CPU 谱分解。缺省和历史重放沿用原版本。

压力plan/get/queue分离，成本/滑点/资金真实子运行；explicit_overrides_v1启用研究费率覆盖优先，保留免税资产和旧manifest回放。registry支持真实覆盖，新自动压力显式stress_schema=executed_v1；UI区分执行/失败/不支持/历史未知。2Bar延迟、订单簿冲击、参数邻域和正式规格非空参数网格仍unsupported，不为兼容放松门。
操作规程与外置模型fixture评测见docs/research/verification-playbook.md；同规格窗口契约见docs/research/formal-validation-contract.md。#505只产出有限研究证据与负/不足结论，不开启模拟/影子/实盘。

### #624 桌面 Alpha.9 研究工具热修复

- 新运行预检核对生效基准与声明的范围，并用同一冻结行情构建报告基准曲线。
- 范围预览标记发布覆盖是否已检查，分别返回名册缺失和发布缺口。补数预检公开已有的 Tushare 有界未复权支持。原始财务三表按报告期披露覆盖，单列含修订的观测行数。
- 报告详情与导出用同一快照、相同过滤条件估算和加载。多期任务返回独立的期数和阶段字段，累计进度在成功收口时到达总量。
- 新增只读 `finboard_run_daily_ledger`。按交易日闭区间分页读取冻结权益、现金、公司行动应收及事件，附结果校验和。权限为 `research.read`，每页最多 200 行和 256 KiB。

### #639 决策与执行复盘

- `finboard_run_list(compact=true)` 直接从数据库取运行选择器字段，避免加载一批运行的完整权益曲线。
- `finboard_run_day` 以 `research.read` 读取观察日账本、最近决策和有界阶段投影，附复盘链接。与 `finboard_decision_explain` 按决策 ID 衔接。
- 探索回测以 `fifo_symbol_net_v2` 标记按标的扣费后的胜率，同时输出样本分子与分母，旧口径退出胜率排名。

### ✅ #509 全局数据目录

5 个只读工具,把数据目录服务(REST `/api/data/catalog` 同源)暴露给外置
agent,补上「数据在哪、覆盖如何、谁在引用」的入口:

- `finboard_data_catalog_list` —— 数据集目录列表(可按 dataset/status/q 过滤,
  `{items, total, limit, offset, generated_at}`;limit 1..500)
- `finboard_data_catalog_get` —— 单数据集详情(entry + fields/unit_notes/
  pit_rule/calendar_market/adjustment/publishable + releases/batches/failures)
- `finboard_data_coverage_get` —— 覆盖报告(denominator/coverage_pct/
  expected_sessions/missing_sessions/symbols_with_gaps + 有界
  missing_preview/warnings;limit 1..500)
- `finboard_dataset_release_instruments` —— 发布逐标的覆盖分页
  (ready/missing_only/market/instrument_type/q;limit 1..500)
- `finboard_dataset_release_references` —— 引用该发布的课题/运行/策略反查
  (`{kind, ref_id, status, created_at, deep_link}`;limit 1..500)

复用 `DataCatalogService` / `CatalogRepository`(目录只做 DB 列投影 + 有界
缓存扫描,不加载发布 manifest)。**只读**:不触发 dataset_sync、不发布数据集、
不改任何表;`release_not_found` → `not_found`,其余 `CatalogError` → `conflict`。
回滚:移除 `register_data_catalog_tools(mcp)` 调用 + `data_catalog.py` 即可。

### #642 查股与冻结样例

`finboard_symbol_review` 查找标的或在指定决策时点核对行情与可见指标。
`finboard_dataset_sample` 只读单标的真实样例及字段字典。两者均需 `research.read`，
返回可跳转的 Web 相对链接，详见[标的复盘](../../docs/research/symbol-review.md)。

`_INSTRUCTIONS` / Skill `SKILL.md` + `tools.md` 已同步(工具总数 138 → 143)。

### ✅ #519 通用研究 Skill 与外部 Harness 接入

研究 Agent 从「OpenCode 专用」改为「任意外部 Harness + 按客户端凭据」。**无新增 /
变更工具**,`TOOL_SCOPES` 与注册表不变;变的是接入契约与文档。

- **通用 Skill**:`.agents/skills/finboard-research/`(SKILL.md + references ×5 +
  presets ×3)。去 OpenCode 化:无产品名绑定、无 `/workspace` 容器绝对路径、无
  `permission:` frontmatter 假设;工具名统一真实注册名 `finboard_*`(审计事件名
  `finboard.*` 单独说明)。旧目录 `.agents/skills/finboard-opencode-research/`
  只留弃用 shim + 迁移映射表(references 副本已删除,避免双份漂移),#520 删除。
- **预设**:`presets/{read-only,research-write,data-operator}.md` 对应
  `readonly` / `topic-writer` / `data-operator`,含 Codex / 外部 OpenCode 的可粘贴
  配置与「只读预设不得发起运行」告示;DeepSeek Harness 与 ZCode 标**待验**
  (原因写在文档里,不编造配置片段)。
- **接入文档**:`docs/agent-integration.md`(逐客户端安装 / 配置 / 作用域 /
  `RT-` 深链交接 / 续等 `BJ-` / 引用 `RR-` / 排障 / 网络边界 / 日志可用性 +
  已验与待验表)。
- **真实客户端验收**:Codex CLI 0.163.0 与外部 OpenCode 2.0.32 各自完成
  「读 `view=context` → 追加轮次」,readonly 客户端写回执为
  `status=denied` / `permission_denied`;证据在
  `docs/research/rounds/2026-11-10-skill-519/`(命令、事件流、服务端审计日志,
  token 已脱敏)。
- **CI**:`tests/fixtures/mcp_protocol/`(信封 JSON Schema + 6 个入口工具的入参
  schema 快照)+ `tests/unit/test_mcp_protocol_fixtures.py`;
  `tests/unit/test_mcp_server_contract.py::TestPermissionMatrixRegression` 按
  `TOOL_SCOPES` 全量回归「只读客户端不得调用写工具 / 未登记工具 fail-closed」。
- **同步**:`_INSTRUCTIONS`(去总数、加「会话交接」段)、`README.md`、
  `docs/dev-guide.md`、`AGENTS.md`(能力同步规范 + 外部 Harness 接入 + agent 定义
  权威边界)、`docs/mcp-client-auth.md`、`docs/research/README.md`。
- 回滚:整体 revert 本 issue 的提交即可(纯文档 + 测试 + Skill,无迁移、无工具
  变更);若要单独回退 Skill 名,把 `.agents/skills/finboard-research/` 改名回旧名
  并恢复旧 references。

### ✅ #520 退役内置 OpenCode 托管与 iframe

研究 Agent 接入收敛为**外部 Harness**;内置 `opencode web` 容器托管、iframe
工作台、`/api/opencode` 网关与 provider 模型同步删除。**无新增 / 变更 MCP 工具**,
`TOOL_SCOPES` 与注册表不变。

- **删除**:`packages/finboard-opencode`、`docker/opencode-agent/`、CI
  `opencode-agent-image` job、`opencode_*` settings、Makefile `opencode-*` 目标与
  镜像变量、`web/src/lib/opencode*.ts` + `ResearchWorkbench` 页面/测试、旧 Skill
  名 shim `.agents/skills/finboard-opencode-research/`。
- **保留**:`docker/research-sandbox/`(研究代码执行安全边界)+ CI `sandbox-image`
  job;`mcp-serve*` / `mcp-client-*`(#517 独立入口)不变。
### 冻结发布包（#559）

`finboard_data_bundle_export` 需 `data.write`，返回专用目录文件的标识、checksum 和大小。`finboard_data_bundle_status` 对 `research.read` 开放脱敏索引及相关作业进度。导入由 CLI 或 Web 确认提交。

### 研究沙箱驱动（#597）

研究代码工具继续使用同一套作用域、静态校验、PIT 输入与产物契约。Windows 原生研究
版通过 AppContainer 和 Job Object 执行一次性沙箱。开发和服务端可继续使用 Docker。
Linux 与 macOS 的原生驱动由 #561 验收。驱动不可用时报告 `sandbox_unavailable`。


### 首发接入（#611/#614）

HTTP MCP 采用可撤销的按客户端 Bearer 凭据。stdio 默认只授予 `research.read`，各工具经 `run_tool` 按 `TOOL_SCOPES` 授权。Windows 桌面管理台配置客户端。Web 课题详情可复制交接指令，服务端可通过 CLI 管理凭据。


## 研究桌面热修评审 0.2.1alpha

官方 Codex 桥由随附 Skill 提供公共流程。连接诊断分开报告可达性、授权、运行时和目录指纹。研究作业 detail 保留尝试历史和最近账本锚。持仓排名缓冲与历史印花税按清单显式启用。差异维度由工具 schema 公布。 [热修档案](../../docs/research/research-desktop-hotfix-0.2.1alpha.md)

### #630 原价开盘与行业趋势

研究运行预检冻结开盘与续单交易日。策略注册表登记 `industry_trend_v1`，发布和数据目录支持行业成员，数据同步接受单季合并报表及行业区间。日频全收益支持上一收盘股票敞口基准。 [原价开盘研究](../../docs/research/industry-trend-raw-open.md)
