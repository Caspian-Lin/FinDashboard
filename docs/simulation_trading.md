# 持久化模拟交易环境

本文描述持久化模拟盘和双 ETF 前瞻撮合。它用于把已发布、已完成机器验证的无代码策略放入
历史行情回放或只读行情环境，持续验证订单、成交、持仓和盈亏。晋级评估只写模拟会话。

## Web 会话概览

「模拟盘」先显示模拟账户、会话状态、行情回放进度和最近一条模拟决策。行情回放进度使用已处理行情时钟；等待启动、暂停和等待首条行情在概览显示。用 `/research/simulation?session=SIM-S-…` 可定位指定会话，打开详情复核持仓、订单、成交、风险拒绝原因、账本、审计和报告。研究版保留这一地址并显示部署能力提示。

「研究报告」的模拟会话来源仅展示停止或归档的会话。`/research/reports?session=SIM-S-…` 可直接打开报告，内有原会话深链。模拟提交沿用已发布版本和已完成研究运行的既有门控。

## 架构与硬隔离

固定链路如下：

```text
已发布 ResearchStrategySpec + completed ResearchRun
→ 正式 runner 的结构化目标仓位（含 signal trace）
→ SimulationRisk
→ SimulationOrderManager
→ next-bar matcher
→ SimulationFill
→ SimulationPosition / SimulationAccount / SimulationLedger
```

隔离不依赖前端标签：

| 边界 | 模拟域 | 实盘域 |
|---|---|---|
| ID | `SIM-A/S/O/F/L/X-*` | 既有账户、订单、成交 ID |
| 表 | `simulation_*` | `accounts/orders/fills/positions/audit_logs` |
| 路由 | `/api/simulation/*`、`/ws/simulation/*` | 既有交易路由、`/ws/events` |
| 行情 | 调用方推送的历史/只读 Bar | Broker MarketData Adapter |
| 执行 | 包内纯撮合函数 | Broker Adapter / Broker API |
| 恢复 | 模拟预占、事件和账本恢复 | 券商查询与实盘 RecoveryEngine |

`finboard-simulation` 不依赖 `finboard-broker`、QMT/CTP、实盘
`OrderManager`、`PositionManager` 或 `RiskManager`。模拟 API 没有直接创建订单
端点，也没有 Broker 类型、账户凭证、模块路径或 Python 字段。它只接受目标仓位；
订单 ID 由后端生成，持仓由模拟成交和生效的公司行为更新。

模拟域只读查询已发布的 `ResearchStrategySpec`、completed `ResearchRun` 及其
signal artifact。创建会话时，策略 checksum、策略 ID 和数据发布 ID 必须与
ResearchRun 冻结清单完全一致。每个决策还必须引用该 run 中真实存在的
`decision_id + signal trace`，不能用自然语言声明“已经验证”。

## 账户与会话状态

一个活动模拟账户最多有一个 `created/running/paused` 会话。

```text
created ── start ──> running <── resume ── paused
   │                    │                    │
   └──────── stop <─────┴────────────────────┘
                         │
                      stopped ── archive ──> archived
```

- `running` 才接收策略决策和行情。
- `paused` 不撮合新行情，但允许撤销活动订单；恢复后仍使用持久化时钟。
- `stop` 取消全部活动订单并释放现金/持仓预占。
- `archive` 同时把账户设为只读。
- `reset` 只允许从 stopped/archived 发起，始终创建新账户和新会话；旧订单、成交、
  账本和审计不会被清空或覆盖。

## 行情模式与市场时钟

`source_mode` 是必填且不可变的：

- `historical_replay`：由冻结历史发布按时间顺序推送 Bar。
- `readonly_market`：由延迟或实时只读行情源推送 Bar，不解析任何交易凭证。

每个事件包含调用方稳定的 `source_event_id` 和内容 checksum。同 ID 同内容重放返回
`duplicate=true`，不重复成交或记账；同 ID 不同内容失败关闭。事件时间不得早于会话
当前时钟。时钟保存 `current_at/trade_date/speed/last_source_event_id`，暂停、恢复、
倍速和每次推进均可通过会话与审计查询。

`clock_speed` 是回放编排器的节奏契约，撮合结果只由事件顺序和冻结配置决定，不读取
墙上时钟。行情断流不会生成虚构 Bar 或成交；操作者可暂停会话，恢复数据后继续。

### 前瞻会话

1. 创建会话时传 `source_mode=readonly_market`、`forward_decisions=true`，绑定已发布
   固定双 ETF 策略版本、完成的月末验证运行及其未复权数据发布。等权策略以
   `513100.SH` 和 `518880.SH` 为标的。50 万元模拟账户需要显式设置可容纳每条腿的
   `max_order_value` 和 `max_symbol_position_value`。
2. 启动会话。行情导入方按可用时间顺序向
   `POST /api/simulation/sessions/{id}/market-events` 推送事件。日历需要覆盖当前交易月
   和下一开市日。启用成交额容量时预先送入两只 ETF 最近 20 个交易日的原价收盘与
   当日成交额，金额单位为人民币元。
3. 月末两个收盘证据可用后，调用 `POST /api/simulation/sessions/{id}/forward-decisions`
   或 `finboard_sim_decision_forward`。传 `actor`，可附 `trade_date` 以便重试。
   服务端读取冻结策略和盘内收盘证据，生成目标、追溯标识和模拟订单。以另一份
   已完成研究运行作为信号来源时则成对传 `source_run_id`、`source_decision_id`。
4. 次一交易日投送盘初开市证据。盘初停牌会留下等待记录，撮合只使用当时可见的
   数量；补投时重复使用原事件 ID。数据连接与定时触发由行情导入方提供。

前瞻决策报告保存日历日期、版本、价格事件及校验和。报告中的 `market_close` 账本行
记录收盘后的当时权益。多标的每日以 `sequence` 最大的收盘记录复核收盘权益。
`iopv` 与 `iopv_available_at` 同时提供，按场内价格除以参考净值再减一计算
`premium_fraction`，保留 12 位小数。缺失记录为 `iopv_status=missing`。前瞻双 ETF
的 `market_close` 账本同时记录收盘持仓数量 `position_quantity`。

v2 ETF 的成交账本行用触发该笔成交的同一行情事件记录 IOPV 和发布时间，并以
实际模拟成交价计算折溢价。成交证据包括 `source_event_id`、`trade_date`、
买卖方向 `side` 和 `signed_quantity`。买入数量为正，卖出数量为负。

固定双 ETF 的 `report.fixed_etf_observation` 记录三个月观察进度、每月末权益、净收益、
日终回撤、佣金税费及订单终止原因。每月检查沪市交易日历、前月末两腿收盘和当月
逐日收盘持仓。纳指 ETF 的溢价金额为期末持有的价格与 IOPV 价差减去期初的对应价差，
再减去月内成交带来的价差变动。计算使用各自份额数量，把已支付的全佣记在费用项。
归因占期初账户权益的比例写入 `nasdaq_premium_return`。缺少对应的 IOPV 或成交时点
证据时，归因为空并列出缺失日期。市场数据方应保证交易日历覆盖到当月末。

### v2 行情事件

`schema_version=v2` 也可用于历史回放。旧会话继续接收原 OHLCV 格式。
新行情提供带时区的 `timestamp` 和 `available_at` 及 `trade_date`，期货夜盘
按交易所的显式交易日归属。日线周期传 `1d`。

| `phase` | 用途 | 专用字段 |
|---|---|---|
| `open` | 执行开盘委托 | `tradable`、`observable_volume` |
| `continuous` | 连续交易时点快照 | `tradable`、`observable_volume` |
| `close` | 收盘估值及后续成交额容量 | 日线 `close`、人民币 `amount` |
| `settlement` | 期货逐日结算 | `contract_id`、正式 `settlement_price` |

期货 v2 会话的验证运行须冻结 `futures_execution_daily` 发布和具体合约。服务端
从日记录读取时段、涨跌停、保证金、乘数和开仓、平仓、平今两种费用成分（按比
例与按每手）。正式结算事件必须在结算证据可见后投送。遇到交割或最后交易日仍有
持仓时暂停模拟会话，供操作者复核。

### 期货研究历史回放

1. 启动 `historical_replay` v2 会话，绑定已完成的 `futures_tsmom` 研究运行和
   该运行使用的未复权日线 bars 主发布。回放空头时给对应模拟账户配置
   `allow_short=true`，并按试验资金设置委托和单合约敞口限额。
2. 从绑定运行的 `rebalance_plan` 阶段取得当天的 `decision_id` 和带时区的
   `decision_at`。按可用时间投送当天的收盘和正式结算，直到会话
   `clock.current_at` 到达该工件的 `decision_at`。需要调仓的合约均须提供同日
   收盘价或正式结算价。这一步在投送下一交易日的夜盘或日盘之前完成。
3. 调用 `POST /api/simulation/sessions/{id}/forward-decisions`，或用 MCP 工具
   `finboard_sim_decision_forward`。提供 `actor`、绑定的 `source_run_id` 和
   当天的 `source_decision_id`。收到目标和订单后继续按时点投送下一交易日行情。
   同一来源决策可以重试，回执返回既有决策及订单。

回执留存冻结清单、两份数据发布、正式信号、风控后目标、调仓计划的校验和，
以及各合约采信的价格事件。模拟目标沿用计划中的合约、多空方向和绝对整数手。
空计划留下当天证据，持仓与未成交订单继续由模拟撮合管理。成交数量取决于
回放行情可见量、模拟账户的风控限额和当时仓位。

### ETF 公司行为

使用 `POST /api/simulation/sessions/{id}/corporate-actions` 或
`finboard_sim_corporate_action` 投递数据方核实的公告。三类事件都记录来源、公告 ID、
交易日和实际可用时点。现金登记 `cash_record` 保存该 ETF 收盘后的权益数量；
实际到账 `cash_payment` 使用同一公告 ID、来源和 `net_cash_per_unit`，权益登记
后卖出的份额仍计入到账。拆分 `split` 使用每份旧份额对应的 `split_ratio`，
在生效日首条行情前生效，同时撤销旧份额口径的未成交订单。若拆分会产生部分
份额，需补齐数据方的现金补偿规则后另行验收。

## 撮合、资产和会计假设

所有产品模拟订单强制 next-bar，支持 `next_bar_open/close/vwap_proxy`、市价/限价、
GFD/IOC/FOK、部分成交、最大成交量参与率、最小手数、滑点、跳空、停牌和涨跌停。
撮合使用创建订单时持久化的资产规则快照；未知或市场/资产类型不匹配的规则失败关闭。

当前白名单：

- A 股股票：100 股手数、T+1、卖出印花税、佣金和涨跌停。
- 权益、跨境、商品、债券、货币 ETF：使用各自手数、T+N、费用和涨跌停规则。
- 可转债：使用独立手数、费用与价格限制。
- 期货：整数手、合约乘数、双向开平、手续费、保证金和逐日盯市。

现金类买单先预占“参考金额 + 市价缓冲 + 费用”，卖单先预占可用持仓。未成交或撤单
释放剩余预占。期货按合约乘数和保证金率预占，结算价变化产生变动盈亏并重新计算
保证金；资金不足触发 `margin_call` 审计并暂停会话。

期货不做静默连续合约切换。每个期货 Bar 必须提供与 symbol 一致的具体
`contract_id`。换月由正式策略决策明确把旧合约目标降为 0、把新合约目标升至所需
手数，两腿分别经过风控、撮合、费用、保证金和审计。v2 同一决策下同交易所、同品种
的新腿，在旧腿全部成交后使用新的盘中行情撮合。提前到达的行情记 `roll_waiting_for_close`，
平仓完成前形成的迟到行情记 `roll_observation_before_close`。重放同一事件只返回幂等结果。
旧腿终止时仍有未成交量，新腿随即撤销，审计保存旧腿订单、状态和成交量。行情供应须
覆盖两个具体合约。

提交阶段按现有持仓、敞口和预占资金评估换月。新腿若在旧腿释放保证金或敞口前触及
风险上限，会在提交阶段被拒绝。

固定双 ETF 前瞻配置默认使用 20 个完整交易日成交额中位数的 1%，最多尝试 5 个
交易日、每边 5 bp 且最低滑点半个报价单位。压力对照可传
`matching.max_prior_turnover_share=0.0025` 和 `matching.slippage_bps=20`。
ETF 佣金按同一订单累计成交额和最低佣金计算，四舍五入至分，只追加费用差额。
`matching.etf_commission_rate` 和 `matching.etf_commission_min` 成对覆盖费表。
可填 `matching.etf_exchange_fee_rate` 估算全佣内含的经手费。`fee_breakdown` 保存
该委托截至本笔的全佣、经手费及剩余佣金，三项均按分记录，状态为
`configured_estimate`。现金沿用全佣增量扣款。缺费率时账本记录
`missing_exchange_fee_rate`。实际规费分项由券商费表复核。启用 `matching.defer_sale_proceeds` 后卖款
当日计入现金与权益，下一交易日才进入可买资金。

会计恒等式为：

```text
equity = cash + frozen_cash + margin_used + cash_asset_market_value + futures_unrealized_pnl
```

持仓增加/减少、已实现盈亏、费用和税只发生在 `SimulationFill` 处理中。账本是追加
写入的快照；WebSocket 仅用于低延迟通知，数据库才是恢复和审计真值。

## 风控与故障恢复

模拟下单前检查包括：

- 活动订单数、单笔名义金额和单标的目标金额；
- 当前持仓加全部未成交开仓订单后的组合总敞口；
- 可用现金、T+N 可用数量和重复预占；
- 期货空头开关与保证金使用率。

同一会话行使用 PostgreSQL 行锁串行化决策和行情处理，订单 intent key、决策 ID、
行情事件 ID 和 fill event key 均有唯一约束。一次行情推进中的订单、成交、持仓、
现金、账本和审计处于同一数据库事务；持久化失败时调用方必须回滚，不能保留半笔
成交。

应用启动时只扫描活动模拟会话：

1. 从活动订单重算冻结现金和冻结持仓；
2. 若预占超过资金或持仓，失败关闭并暂停会话；
3. 把崩溃时遗留的 `processing` 行情标为可重试的 `failed`；
4. 从持仓重算保证金和权益；
5. 增加 `recovery_count` 并写入独立模拟审计。

恢复过程不查询 Broker，也不会重发模拟订单。相同失败事件必须以原 ID 和原 checksum
重放，成功后才变为 processed。

## REST 与 WebSocket

主要 REST 契约：

| 方法 | 路径 | 作用 |
|---|---|---|
| POST/GET | `/api/simulation/accounts` | 创建/列出模拟账户 |
| GET | `/api/simulation/accounts/{account_id}` | 查询账户资金和权益 |
| POST/GET | `/api/simulation/sessions` | 创建/列出会话 |
| GET | `/api/simulation/sessions/{session_id}` | 查询配置、时钟和状态 |
| POST | `.../{session_id}/start|pause|stop|archive|reset` | 状态迁移 |
| POST/GET | `.../{session_id}/decisions` | runner 提交目标/查询决策血缘 |
| POST | `.../{session_id}/forward-decisions` | 从固定双 ETF 月末收盘或冻结研究运行生成决策 |
| POST | `.../{session_id}/market-events` | 幂等推进一条 Bar |
| POST | `.../{session_id}/corporate-actions` | 提交 ETF 权益登记、分红到账或拆分 |
| GET | `.../{session_id}/orders|fills|positions|ledger|audit` | 查询完整生命周期 |
| POST | `.../{session_id}/orders/{order_id}/cancel` | 撤销活动模拟订单 |
| GET | `.../{session_id}/report` | 与 ResearchRun 结果比较偏差 |
| POST | `.../{session_id}/evaluate` | 记录模拟晋级评估，不触发其它环境 |

`/ws/simulation/{SIM-S-id}` 发送 `session_created/session_transition/
strategy_decision/market_event_processed/order_cancelled/promotion_evaluated`
等通知。断线后应通过 REST 和审计补查，不能把 WebSocket 当成事件真值。

当前应用没有面向公网的身份认证；模拟 runner 端点是本地模块化单体的内部契约，
不应直接暴露到公网。即使调用该端点，结构化 schema 和后端隔离仍保证它不能创建
实盘订单或读取 QMT 配置。

## 操作步骤

1. 执行 `uv run alembic upgrade head`。
2. 发布无代码策略，并完成绑定同一数据发布的 `ResearchRun`。
3. 创建 10–50 万元模拟账户和会话。
4. 启动会话，先推送当前 Bar 建立可审计参考价。
5. 正式 runner 提交带 ResearchRun decision/signal trace 的目标仓位。
6. 继续按序推送 Bar，查询订单、成交、持仓、账本和审计。
7. 必要时暂停/恢复；结束后 stop 并调用 evaluate。
8. report 只用于偏差和执行质量分析。`eligible` 不是实盘许可。

测试命令：

```bash
uv run pytest tests/unit/simulation -v
uv run pytest tests/integration/test_persistent_simulation.py -v
```

## 与 `phase1_doc.md` §3.4 的映射

§3.4 的账户查询、创建/查询订单、撤单、部分/全部成交、持仓变化、重启恢复和审计，
均可在 simulation 命名空间验证。连接交易前置、券商委托查询与券商持仓核对不适用：
模拟域明确禁止 Broker 连接，其真值是 PostgreSQL 模拟账本。任何影子盘、小资金
实盘晋级必须另开 issue 并由用户确认。
