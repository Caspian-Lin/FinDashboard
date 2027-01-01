# FinDashboard MCP 工具契约(详细)

Docker 研究版沿用下列工具与授权。安装器默认选择 `readonly`，需要写课题或启动研究时明确选择
`topic-writer`。`synthetic-starter-v1` 是离线合成行情发布，引用其运行结果时须标注合成来源。

桌面和 Web 的 `/research/starter` 展示只读参考报告。阅读不产生 RT、BJ 或 RR，
也不触发导入。复现流程见 `docs/research/starter-exercise.md`。接手之前先用
`finboard_topic_run_list` 和 `finboard_topic_run_get` 回读原课题的运行，等待原任务，
不要因连接中断重启研究。仅在明确准备新研究时按下文执行 `finboard_data_scope_preview`
和原有预检，再经 `finboard_topic_run_start` 显式提交。个人研究不沿用练习的目标、
基准、数据或策略。页面组合现有能力，没有新增执行工具或放宽授权。

复盘指定的两份历史报告时，分别用 `finboard_topic_run_get` 确认同一课题中的原运行、目标版本与完成状态，再用 `finboard_run_get` 读取各自归档并核对校验和。缺失或版本不符须说明限制。不要替换为最新运行，不因对照自动启动、重放或追加轮次。

独立研究可查阅 `docs/research/study-questions.md` 的标准。请核实该来源适用于用户的问题。网页的目标、策略和预检步骤沿用已有接口。任务断线后先查原 BJ 和 RR，`retry_waiting` 仍在自动恢复。已揭盲的最终窗口不得重开。正式结论只采用对应实验的 `oos_outcome`，不要根据任务完成状态推断假设获得支持。

本文件列出研究 Agent(外部 Harness)可用的全部 MCP 工具,**工具名一律写真实
注册名 `finboard_<family>_<operation>`**;家族标题里的 `finboard_<family>_*`
只是分组。审计文档里的 `finboard.research.*` 是审计事件名,与工具名不是一回事,
不要拿审计名去调工具。
所有工具返回统一信封 `ToolEnvelope`:
`operation_id` / `status`(ok|denied|error) / `data` /
`error` / `provenance` / `idempotency_key`。

工具清单以运行时注册表为准(与 `finboard_mcp.scopes.TOOL_SCOPES` 的键集合相等;
当前注册工具见 `TOOL_SCOPES`)。所有工具遵守权限边界:研究写操作由持有
对应作用域的客户端自主执行,不触及实盘 broker / 账户 / 订单 / 持仓 / Kill Switch。

## 五千元单持仓排序 (#647)

### finboard_opportunity_single

**先分清账户起点**。同一窗口同时读 D 的 `comparison.windows` 和 `comparison.flat_start.windows`。前者延续原账本，后者从该段起始收盘以原本金空仓起步，最早下一交易日开盘买入。`continuous_opening` 和 `continuous_holding` 说明老账户当日的市值和持股。`equal_opening` 表示拿到同等市值的纯现金另起，未假设能卖出老持仓。新账户窗口中的 `capital_options` 只对比本段五档空仓起步。两种起点的价格指数、现金与日历相同，仓位指数各自计算。查近期可执行性应优先列出空仓起步、费用、回撤、未平仓和现金差额。各段不可复利拼接。

**按段查交易**。传 `study=carry, budget=50000, flat_interval=12m`，也可用下方任一已有区间键。该模式只返回空仓起步的逐笔记录与对照，按选股日倒序分页，保留未成交与未退出。结果 `basis=flat`，`flat` 为本段重算，`continuous` 为同期连续账户。保持 `starts_sha256` 和 `budget` 不变，续传 `next_offset`，`limit` 为 1–10。不得同时传 `day`，不得用于其他方案。连续账户不传 `flat_interval`。两种记录不能按行号拼接。打开返回的 `link` 恢复该起点与区间。

**先核对时段和本金**。D 的 `budget` 可传 5000（接口默认）、10000、50000、100000 或 200000，其他方案省略。网页首次访问以 5 万元示例打开，已有指定方案和日期的旧链接沿用原档。`comparison.capital_options` 提供五档的首选次数、成交、未投入现金、最低佣金触发次数和双倍成本。各档独立滚动，不能按最终收益挑选最优资金。

**仓位影响**。保留 `indices` 全额持有指数对照。另读 `exposure.mean_weight`（上个收盘日股票市值占比的日均值）、`exposure.indices`（上一收盘权重乘以当日对应价格指数收益，现金零息，逐日复合）。低频账户可长时间空仓。现金红利应收从股票市值中扣除，不模拟指数交易成本。开盘交易与收盘折算有时差，不能从差额直接推断选股能力。

**同期比较**。D、O 读 `comparison.windows`，低频研究读各 `records[].comparison.windows`。键为 `12m`、`prior_12m`、`3m`、`6m`、`all` 和四位年份。时间以 `anchor`、`end` 两个收盘日为准，近期相对冻结末日。先报 `net`、`drawdown`、`met/closed`，再与 `indices["000300.SH"]`、`cash.demand`、`cash.treasury` 同期比较。差额以百分点表达，价格指数未计分红。参照按中行活期与上月末财政部 3 个月国债曲线估算，实际天数、365 日基数、逐日复利。无覆盖返回空值。保持原账户空仓收益和夏普口径。同期连续账本与 2024 年另起本金的 `recent` 不可拼接。

**滚动比较与达标**。同一 `windows` 下的 `rolling_YYYY-MM` 以末 12 个观察月最后可见估值日为终点，各回看一年。相邻窗口重叠，不得解释为独立胜率。`met` 按含费投入、`met_on_cash` 按各笔买入前全部现金计算净达标，分母均为 `closed`。低频研究有单笔 5 万元上限，闲置资金仍计入全部现金。`execution.minimum_premium` 是同样成交额按 5 元最低佣金比单按万三多付的金额，合计后取整到分，未计复利。

**决策时点**。`day` 只筛选决定行，`comparison`、`outcomes` 和执行结果为事后证据。`trades[].prior`、`watch.prior` 仅统计该日收盘已平仓的旧交易。分别读 `recent`（近 365 天的退出）和 `same_symbol`（同股票此前退出），连同观测数、净达标和最差净收益一起陈述。不得用当笔后续表现或全期结论替代当时可见证据。

**5 万元低频单持仓** 用 `{"study":"selective","limit":2}` 对照 B 和 A。以 `next_offset` 续页，不传 day。[四轮比较及逐笔账本](https://github.com/Caspian-Lin/FinDashboard/blob/dev/docs/research/rounds/2026-12-18-selective/report.md)是反复使用同一历史的探索，`verified=false`。从 `records` 读每组 `sessions`。B、A、B1 均为 60 日，H 为 120 日。金额上限为现金与 5 万元的较小者，按 100 股整手。费用同下文 20% 研究。

- 以 `account.completed` 为分母区分净盈利、盘中触及、收盘确认、净赚至少 20% 和净赚 1 万元。列平仓数、跳空等未买入数、年化、夏普、最大回撤和 `underwater.sessions_since_high`，无成交时胜率无定义。不能用 `original_trades` 里保留的交易替代连续账户，也不把 `overlap` 的重叠日期当独立样本。
- 低频例子用 `{"study":"selective","offset":20,"limit":1}`，核对 `id=B1`。看 `subset_diagnostic.decisions` 的等待天数、股数、目标和退出。必须并列 `recent` 重新起算和 `double_cost`，说明集中在哪些年份。`subset_diagnostic.fraction` 是组合占比。多方案比较和小样本都限制了结论，不得把命中率、打分或 `last` 写成未来把握或实盘买点。

**20% 高涨幅观察** 用 `{"study":"large_move","limit":7}`，按 `records` 中的方案分页，不能传 day。详见[冻结研究](https://github.com/Caspian-Lin/FinDashboard/blob/dev/docs/research/rounds/2026-12-18-large-move/report.md)。先说区间和 `verified=false`，60 日、+20% 目标、−8% 收盘保护、下一可卖开盘试算。首选分数没有概率含义。主板、创业板、科创板按权限分组，科创板至少 200 股，其他两板按 100 股整手。历史行业名单固定于 2019 年末。量价代理没有机构身份信息。

- `account` 为初始 5,000 元的单持仓滚动账户。`profitable`、`touched`、`confirmed`、`net_20` 都以 `completed` 平仓笔数为分母。务必同时标明年化、夏普、回撤和 `issues`。阈值不等于预期涨幅。
- `capital_50000` 为 50,000 元起步重新筛选和执行。先读 `capped`，单次最多用 50,000 元。同层 `rolling` 可把全部利润用于下一笔，`control`、`double_cost`、`recent` 都保留上限。用 `access` 比对预算变化造成的入围与首选变化。资金覆盖见 `large_order_source_50000`。
- `capped` 单次最多投入 5,000 元，`control` 去掉量价确认，`double_cost` 双倍成本。`early` 和 `recent` 重新起算，不能当作连续账户相加。`overlapping_pairs` 只对照同一天空仓试算，窗口重叠。`path_without_exits` 是忽略提前退出的复权价格观察。
- S、T、V 另有 `large_orders`。其 `account` 使用 Tushare 前 10 日大单与特大单买卖金额，和上层 `capped` 同样设单笔上限。看 `counts` 和 `large_order_source.coverage` 核验范围。此数据缺历史可见时间与修订记录。单笔规模无法识别机构。两侧的 `estimates` 与 `base_estimates` 是当时可见的同类信号 60 日历史均值，先看样本是否足够，不能解读成个股预期回报。
- `last` 是连续账户状态，`watch` 是冻结日空仓首选，`flat_open_only` 仅假设次日平开。存在候选仍须保留未验证结论，不得推断今日买点。其余 D、O 研究按下述口径读取。

同时报告 `selected` 和 `baseline` 的扣费年化 `annualized_return`（252 日）、日历年化 `annualized_return_calendar`、夏普 `sharpe_rf0_ddof1`（无风险利率 0，日净收益样本标准差，包含空仓和浮盈亏）。双倍成本见各自 `stress_metrics`。用 `fee_model` 说明 100 股整手和固定试算费用，卖出印花税全期按 0.10%，未按历史费表或个人券商逐笔还原。交易量随滚动余额改变。

末日有仓先报 `latest.position` 的试算买入价、数量及有效收盘确认价。另列空仓 `watch.reference`，仅当次日能按当日收盘价买入时该示例才成立。首选若不能成交，放弃该次。新目标按次日试算买价上浮目标比例并向上取整到分，最早自买入后下一交易日收盘确认，再下一可卖开盘尝试退出。收益会受跳空和费用影响。

只读 `research.read`。固定历史研究，默认取最近 3 个决定日，按倒序 `offset`、`limit=1..10` 分页。`study="carry"`（默认）看 D 连续现金分红与下行风险，`study="original"` 看 O 留段复核。传 `{"study":"original","day":"2024-09-24"}` 可查看从 838 只票中排序的实例，不与非零 offset 混用。无决定的交易日可查当日收盘权益，不得据此推断空仓。该报告已包含后续结果，不可当作当时预测输入。

D 每 20 日复核，未触发目标且仍排第一可原股延长两次。`extensions` 计在同一笔交易内。先看 `latest` 的实际账本末日状态，`watch` 另以同档起始本金做空仓假设排名，只反映冻结日期，不能作为当日正在持仓账户的加仓提示。原 5000 元档另说明 `early` 与完整历年账本的重叠、银行股集中风险和已见窗口。禁止把历史样本胜率或止盈确认率说成未来概率。

先说明 `verified=false`、历史区间和 `gaps`，给出 `selected` 的闭合笔数、胜负、期末权益、最大回撤、双倍成本与 `baseline` 对照。`paired` 是同一决定日及现金的对照，其结果不能拼接成账户曲线。`trades[].top` 的各项 `parts` 按 `factors` 顺序，候选内排序分数没有概率含义。原始目标 `initial_target` 与当时有效目标 `target` 可能因分红送转不同。跳空或受限不换股。用 link 跳单持仓复盘，top 内 link 跳查股。不要将 #641 的个股筛查、其他预算或其他规则套用本报告。

用 `outcomes` 区分全账本平仓数、目标价收盘确认、首个周期确认和净收益达到名义目标。分页和单日查询不会缩小这些指标的分母。若问具体股票，主动注明观察日和该股数据，未成交时不能拿收盘价当实际入场。

### finboard_opportunity_carry_scan

**默认发布解析**。D 复排和 C 筛查只读取已登记的可用发布，先按截止日倒序。同一截止日，扫描优先标的数多的发布，自选优先在逐标的索引中覆盖更多所查代码的发布，然后按发布时间等稳定排序。检索会继续读取更多批次，64 份为读取批量。不会因一只股票没有数据就将观察日改到更早，也不会把两份行情发布拼起来。指定 `releases` 时优先精确身份，读不到需报告缺口。后续复核同时核对原发布和后续发布。

仅在末页完整且存在首选时读取 `ranking.reference`，按照空仓、次日平开可成交的假设解释股数、买入费用与收盘确认价。缺页、候选不足或不足一手时不得补造目标。

只读 `research.read`。本机按 D 的空仓假设复排。可选 `budget` 与 D 的五档一致，默认 5000。每页传同一档，并核对响应里的 `budget`。`ranking.prior` 仅在四份身份与账本一致且日期落在账本期间时可用。空参取已登记的未复权日线、指标、执行证据与公司行动的最近共同交易日，也可传 `as_of`。从零开始，按返回的 `next_offset` 续传 `offset`，保持 `as_of`、四个 `releases` 及其顺序不变。每批核对 `receipt`、`checksums` 和 `total`。累计 `scanned` 等于 `total`，末页没有后续且 `ranking.complete=true` 才可引用 `ranking.top`。少于五只可比时没有首选，数据缺失或进程切换时不可沿用局部结果。只指本次主发布覆盖的沪深主板名册。说明 `quality`、日期、`age_days` 与未验证状态。不要把这次观察混作固定报告成交，持有中不追加仓位。每只的 `link` 可跳查股。若要做前向观察，按课题流程追加精确数据引用、日期、方法、结果摘要与凭据摘要；不记录账户和对话正文。

## 手动做多观察与复核 (#641)

**独立试算**。调用 `finboard_opportunities` 时可传 `{"mode":"target","entry_cents":1000,"budget":50000,"target":5,"cost_model":"single"}`。价格用整数分，预算为 1 至 500000 元整数，目标为 1 至 30 的整数百分比。只算费用，无需证券和日期。单持仓用 `single`，规则 C 用 `screen`，过户费和费用取整不同。若不足一手，`budget_short` 只给一手成本。否则区分 `break_even`、`nominal`、`net_target`、`budget_target` 四种卖价。后两者分别按含费实际投入和全部本金计算。报价假设一次成交，`filled=false`，不预测价格。

**自填卖价**。在同一请求中可选 `exit_cents`，与 `entry_cents` 一样须为 1 至 100000000 的整数分。独立试算的 `capital_options` 返回同一入场、费用、目标和假设卖价下的五档预算。逐档读 `status`，可买入时 `hypothetical` 给出净盈亏、`met`（按含费投入）和 `budget_met`（按全部预算）。`vs_net_cents` 和 `vs_budget_cents` 分别为假设卖价减对应最低净达标价，单位为分/股，负值表示不足。未给卖价或该档不足一手时无 `hypothetical`。不向历史筛查传卖价。

显式试算且整手可买时，`lot_window.lower_budget` 至 `upper_budget` 为同股数的整元预算闭区间，最高 50 万元。按 `lot_window.exit_cents` 的同一卖价（未自填时用名义涨幅价），`lower_budget_return` 为下限预算的净收益率，`minimum_sides` 与 `minimum_premium` 为当前买卖两边最低佣金生效次数和按万三计算的取整前额外费用。`next_cost` 为加一手后的全部含费买入金额，`next.budget` 为对应的最小整元预算。`next` 为空表示超过试算上限。预算不足一手或历史平开预览不含 `lot_window`。只解释整手和余款影响，不据此推荐补资。

**个股证据**。`study` 的 `rows[].target_review` 按观察日分 `all`、`recent`（截至样本末日 365 天）、`earlier`。触价和确认看路径数，净达标看已完成配对退出数。按参考入场开盘到实际退出开盘比较 `comparisons.market`（同一发布沪深 300）、`demand`、`treasury`。覆盖不足时不报均值和超额。区分零达标与零退出。跟踪 `follow.observed` 及样例的 `observed` 是日线事后核对，含触价、收盘确认、退出参考和受阻原因。配对结果等待整段路径，空值不能推断此前没有触价。后续信息不回填原观察时点。

**逐笔预算**。核对 `target_review.budget` 与请求一致。每段的 `met`、`mean_net`、`comparisons` 使用含费投入。另读同段 `on_budget` 和其中的 `mean_unspent`，全预算净收益按原成交股数、原含费投入和零息余额逐笔计算，参照采用全额。自选每次使用同一预算，不串成连续账户。`examples[]` 与 `follow` 的 `invested`、`budget_return`、`budget_hold`、`budget_met` 在完整配对后可读。旧服务缺这些字段时不沿用投入收益充当预算收益。

仅检查主板回撤规则 C。访谈的趋势、质量、任意组合、其他市场或不支持的参数不得用此规则代验。先说明适用范围。持有到期看 hold_win_rate，按止盈尝试退出看 history.win_rate，观察期相对参考入场的最大不利波动看 worst_excursion 及有效路径数 adverse_paths。other_days 是同股票其他合格日期的独立非重叠对照，不能混作同日全市场对照。

`finboard_opportunities` 要求 `research.read`。只读。用户在外部 Harness 里问“会不会涨、多少天、何处止盈”时，先澄清市场、预算、观察期、能否次日开盘参与和是否只看收盘。默认值只用于示范。无需用户理解研究任务或下载原始数据。按下面的顺序回复。

1. 空参取 `mode=evidence`。先报股数、数据日期、单笔预算、`audit.one_at_a_time` 笔数和平均净收益，再报 `audit.date_weighted` 与 `holdout[selected]` 逐笔结果和同日对照。区分到期收盘上涨、盘中触价、收盘确认和扣费盈利。研究样本与本地行情来源分开。即使 `threshold_passed=true`，也只代表逐事件标准。当前 `verified=false`，不可发布高胜率提示或声称个股上涨概率。禁止使用晚于决策的新闻补充当时理由。
2. 用 `{"mode":"study","symbols":["000001.SZ"],"budget":5000,"sessions":10,"target":5}` 观察指定股票。仅沪深主板，1–20 个精确代码。预算为 1–500000 整元，sessions 可取 5、10、20，target 为 1–30 的整数百分点。可传 `as_of` 交易日与 `releases` 数组，顺序为未复权日线（含 000300.SH）、daily_metrics、equity_execution_daily。省略时采用已登记的最新匹配 Tushare 发布及共同截止日，无法对齐就停。核对 `start/as_of/age_days/quality/missing`，说明阻塞原因与不足一手。未到次日开盘不能声称成交。自定义参数不得沿用固定报告的胜率。
3. 想看市场范围时改用 `mode=scan`，不传股票。从第 0 条开始，每页最多 80 只。续页原样携带返回的 `releases/as_of` 和相同预算、期限、目标，用返回的 `next_offset` 作为 `offset`。遇到忙稍后继续。汇总已查/总数、缺失和命中。只有末页 `ranking.complete=true`、命中总数与 `ranking.matched` 相符时才能引用 `ranking.top`，说明并列、因子贡献及 `verified=false`，再按需转 study 取逐笔证据。代码是分页顺序和同分决胜项。完整扫描用 C 筛选与 F 排序，不能援引 O 的单持仓表现。换进程、超过 15 分钟未续页或数据不全可能无法排名，不能从局部自行推断全市场首选。
4. 复核时使用此前 study 的原日期、三份 ID、股票和方案，再加 `follow_until="latest"` 或明确的后续交易日。可加独立的 `follow_releases` 三元组。读取 `rows[].follow` 和 `follow_checksums`。历史输入改变会报 `opportunity_history_drift`，不得改用新历史倒推原结论。没有新交易日或退出样本未满期要明确说明。对照原 `receipt`，不一致则不合并统计。它是重算摘要，不是时间戳或正式样本外验证。
5. 在聊天直接呈现结果或按已知本机 Web 地址拼接返回的 `link`，`rows[].link` 到标的页。分享链接不含预算，重开默认 5,000 元。需要留档的课题按下方 `finboard_topic_write` 追加 evidence 轮次，在决策当时记录 policy、as_of、receipt、已确认的试验参数和精确的三个 dataset 引用，后续结果另追加。勿在摘要中记录私人资产、账户、原始访谈或凭据。不自动建仓、下单、晋级、启动任务或通知。

## 身份与作用域(#517,先读)

调用身份由服务端 Bearer 凭据解析(HTTP 按客户端签发、可吊销;旧共享 token 处于
兼容弃用期),作用域 `research.read` / `research.write` / `research.run` /
`data.write` / `audit.read` 在唯一漏斗 `run_tool` 强制:

- 只读客户端(readonly 预设)只能调用只读工具;`finboard_report_export` 会落盘,
  需要 `research.write`;`finboard_factor_series_build` 会入队沙箱构建,需要
  `research.run`。
- 越权返回 `status=denied` / `error.kind=permission_denied`,不产生业务写入;
  未登记作用域的工具默认拒绝(fail-closed)。
- stdio 本机子进程默认仅 `research.read`;需要写操作必须由宿主显式配置
  `FINBOARD_MCP_STDIO_SCOPES`(相对旧版本是收紧)。
- 创建 / 吊销 / 预设 / TLS 边界见 `docs/mcp-client-auth.md`。

## 确定性复核工具（#501–#504）

| 工具 | 参数 | 返回/限制 |
|---|---|---|
| finboard_run_diagnostics | run_id,start,end,yearly=true,view="full" | 默认返回 period/years/markdown 同源收益与费用，252 交易日年化、日历年化、rf0/ddof1。最多 100 年、10000 权益点，SQL 先检查字节。已完成运行可用 view="performance" 只读同期对照、最近两个 12 个月、冻结基准和现金参照。优先检查 benchmark.status、reason、period.status 与 provenance，缺数不改用其他发布。view="capital" 按决策日读已归档三档可执行性，至多 10000 次决策，不分年。先报 assessed/decisions、missing、inconsistent 和运行中无法归期的 undated_in_run。各档以相同输入从纯现金试算，resolved_vs_lowest / additional_vs_lowest 是相对 10 万档解除 / 新增阻塞的次数。minimum_lot 仅计明确提及最小交易单位的受阻决策。均值只含可行决策。用 first_blocked.day 调 finboard_run_day 核对原运行。不能将三档视作三条收益曲线。 |
| finboard_run_compare | run_ids（2–6个）,allowed_differences | 返回 `controlled_difference`、`confounded` 或 `incomparable`。维度可选 `datasets`、`factors`、`schedule`、`capital`、`strategy`、`portfolio`、`risk`、`fee`、`benchmark`、`code`。`initial_capital` 映射为 `capital`。换数据始终是 `confounded`，长值返回摘要。 |
| finboard_decision_projection | run_id,stage,decision_id?,symbol?,fields?,limit=100,offset=0 | SQL 白名单投影分页，最多 200 条/256 KiB，带总数、偏移、原 trace 和 checksum。`orders` 可选 `raw_open` 和 `instruction_id`。 |
| finboard_run_daily_ledger | run_id,start,end,limit=100,offset=0 | 只读日账本，SQL 按交易日闭区间投影分页，含无调仓日。每页最多 200 行/256 KiB，附结果校验和 |
| finboard_run_day | run_id,trade_date?,stage=orders,symbol?,limit=20,offset=0 | 只读复盘，精确观察日账本和最近一次决策。省略日期取最后决策，阶段与投影一致，每页最多 100 行。返回 `link`、前后决策日及原始追踪信息 |
| finboard_research_stress | baseline_run_id,plan_key,operation=plan/get/queue,cost_multipliers?,slippage_bps?,capitals?,execution_delay_bars? | plan/get只读，queue才入队；最多24档，资金10–50万元；子run/job、spec/override/effective、执行状态；delay2 unsupported，all_completed不是验收通过 |

投影阶段：universe/features/signals/targets_before_constraints/constraints/targets_after_constraints/risk_exits/targets_after_risk/rebalance_plan/orders/fills/ledger。没有decisions/ranking通用阶段。字段取当前schema描述与服务端白名单，超限缩字段/limit或分页，不下载全量绕行。

用户问某天为何涨跌或为什么没买时，用 `finboard_run_day`（`research.read`）查当天账本。
先简述观察日、决策日和实际执行日期，再给出 `link`，按用户当前的 Web 地址拼接。
需要逐股解释时把 `decision.decision_id` 和标的代码传给 `finboard_decision_explain`，
按因子值、信号、约束、目标、订单和成交核对。订单拒绝看 `reject_reason`，实际成交看
`fills.filled_at`。阶段行可能发生在观察日之后，不能用来还原更早的已知信息。
`stage_recorded=false` 表示证据缺失。有归档且未加标的过滤时，
`stage=fills`、`projection.total=0` 才表示该决策没有研究成交。

日账本使用 `research.read`。每条记录含 `trade_date`、`equity`、`cash`、
`corporate_action_receivable` 和 `corporate_action_events`。旧运行未记录的金额返回
`null`，事件未记录时返回空数组。分页使用 `next_offset`，并用 `result_checksum`
核对冻结结果。`ledger_available=false` 表示运行无已保存日权益。超限时缩小日期窗口或页长。
首发研究统一冻结 explicit_overrides_v2，逐标的费率贯穿可行性、手数和成交，免税资产保留零税。成本倍率独立于滑点。既有不同版本的基线须先核对 cost_x1 控制。
validation_experiment_create 的 selection_config.validation_trial_runner 显式kind=registry或research_spec。正式入口提供completed baseline_run_id+used_windows；服务端冻结manifest并加基线已用区间，最终窗重叠拒绝；覆盖/成交尾段前置检查。当前multi_factor仅支持冻结参数单点，非空网格unsupported。warmup从冻结发布起点，不计入绩效；最终揭盲执行前落库，取消/恢复不重开。请求参数邻域而无真实扫描则unsupported，WF最差窗不能冒充邻域。
异步任务返回job_id后统一优先finboard_job_wait；超时继续同job，终态看error_summary/result_ref，缓存命中复用。job_get仅用于按需状态检查，旧轮询表述不授权重复入队或全量载荷。

`final_test_unsealed=true` 明确表示**已揭盲、最终窗口已使用，禁止重做**，不是“未揭盲”。验证实验读侧 `final_test_state` 给出同源中文解释，不改变历史状态/checksum；结论仍先看 `oos_outcome`。
完整复核payload/收尾结构见docs/research/verification-playbook.md；验证契约见docs/research/formal-validation-contract.md。

## 权限矩阵(#122:研究写操作自主执行;#517 按客户端作用域)

| 类别 | 只读/自主 | 永久不可用 |
|------|----------|-----------|
| 只读查询(`finboard_run_*` / `finboard_instrument_*` / `finboard_dataset_*` / `finboard_data_*` / `finboard_tushare_*`) | ✅(research.read) | |
| 研究记忆(`finboard_memory_*`) | ✅(读 research.read;写 research.write) | |
| 因子实验室(`finboard_factor_*` / `finboard_feature_snapshot_*`,✅ #125) | ✅(读 research.read;建快照/实验 research.write;启动任务 research.run) | |
| 策略规格(`finboard_strategy_*` / `finboard_preset_*`,✅ #126) | ✅(读 research.read;draft/publish/rollback/preset 写 research.write) | |
| 回测(`finboard_backtest_*`,✅ #127+#174+#175) | ✅(读 research.read;run/网格提交 research.run;历史删除 research.write) | |
| 模拟盘(`finboard_sim_*`,✅ #127+#139) | ✅(读 research.read;会话/决策/行情/评估等运行写 research.run;账户创建 research.write) | |
| ResearchRun 生命周期(`finboard_run_*` 写,✅ #127) | ✅(读 research.read;queue/cancel/replay research.run) | |
| 课题发起运行(`finboard_topic_run_*`,✅ #515) | ✅(list/get/run_topics research.read;start/retry/cancel research.run；后来关联仅 REST) | |
| 课题动作(`finboard_topic_action`,✅ #516) | ✅(工具级 research.write;run.submit/replay、code_run.execute、unseal 服务端再按 research.run 强制) | |
| portfolio(`finboard_portfolio_*`,✅ #128) | ✅(纯计算:research.read) | |
| 后台任务队列(`finboard_job_*`,✅ #136+#221) | ✅(list/get/wait research.read;enqueue/cancel 需 research.run+data.write;archive/unarchive research.write) | |
| 数据写操作(`finboard_data_*` / `finboard_etf_*`,✅ #137) | ✅(data.write;config_get/review_queue 为 research.read) | |
| #57 验证实验(`finboard_validation_experiment_*`,✅ #138+#233) | ✅(读 research.read;create/reject/add_trial/delete research.write;run research.run) | |
| 自选股(`finboard_watchlist_*`,✅ #140) | ✅(读 research.read;写 research.write) | |
| 报告聚合与导出(`finboard_report_*`,✅ #141) | ✅(report_run/report_backtest research.read;report_export 落盘需 research.write) | |
| 实盘(下单/撤单/持仓/Kill Switch/broker/凭证) | | ✗ |

## finboard_run_*(只读 + ✅ #127 写)

### finboard_run_list
列出 ResearchRun。
- 挑选历史运行时传 `compact=true`，按状态和策略类型筛选最近 1–500 条记录，仅取运行标识、策略版本、资金、状态、时间、发起人和错误摘要前 300 字。不会加载整批权益曲线。精确版本规则与执行证据另查 `finboard_strategy_explain` 和 `finboard_run_day`。
- 参数:`statuses?: list[str]`、`strategy_kind?: str`、`limit?: int = 50`、`compact?: bool = false`
- 默认返回 `list[{run_id, strategy_id, strategy_kind, status, execution_mode, ...}]`
  (`execution_mode`: single_shot | multi_period,#183)。`compact=true` 时列表含
  `strategy_version` 和 `initial_capital`，省略 `execution_mode`。

### finboard_run_get
查询单个 ResearchRun。
- 参数:`run_id: str` / `view?: "summary"|"detail" = "summary"`
- 返回(默认 summary,#206):`{run_id, status, ..., metrics(剔 equity_curve,
  附 equity_point_count), universe: {total, included, excluded_by_reason},
  fills: {total, by_decision}, artifact_count, execution_mode}` —— 不序列化
  manifest/result 全量
- 返回(view=detail):`{run_id, ..., manifest, result, error_summary, execution_mode}`
  (result 多期回放含 `annualized_return` 与 `equity_curve` 全区间每日权益曲线,#183;
  逐标的全量 payload 可达 MB 级,诊断用)
- 排障(#263):status=failed/rejected 时 error_summary 头部自带定位头
  `[stage=...; decision=...; decision_index=...; release=<bars 主发布>;
  dataset_releases=...]`(stage 为 `decision_load` 表示输入构建期失败,
  具体值如 `signals` 表示该 stage 持久化期失败;decision 为失败期次决策日),
  原始异常消息在尾部——先读头部定位「哪个决策点、哪个 stage、哪个发布」,
  再按需用 `finboard_run_artifacts` 下钻;超长错误经保头保尾截断,
  头部上下文仍完整可读。

### finboard_run_artifacts
列出某 ResearchRun 的逐阶段 artifact。
- 参数:`run_id: str`
- 返回:`list[{artifact_id, sequence, stage, trace_id, payload}]`
- 载荷护栏(#480):加载前数据库侧估计全量 payload,超 64MB 具名
  `payload_too_large` 拒绝(不加载,不拖死进程);单决策有界数据走
  `finboard_report_run(view="detail", decision_id=...)` 下钻。

### finboard_run_queue(✅ #127 + #170 + #183,写)

已准备好运行入参时可调用 `finboard_run_queue(payload=..., preview_only=true)` 查看生效冻结输入。预览无需登记 RR 或 BJ。正式入队时可将预览的 `manifest_checksum` 作为 `expected_manifest_checksum` 放入原 payload。冻结输入变化时重新预览。

冻结输入 + 登记 queued ResearchRun(**不执行回测**,执行由离线 worker 完成)。
issue #170 起 `multi_factor` 已发布规格可由 worker 端到端执行
(信号引擎 + 组合流水线 → 14 stage artifacts → COMPLETED);issue #218 起
`user_code`(沙箱策略代码,见「用户代码策略执行」节)同样端到端;
其余 strategy kind(etf_rotation / mean_reversion / convertible_double_low /
futures_tsmom / ma_cross)仍报 not_implemented。执行失败(如快照缺因子源)时 `finboard_run_get`
可见 error_code / error_summary,`research_runs` 不停留在 QUEUED。
**多期再平衡回放**通过决策日历声明
`parameters.decision_schedule = {"kind": daily|weekly|monthly|quarterly|custom,
"dates": [...]}`(weekly = 每周最后一个交易日;custom 必须显式声明
`dates`,须 ⊆ 发布交易日且升序去重):按冻结发布
交易日历每期重算 universe/features/signals 与组合,
决策间每日 mark-to-market 产出全区间权益曲线与绩效指标(总收益/年化/夏普/
最大回撤),返回值与 report 标注 `execution_mode=multi_period`。**multi_period
必须显式声明决策日历(`decision_schedule`)**;
未声明即 single_shot,其决策时点**只能**
来自冻结因子快照 —— 缺快照入队秒级 `invalid_argument`(报错附
`execution_mode` 与缺失因子源,#203),非法声明值同样在入队时拒绝。
「多期不要求预建快照」**仅限**决策日推导与价格因子(momentum/volatility
等按发布每期重算);基本面因子(pb/ROE 等)仍 PIT 取自冻结快照 / 研究数据
发布(daily_metrics/financial_indicators,#187)。**multi_period 特征可用性
入队即判(#253)**:规格 identity 源必须可由多期供给派生(标准价格特征 /
`close` / attached 研究发布按 kind 派生的特征 / 快照观测),声明 pb/roe 等
财务因子而未附加对应研究数据发布 → 入队秒级 `invalid_argument`,报错具名
缺失特征与所需发布 kind —— 不再拖到执行期才报「identity 节点缺少数据源」。
研究数据发布的 manifest 冻结 `derived_features`(可派生特征集合),旧发布
按 kind 回退判定。
- 新提交可将 `parameters.covariance_policy_version` 冻结为 `lazy_effective_v2` 或 `lazy_effective_v3`。组合先检查覆盖，成功重建时跳过首次估计，决策输入摘要绑定生效矩阵。v3 用二进制矩阵摘要。缺省沿用首次矩阵摘要，历史重放按源 manifest 执行。跨版本复核使用订单、成交、持仓和账本轨迹，各版本内部核对 checksum。
- 错误码(#513,与 REST `POST /api/research/runs` 共用同一提交服务,按
  `error.kind` 判定,不要按文本分支):
  `invalid_argument`(422:门控失败 / 候选池为空 / 快照或序列缺失 /
  `execution_config`·`validation_config` 非空)、`not_found`(404:策略规格
  版本不存在)、`conflict`(409:未发布规格 / 同幂等键对应不同 manifest /
  源 run 不可重放 / data_scope 预览漂移须重新预览)、`permission_denied`
  (403:只读客户端)、`unavailable`(503,可重试)。细业务码以「(code)」后缀
  附在 `error.message` 尾部,如 `(scope_release_drift)` /
  `(strategy_not_published)` / `(universe_empty)` / `(policy_override_invalid)`。
  完整契约见 `docs/research/run-submission-contract.md`。
- 幂等(#513):同 `idempotency_key` 必须对应同一份冻结 manifest,命中即返回
  原 run(已有 job_id 不补建);跨 REST / MCP 同键同样命中同一 `RR-`。终态
  失败后**不要重用旧键**(普通唯一索引不允许),走 `finboard_run_replay`。
- 参数:`payload: dict`(JSON 对象,模板与取值来源,必填标 *):
  - `idempotency_key`*: 8-128 字符去重键;重提交返回同一 run
  - `strategy_id`*: 已发布策略规格 id(`finboard_strategy_list` / registry 查询)
  - `strategy_version`*: 整数 >=1(策略规格版本)
  - `dataset_release_ids`*: 冻结数据发布 release_id 列表,**必须与策略验证计划完全一致**
    (`finboard_dataset_release_list` 查询)
  - `factor_snapshot_ids`: 冻结特征快照 snapshot_id 列表(`finboard_feature_snapshot_list`
    查询);**single_shot 必填**(决策时点只能来自快照,缺快照入队即拒,#203);
    multi_period 声明决策日历后价格因子不需要,基本面因子仍需快照/研究数据发布;
    multi_period 引用用户因子(u_ 前缀)入队做 series 覆盖检查(#361)——
    无 series / 覆盖不足 / series 锚定发布与 bars 主发布不一致秒级
    `invalid_argument`(附缺失决策日期预览与 `finboard_factor_series_build`
    重建命令),全覆盖时放行
  - `parameters`: `{}` —— 不声明即 single_shot(需冻结快照);声明
    `decision_schedule={"kind": daily|weekly|monthly|quarterly|custom}`
    触发多期回放(#361;custom 须给 `dates`,⊆ 发布交易日且升序去重);
    旧 `rebalance_frequency` 字段和非法日历值均在入队时拒绝
  - `validation_config` / `execution_config`: `{}` —— 留空;非空入队即拒
    (#482,死分区不接覆盖):验证门控 / timing 等执行语义须发布新规格版本调整
  - `fee_config`: `{}` —— 成交费用覆盖(#482 接线),overrides 按键名与规格
    execution_model 同名合并,如 `{"overrides": {"commission_rate": 0.0006,
    "minimum_commission": 10, "sell_tax_rate": 0.001, "slippage_bps": 10}}`
    (合法域 佣金/印花 0<=值<=0.1、最低佣金 >=0、滑点 0<=值<=10000;未声明键
    继承规格值;未知键/非法值入队即拒;timing 不支持队列覆盖);run 详情
    `fee_policy` 字段回显生效值与来源(规格 vs 覆盖)
  - `benchmark_config` 可用 `{"symbol": "000905.SH"}` 覆盖规格基准。新运行冻结
    生效标的供报告读取。范围声明了 `benchmarks` 时须包含该标的。范围冲突、发布缺标的
    或窗口行情缺失在运行预检具名拒绝。
  - `portfolio_config` / `risk_config`: `{}` —— 组合约束 / 风险退出分区覆盖
    (#303,键位不可混):
    `portfolio_config` 管组合约束(overrides 直接就是键值),如
    `{"max_risk_contribution": 0.5}`(默认 0.35,合法域 0<值<=1,=1 关闭该
    约束;隐含买入池 n>=ceil(1/值))、`risk_factor_limits`(#266,可声明风险
    因子 active 暴露上限 `[{factor, max_active_exposure}]`,因子名与冻结特征
    feature_id 同名,如 market_beta / size_exposure / 行业 one-hot 列名,
    暴露缺失降级为具名 warning,不可满足执行期 fail-closed);
    `risk_config` 管风险退出(stop-loss 等),形态 `{"rules": [{"rule_type":
    "price_stop_loss", "enabled": true, "threshold": 0.08}]}`,按 rule_type 与
    规格策略同名合并、覆盖同名键(未声明字段继承基准值;新 rule_type 须给
    全字段含 rationale);manifest 原样冻结,覆盖只发生在消费端
  - `code_version`*: 7-64 字符,**本 run 自身的代码版本标识**(如 FinBoard git
    commit),冻结进 manifest/checksum 供追溯;**与数据集发布的 code_version 同名
    但互不校验**,别拿数据集 git hash 顶替
  - `initial_capital`*: 100000-500000 数字
  - `requested_by`*: 归属人(如 `user:xxx` / `agent:mcp`)
  - `actor_type`: `"agent"`(MCP 通道固定,#312 与 `requested_by` 对齐;
    llm 不能触发运行)
  (`parameters` 声明 `decision_schedule` 时
  multi_period,#361)
- 返回:精简回执(#206)`{run_id, job_id, strategy_id, strategy_kind, status,
  checksum(manifest_checksum), execution_mode, created_at, view: "ack"}`;
  全量详情走 `finboard_run_get(run_id)`(含 manifest 与 execution_mode)
- 新运行冻结 `parameters.decision_execution_policy_version=market_session_v2`。
  沪深多期决策按北京时间 15:30 截止，次交易日 09:30 或 15:00 撮合，工件用 UTC。
  完整性取决策时可见的近 60 个交易日。要求排除 ST 时，缺历史名称的股票以
  `st_history_unavailable` 排除。无执行日行情以 `execution_bar_missing` 拒单。
  新口径使用新幂等键，replay 沿用源清单的口径。
- 科创板指定生效日后，最低申报 200 股，递增单位为 1 股。不足 200 股可全量卖出。
  `turnover` 为半双边名义换手，按决策前权益计。首期建仓豁免，强制风控卖出单独披露。
- **入队预检(issue #186)**:入队时对主数据发布的 instruments 做 universe
  候选池非空校验(与 data_sync 后的元数据状态一致);空池秒级
  `invalid_argument`,错误信息附各过滤条件的排除统计(如
  `listing_age_below_minimum=512`)与缺失字段名(如 `list_date`),不再等执行期
  跑完后报泛化错误。写策略后先 `finboard_strategy_validate` 看
  `universe_precheck`,再入队即可避免这类空转。
  **评估域(#254)**:声明 `universe.explicit_symbols` 时预检只评估
  explicit ∩ 发布标的(`total_candidates` 即交集规模),全市场评估仅在未声明
  explicit 时进行;声明但发布中缺失的标的发具名 warning
  `universe_explicit_symbol_missing`,不静默忽略。
- **组合可行性预检(issue #303)**:入队解析生效 `max_risk_contribution`
  (portfolio_config.overrides 可覆盖,默认 0.35)后,静态候选池
  `< ceil(1/阈值)` 秒级 `invalid_argument`(默认 0.35 隐含买入池 >=3,
  候选只有 2 只的 screen run 此前会白跑 1-2 小时才在组合阶段 REJECTED),
  错误附排除统计、生效阈值与 portfolio_config 键位修复路径;
  `max_risk_contribution` 非法值与 `risk_config.overrides` 形态错误同样入队
  即拒。逐期真实买入池入队期不可精确预知,运行期 fail-closed 兜底不变。
- **快照锚定预检(issue #355)**:引用快照(factor_snapshot_ids)锚定的
  数据发布 ⊄ 本次 `dataset_release_ids` 时秒级 `invalid_argument`,具名
  `snapshot_anchor_mismatch`,逐快照列出因子名 / 锚定发布 / 缺失清单
  (典型场景:更换 bars 主发布后未重算沙箱因子,#217 的 ⊆ 约束不变)。
  修复路径二选一:(a) 把缺失发布一并加入本次 `dataset_release_ids`;
  (b) 对新 bars 发布重算沙箱因子(`finboard_research_code_run` 提交
  RCR → 质量门 → 新快照)后以新 snapshot_id 入队。
  `finboard_strategy_validate` 的 `user_factor_anchor_warnings` 可在
  写策略阶段提前看到同类失配。
- 错误:`invalid_argument`(schema 校验 / 数据发布不匹配 / decision_schedule
  非法(kind/dates 形状/custom 日期 ⊄ 发布交易日)/ 候选池为空 / 组合可行性预检失败 #303 / 快照锚定失配 #355)、`not_found`(策略规格版本不存在)、`conflict`(策略未发布 / 幂等冲突)

### finboard_run_cancel(✅ #127,写)
取消 ResearchRun(queued/running/interrupted/failed → cancelled)。
- 参数:`run_id: str`
- 返回:更新后的 ResearchRun 详情
- 错误:`conflict`(非法状态转换)

### finboard_run_replay(✅ #127,写;#305 放开 interrupted)
复制 completed 或 interrupted ResearchRun 为新 queued 运行(**不执行**)。
新 run `actor_type="agent"`(MCP 通道固定,#312)。
- 参数:`run_id: str`、`idempotency_key: str`、`requested_by: str`
- 返回:新 ResearchRun 详情(`replay_of_run_id` + manifest `replay_source_status`
  标注血缘;REST 等价入口 `POST /api/research/runs/{run_id}/replay`)
- **interrupted 即事故恢复通道(#305)**:run 被标 interrupted(error_summary
  指向本工具)后,**一条命令按冻结输入恢复** —— 新 run 自动继承原 manifest
  全部冻结输入(dataset_release_ids / factor_snapshots 全部 ID,零手工重填),
  `input_checksum` 与源一致;源 run 不被复活,也不复活原 job
  (job 侧自动恢复由 `requeue_due` 覆盖)
- completed 源保持确定性重放对照(结果漂移判 `non_deterministic_replay`);
  cancelled 是显式用户意图,拒绝重放
- 错误:`not_found`(源不存在)、`conflict`(源状态不可重放(仅
  completed/interrupted 可重放)/ 幂等冲突)

### finboard_run_lineage
查询某 ResearchRun 内指定 trace_id 的 artifact 血缘(BFS 向上遍历 parent)。
- 参数:`run_id: str`、`trace_id: str`
- 返回:`{run_id, leaf_trace_id, artifacts: [{artifact_id, stage, trace_id, parent_trace_ids, payload, ...}]}`
- 错误:`not_found`(trace 不存在)

## finboard_memory_*(研究记忆,自动允许)

记忆工具只操作独立 `research_memories` 表,不触及实盘,也不创建 Run/回测/模拟盘,
因此自动允许。`source_refs` 只引用产物,**不修改产物本身**。

`source_refs` 元素结构:`{kind: str, ref_id: str, label?: str}`。
`kind` 常见值:`research_run` / `strategy` / `simulation` / `dataset` /
`experiment` / `hypothesis` / `factor` / `backtest`。

`memory_type`:`note` / `insight` / `correction` / `confirmation`。

**保留 tags(#268 协议约定)**:`research-plan` / `research-round` /
`finding-confirmed` / `finding-refuted` —— 跨会话结论检索入口(会话启动协议
按 tag 过滤;轮次收尾与结论登记必带,详见 `memory.md` / `workflow.md`)。
`tags` 本身是自由字段,以上四个值有协议含义,不挪作他用。

### finboard_memory_remember
记住一条研究记忆(status=active)。
- 参数:`memory_type: str`、`content: str`、`source_refs?: list[dict]`、
  `tags?: list[str]`、`conversation_id?: str`
- 返回:完整记忆对象

### finboard_memory_list
列表查询(可选过滤)。
- 参数:`status?`、`memory_type?`、`source_kind?`、`source_ref?`、`tag?`、
  `conversation_id?`、`limit?: int = 100`
- 返回:`list[记忆对象]`

### finboard_memory_get
查询单条记忆详情(含 forgotten/archived)。
- 参数:`memory_id: str`

### finboard_memory_forget
软删除(status=forgotten,保留审计)。
- 参数:`memory_id: str`

### finboard_memory_correct
纠正:新建 active 记忆,旧记忆标记 forgotten,经 `supersedes_id` 形成纠正链。
`source_refs`/`tags` 不传则继承旧记忆。
- 参数:`memory_id: str`、`content: str`、`source_refs?`、`tags?`、`conversation_id?`

### finboard_memory_confirm
确认记忆有效(标记 `confirmed_by`/`confirmed_at`)。
- 参数:`memory_id: str`、`actor?: str`

### finboard_memory_archive
归档(status=archived)。
- 参数:`memory_id: str`

## finboard_instrument_* / finboard_dataset_* / finboard_data_* / finboard_tushare_*(✅ #124 只读)

数据查询工具,复用现有 repository / domain 类。只读,自动允许。

### finboard_instrument_list
列出标的元数据(分页 / 搜索)。
- 参数:`market?` / `instrument_type?` / `exchange?` / `listing_board?: list[str]` /
  `status?: str = "active"`(传 None 查全部)/ `q?`(代码或名称模糊)/
  `limit?: int = 200` / `offset?: int = 0`
- 返回:`{items: list[{code, name, market, instrument_type, exchange, listing_board,
  list_date, delist_date, status, sector, industry}], total, limit, offset}`

### finboard_instrument_get
查询单个标的详情(按代码)。
- 参数:`code: str`
- 返回:标的 dict(同上 item 结构);未找到 → `not_found`

### finboard_instrument_search
模糊搜索标的(按代码或名称,仅 active)。
- 参数:`q: str` / `limit?: int = 50`
- 返回:`list[标的 dict]`

### finboard_dataset_release_list
列出已发布的研究数据集版本(版本化、时点安全、不可变)。
- 参数:`dataset_name?` / `source?` / `quality_status?("passed"|"warnings")` /
  `limit?: int = 50`
- 返回:`list[{release_id, dataset_name, source, version, period, symbol_count,
  row_count, coverage_pct, capabilities, quality_status, ...}]`

### finboard_dataset_release_get
查询数据集发布详情。
- 参数:`release_id: str` / `view?: "summary"|"detail" = "summary"` /
  `symbols?: list[str]`(≤500 只,#238)
- 返回(默认 summary,#206):头部字段 + capabilities + 覆盖统计
  (symbol_count/row_count/coverage_pct),**不含逐标的 instruments 数组**
  (全市场发布可达几十 MB,防截断)
- 返回(view=detail):完整 as_dict()(含逐标的覆盖、资产规则、能力缺口,诊断用)
- 返回(传 symbols):summary + `symbol_check {requested, matched, missing}`
  成员核对(判断 N 只标的是否在发布内,**免拉全量 detail**);超 500 只 → `invalid_argument`;
  未找到 → `not_found`

### finboard_dataset_release_diff
两份发布标的集 diff(#252,发布后自检)。
- 参数:`release_id: str` / `other_release_id: str` / `preview_limit?: int = 200`(1-1000)
- 返回:`{symbol_count_a, symbol_count_b, common_count, only_in_release_count,
  only_in_other_count, only_in_release, only_in_other, preview_limit, truncated,
  consistent}`——计数精确,差集字典序有界预览
- 用途:研究数据发布(如 financial_indicators)发布后 vs 同区间 bars 主发布
  核对并集一致性;不一致时用 `finboard_dataset_release_publish` 带
  `consistency_baseline_release_id` 重发布(差集具名;`consistency_fail_on_mismatch=true`
  秒级失败 code=symbol_set_mismatch)。执行期对缺标的容忍(具名 warning,
  因子值 null),发布期核对可提前拦截
- 未找到 → `not_found`
- 提示:重发布时标的集用 `symbols_from_release` 复制基线发布(#261),
  免手工重抄全市场清单——复制语义保证与基线一致,消灭漏配缺口来源

### finboard_dataset_manifest_list
列出数据集发布清单(dataset manifests)。
- 参数:`dataset_name?` / `quality_status?` / `limit?: int = 50`
- 返回:`list[{id, dataset_name, source, version, start_date, end_date, row_count,
  symbol_count, coverage_pct, quality_status, quality_report, published_at, ...}]`

### finboard_data_cache_status
查询行情缓存状态(分页)。扫描 `data_cache/*.parquet`,只读 Parquet footer。
- 参数:`limit?: int = 200` / `offset?: int = 0` / `q?` / `period?` / `adjust?` /
  `listing_board?: list[str]`
- 返回:`{items: list[{symbol, listing_board, period, adjust, bar_count, first_date,
  last_date, last_close, source}], total, limit, offset}`

### finboard_data_quality_check
检查已缓存行情数据的质量(缺失 / 异常 / 重复)。
- 参数:`symbols?: str`(逗号分隔,不传则检查全部)/ `adjust?: str = "qfq"`
- 返回:`list[{symbol, total_bars, anomaly_count, duplicate_count, sources,
  anomalies, passed, primary_source, error?}]`(逐 code 容错)

### finboard_tushare_quota
查询 FinDashboard 本地 Tushare 请求预算。
- 参数:无
- 返回本地 RPM、日预算与使用计数。账号接口权限用 `finboard_tushare_probe` 实测。

### finboard_tushare_probe
使用当前研究实例的 Tushare 账号，消耗一次本地请求预算并返回脱敏上游结果。
- 需 `data.write`。必填 `endpoint`（`daily`、`adj_factor` 或 `namechange`），可选 `symbol` 与 `trade_date`。
- 返回单次状态。成功时含样本行数。积分余额和上游配额须到 Tushare 核对。

未复权 A 股日线可用 `finboard_data_backfill_preview` 按已登记的有界标的名单预检。
补数项使用 `source="tushare", adjustment="none"`，同源缓存逐段补差，按独立身份发布。
默认研究运行从唯一 bars 主发布取信号和成交价格。`parameters.execution_price_adjustment` 披露成交口径。
A 股多期规格可声明 `parameters.execution_price_mode="verified_raw"`，并在
`parameters.execution_release_ids` 绑定 `raw_bars`、`daily_constraints` 和 `corporate_actions`。
服务端冻结三份发布的校验和。信号继续读取 bars 主发布。成交使用原始开盘或收盘价，
限价证据缺失、停牌和触及对手方向限价会具名拒单。每日权益工件记录公司行动、应收和到账现金。
新建未复权运行声明组合换手上限时，服务端冻结调仓政策，并在调整后共同核对换手、风险贡献和其他组合硬约束。
因换手上限保留的无信号持仓仅可减仓，用约束工件的 `turnover_retained_position` 检查原权重和保留权重。

原价多期运行可将 `portfolio_config.rank_buffer` 设为 `{"version":"actual_holdings_v1","entry_rank":15,"exit_rank":25}`。需要一条买入排名规则、默认中立和规格的 `max_positions`。按同一 PIT 排名先保留前 25 的已成交旧仓，再从前 15 补入新仓。买入资格与卖出条件按规格中的信号冲突策略裁决。换手、停牌、限价、部分成交和风险退出由正式组合和撮合路径处理。

原价开盘可在 `parameters.raw_open_policy` 声明 `settled_open_retry_v1`，`delay_sessions` 支持 0 或 1。预检冻结交易日历。订单证据记录申报现金、参考价、尝试与回款可用时点、原单引用和到期数量。`parameters.industry_rotation` 的 A/B/C 由 `finboard_strategy_registry` 的 `research_run_policies` 描述。`benchmark_config.exposure_symbol` 对同一 bars 发布中的日频收盘全收益指数按上一收盘敞口复利。配置与数据验收见 [原价开盘研究](../../../../docs/research/industry-trend-raw-open.md)。

带决策日历的内置信号策略可设置 `fee_config.stamp_duty_schedule="cn_stock_stamp_duty_v1"`，按成交日期、市场和标的类型选择税率。固定 `sell_tax_rate` 走独立对照。版本、规则及校验和可从预检的 `manifest.fee_config`、运行详情的 `fee_policy` 和区间报告读回。

## 查股、标的复盘与冻结样例（#642，research.read）

### finboard_symbol_review

先用 `q="平安银行"` 或代码片段查找最多 12 个候选。存在同名或代码歧义时应展示市场和完整代码供用户选择。
再用 `symbol="000001.SZ"` 查询。可传 `date="YYYY-MM-DD"`、日线 `release` 和 `limit`（1–250，默认 20）。
返回日线、量、MACD、估值、股本、市值、最多四期已披露财报、发布来源、`warnings` 和 `url`。
按运行复盘须同时传 `run="RR-…"` 与决策 `date`。使用服务返回的 `as_of`，不可用当日收盘或更新发布补空。
MACD 和财报是独立辅助观察。解释策略实际依据须回查运行决策证据。查看后续走势须明确分开，移除 `run` 后单独查原日线发布。

### finboard_dataset_sample

给定 `release` 及可选完整 `symbol`、含时区的 `as_of`、`limit`（1–10，默认 3），
返回字段名、释义、实际类型、单位、可见行数、真实样例及 `url`。无发布时先用目录核对字段，不能编造样例。
检查决策样例须复用原查询返回的 `as_of`。采集时间只用于追溯来源，不能充当可见时间。
对用户可直接简述截止时点、来源、复权、缺失和关键字段，或在当前研究 Web 地址后拼接返回的相对链接。

## finboard_data_catalog_* / finboard_dataset_release_*(✅ #509 只读)

全局数据目录查询,复用 `finboard_backtest.data_catalog.DataCatalogService`
(与 REST `/api/data/catalog` 同源)。**只读**:不触发 dataset_sync、不发布
数据集、不修改任何表;目录只做 DB 列投影 + 有界扫描,不加载发布 manifest。
所有分页 `limit` 服务端收敛到 1..500(默认值见各工具),`offset >= 0`。

### finboard_data_catalog_list
列出全局数据目录(数据集维度)。
- 参数:`dataset?`(bars | daily_metrics | financial_indicators |
  convertible_metrics | income_statements | balance_sheets |
  cashflow_statements | dividends | profiles | suspensions |
  equity_execution_daily | corporate_actions)/
  `status?`(usable | ingested_not_published | blocked | not_ingested |
  stale | unknown)/ `q?`(标题模糊,截断 128)/
  `limit?: int = 50`(1..500)/ `offset?: int = 0`
- 返回:`{items, total, limit, offset, generated_at}`;item 含 key/title/
  title_en/storage/publishable/status/coverage_pct/symbol_count/release/
  batch/warnings 等
- 未知 dataset / status → `invalid_argument`
- `equity_execution_daily` 和 `corporate_actions` 通过冻结发布包导入，分别保存日频执行约束和实施事件。回测的独立原价绑定与公司行动账本仍按 `verified_raw` 拒绝规则处理。

### finboard_data_catalog_presence

按单个完整标的代码反查冻结发布，作用域 `research.read`。例如 `{"code":"000001.SZ","start":"2025-01-01","end":"2025-12-31","limit":50,"offset":0}`。日期可选，使用相交筛选。结果按发布时间倒序，`coverage_pct` 是该标的在原发布中的覆盖率。检查 `warnings`，索引缺失时不得推断标的不存在。用 `finboard_data_coverage_get` 和 `finboard_dataset_release_instruments` 继续核实实际窗口、来源和复权。

### finboard_data_catalog_get
查询单个数据集的目录详情(按 dataset key,无分页)。
- 参数:`dataset: str`
- 返回:`entry` + `fields` / `field_labels`（中文释义）/ `unit_notes` / `pit_rule` / `calendar_market` /
  `adjustment` / `publishable` + 最近 `releases` / `batches` / `failures`
- 未知 dataset → `invalid_argument`

### finboard_data_coverage_get
数据集覆盖报告(默认最新可用发布,可用 release_id 指定)。
- 参数:`dataset: str` / `release_id?` / `limit?: int = 200`(1..500)
- 返回:`{dataset, denominator, release, batch, coverage_pct,
  expected_sessions, missing_sessions, symbols_with_gaps, missing_preview,
  warnings}`
- 原始利润表、资产负债表、现金流量表的 `report_period_coverage` 使用报告期。
  `symbol_average_coverage_pct` 是逐代码覆盖率的算术平均，分母为 `symbol_count`。
  `period_weighted_coverage_pct` 用 `covered_report_periods` 除以 `expected_report_periods`。
  `missing_report_periods` 与含修订的 `observation_rows` 分别计数。覆盖率字段取 0 到 1，
  分母为空时按报告期汇总覆盖率为 `null`。旧 `*_sessions` 键在这三表中仍计报告期。
- `missing_preview` 只给有缺口标的的前 `limit` 条预览(**不是全量缺口清单**)
- 发布不存在 → `not_found`;其余目录错误 → `conflict`

### finboard_dataset_release_instruments
分页查询某份研究数据发布的逐标的覆盖读模型。
- 参数:`release_id: str` / `ready?: bool` / `missing_only?: bool = false` /
  `market?` / `instrument_type?` / `q?`(代码或名称,截断 64)/
  `limit?: int = 100`(1..500)/ `offset?: int = 0`
- 返回:`{release_id, items, total, limit, offset}`;item 含 code/name/market/
  instrument_type/asset_class/coverage_pct/expected_sessions/missing_sessions/
  suspended_sessions/ready/issues 等
- 发布不存在 → `not_found`;逐标的索引不可重建 → `conflict`

### finboard_dataset_release_references
反查引用某份研究数据发布的课题 / 研究运行 / 策略规格。
- 参数:`release_id: str` / `limit?: int = 20`(1..500)
- 返回:`{release_id, items:[{kind, ref_id, status, created_at, deep_link}]}`;
  `deep_link` 为 Web 深链(无对应页面时为 null)
- 发布不存在 → `not_found`

## finboard_data_scope_*(✅ #510 只读)

统一数据范围预览:把一份 `DataScopeSpec` 解析成候选冻结发布 + 执行窗口 +
缺口 / 阻塞。**只读**:不落库、不触发同步、不发布数据集;写侧不新增工具,
提交 run 仍走 `finboard_run_queue` 的 `data_scope` + `data_scope_resolution_id`。

### finboard_data_scope_preview
预览统一数据范围(scope → release → 窗口)。
- 参数:`scope: object`(必填)/ `mode?: str = "new_spec"`
  (`new_spec` | `existing_spec`;后者必须给 `strategy_id` + `strategy_version`)/
  `strategy_id?` / `strategy_version?` / `view?: str = "summary"`
  (`summary` | `detail`)
- `scope` 形状:`{universe:{markets, asset_classes, instrument_types,
  explicit_symbols, filters:{min_listing_days, exclude_suspended,
  exclude_delisted, exclude_benchmark_only}, selection_limit},
  decision:{start, end, schedule?}, warmup_sessions, tail_sessions,
  benchmarks, datasets:{required, optional}, fields, bars_adjustment
  (qfq|hqfq|none), release_selection(auto|locked), locked_release_ids}`
- 返回:`{resolution_id(SC- 前缀), scope_checksum, selection_mode,
  resolver_version, as_of, window:{warmup_start, decision_start,
  decision_end, valuation_end, warmup_sessions, decision_sessions,
  tail_sessions, calendar_markets, calendar_source}, releases:[{artifact_id,
  dataset, role, version, checksum, reason, symbol_coverage}], universe, gaps, warnings,
  blockers}`;`view=summary` 只附 `alternative_count` /
  `affected_strategy_count`,`detail` 才回 `alternatives` /
  `affected_strategies`
- `blockers` 非空即范围不可用(如 bars 主发布缺标的 / benchmark 不在发布 /
  locked 发布不满足窗口),不要自行绕过;`warnings` 是容错项(非交易日顺延、
  预热不足、研究发布缺标的)
- `symbol_coverage` 取 `checked`、`resolved_only` 或 `not_checked`。有效标的为空时标记
  未检查。部分解析时发布理由只描述已解析范围。`gaps.missing_from_catalog` 是名册缺失
  预览，`missing_from_catalog_count` 是完整计数，`gaps.missing_in_bars` 是发布缺口预览。
- 提交 run 时把预览返回的 `resolution_id` 作为 `data_scope_resolution_id` 与同一份
  `scope` 一起回填;服务端重算比对,数据变了 → `conflict`(重新预览,不静默换最新发布)
- `resolved_count` 统计完整核验域，`preview_count` 统计回执中的样本。运行清单
  冻结完整执行域，`selection_limit` 控制预览样本数。缺必需 bars 标的或声明字段会阻塞。

## finboard_data_write_* / finboard_etf_*(✅ #137,数据准备闭环)

数据写操作工具(2 只读 + 10 写)。补全 #124 只读数据查询之外的数据准备能力,
打通「数据→因子→策略」闭环第一步:agent 能拉 K 线、发布数据集、修复质量缺陷、
同步 ETF 元数据、读写调度器配置。按客户端作用域授权。
不连 broker / 账户 / 订单 / 持仓。

任务化工具(sync_universe / bulk_download_start / quality_repair /
dataset_release_publish)登记 `queued` 任务返回 `job_id`,实际执行由 worker 消费;
进度 / 状态 / 取消统一用 `finboard_job_get(job_id)` / `finboard_job_cancel(job_id)`
轮询(#136)。idempotency_key 与 REST 语义端点完全一致,因此 agent 与 REST 提交
同一任务会命中同一 job_id。

### finboard_data_fetch **[写,同步]**
拉取单个标的的日 K 线并写入缓存(主源失败自动用备用源重试)。不进队列。
- 参数:`symbol` / `start` / `end`(ISO 日期)/ `adjust?`(默认 qfq)/ `source?`
- `source=baostock` 供沪深股票行情使用，缓存按来源隔离。显式选用该源时返回其实际拉取结果。
- 返回:`{symbol, bar_count, first_date, last_date, source, fallback_used,
  fallback_source, lifecycle_events, lifecycle_sync_failed, lifecycle_sync_error}`
- 错误:`invalid_argument`(未知行情源)/ `unavailable`(主源及备用源均不可用)

(已删 `finboard_data_fetch_all`(#392):symbols.yaml 池改由
`finboard_data_bulk_download_start` 的 `symbols` 参数承担,子集过滤语义一致)

### finboard_data_sync_universe **[写,任务化]**
登记全市场标的同步任务(akshare 发现 → 写 instruments 表),返回 202 + `job_id`。
自动包含基准指数登记(#256):`instrument_type=index`(受控登记表
`BENCHMARK_INDEX_REGISTRY`,含沪深300/中证500/中证1000/创业板指等 9 只);
#265 起同时从东财可转债一览登记 `instrument_type=convertible`
(11xxxx.SH/12xxxx.SZ,存续转债,list_date 由 convertible_profiles 回填);
#267 起同时从受控登记表登记 IF/IH/IC/IM 期货主连 `instrument_type=futures`
(market=future,主连仅研究信号/基准、不可当作可成交合约)。
- 参数:无
- 返回:`JobOut`(`kind=data_sync`)
- 进度:用 `finboard_job_wait(job_id, timeout_seconds=30)` 有界等待,超时续等同job

### finboard_data_bulk_download_start **[写,任务化]**
登记批量历史数据拉取任务(按市场/类型/交易所筛选),返回 202 + `job_id`。
- 参数:`market?`(默认 a_share;期货用 future)/ `instrument_type?`(`stock|etf|index|
  convertible|futures`;index=#256/#394 基准指数,默认源 tushare `index_daily`(
  #394 偏好,显式 `source=akshare` 选回指数接口);convertible=
  #265 转债,走 tushare `cb_daily`,akshare 源 fail-visible 拒绝;futures=
  #267/#395 期货主连与合约(如 IF0.CFFEX/IF2601.CFFEX),需配 market=future,
  #391 起默认源走 tushare `fut_daily`(与 #394 指数偏好同构:未显式声明
  source 且筛选域全为 futures 时覆盖;显式 `source=akshare` 选回新浪
  `futures_main_sina` 主连副源),主连仅研究信号/基准不可当作可成交合约;
  `source=tushare` 仅 ETF 拒绝(`tushare_scope_mismatch`),股票/转债/指数/
  期货放行)/
  `exchange?` /
  `listing_boards?` / `start?`(默认 2015-01-01)/ `source?` /
  `symbols?`(#347 子集重跑:与 market/instrument_type 过滤叠加,交集为空按
  no_instruments 拒;部分失败任务的 `error_summary` 清单可直接回填)
- 返回:`JobOut`(`kind=bulk_download`)
- 校验(#347):入队期 payload 契约(#260 风格)—— 未知 source / 非法日期 /
  tushare×etf|futures 等非法参数秒级 `invalid_argument`
- 进度:用 `finboard_job_wait(job_id, timeout_seconds=30)` 有界等待,超时续等同job(阶段如 `bulk_download:fetching`;
  部分标的失败仍 succeeded,phase 形如 `bulk_download:partial N failed`,
  失败标的与原因看 `error_summary`)

### finboard_data_quality_repair **[写,任务化]**
登记批量缓存异常 bar 修复任务(读缓存→质量检查→拉取修复→重写),返回 202 + `job_id`。
- 参数:`symbols`(标的代码列表,必填)/ `source?`(默认 akshare)/ `adjust?`(默认 qfq)
- 返回:`JobOut`(`kind=quality_repair`)
- 错误:`invalid_argument`(symbols 为空)
- 进度:用 `finboard_job_wait(job_id, timeout_seconds=30)` 有界等待,超时续等同job

### finboard_dataset_release_publish **[写,任务化 ⭐ 研究闭环关键节点]**
登记数据集冻结发布任务(原子 rename + DB 登记 + 标的资产类型校验),返回 202 + `job_id`。
成功后 `result_ref=release_id`,用 `finboard_job_get` 拿到 release_id 后再
`finboard_dataset_release_get` 查发布详情。**这是研究闭环关键节点——agent 不发布
数据集就无法排队研究运行。**
- 标的集三选一(#261,互斥,同时声明 `invalid_argument`):
  `symbols`(内联列表)/ `symbols_from_release`(复制既有可用发布的冻结标的集,
  全市场发布/跟进发布首选,免手工维护巨型清单)/ `full_market=true`
  (instruments 表全活跃标的按 kind 展开:股票单源只取 A 股股票,
  multi_asset_mixed 取股票+ETF+指数+转债(#265)+期货主连(#267),convertible_metrics
  只取转债)
- full_market 可叠加板块/交易所过滤(#385,仅该模式生效,与
  symbols/symbols_from_release 混用 `invalid_argument` code=
  `symbol_filter_requires_full_market`):`exchange?`(SSE|SZSE|BSE|CFFEX)/
  `listing_boards?`(sse_main|szse_main|star|chinext|bse|cdr;ETF/指数/转债
  恒为 unknown,过滤后想保留它们须显式含 unknown)。例:全市场股票发布剔除
  北交所 → `listing_boards=[sse_main,szse_main,star,chinext,cdr]`(不含 bse)
- 其他参数:`release_id` / `version` / `start_date` / `end_date` /
  `dataset_name?`(默认 multi_asset_daily_bars)/ `release_kind?`
  (a_share_tushare|multi_asset_mixed|daily_metrics|financial_indicators|
  convertible_metrics|income_statements|balance_sheets|cashflow_statements|
  dividends,默认 a_share_tushare)/ `source?` /
  `adjustment?`(qfq|hqfq|none,默认 qfq;研究数据发布各 kind 固定 none)/
  `required_capabilities?`
  (stock|bond|convertible|futures|etf:index|etf:cross_border|etf:commodity|etf:bond)
- 返回:`JobOut`(`kind=dataset_publish`)
- 错误:`invalid_argument`(schema 校验:release_id/version pattern、日期顺序;
  #261 来源解析:来源发布不存在 `source_release_not_found` / 不可用
  `source_release_not_usable` / 展开为空 `full_market_empty` / #385 过滤与其他
  标的来源混用 `symbol_filter_requires_full_market`)/ `conflict`(幂等冲突)
- `release_kind=daily_metrics|financial_indicators` 时从 research_* 表冻结
  基本面/财务指标发布(issue #187),与 bars 发布(dataset_release_ids 含 bars 主发布 +
  research 发布)联合供因子快照取数;schedule(data_sync)与发布任务报告缺失字段统计。
- `release_kind=income_statements|balance_sheets|cashflow_statements|dividends`
  (#397)从 research_* 表冻结利润表/资产负债表/现金流量表公告修订与分红送股
  进展(先跑 dataset_sync 同名数据集摄取);修订可见性列(announcement_date/
  update_flag/report_type/comp_type)进默认白名单。三表以较晚的实际公告日为准,
  次日零点(上海)才可见。冲突切片被质量门拒收时,任务返回
  `dataset_sync_quality_rejected`;可回查切片质量报告及同次成功的其他数据。
  只接受 A 股股票标的。FrozenReleaseProvider.fetch_income_statements /
  fetch_balance_sheets / fetch_cashflow_statements / fetch_dividends 提供
  decision_at 门控读取端(#402 C0 因子通道原料)。
- `release_kind=industry_memberships` 冻结申万行业分类版本、成员有效区间和多个同步批的可见修订。用显式 `dataset_sync.datasets=["industry_membership_history"]` 获取历史区间。`quarterly_income_statements` 拉取类型 1、2、3 后由 `release_kind=income_statements` 冻结，行业策略要求 `update_flag`。两种摄取均需限定标的和日期窗。
- `release_kind=convertible_metrics`(#265)只接受 A 股可转债标的(非转债
  `convertible_scope_violation`),从本地缓存 bars x 冻结转股价元数据
  (`convertible_metadata`)计算转股价值/转股溢价率并冻结为带日期观测;
  元数据缺失 `convertible_metadata_missing`(先跑 dataset_sync 的
  convertible_profiles)。质量报告 `convertible_instruments` 块可见转债标的数
  与评级/到期日缺失计数。

### finboard_data_config_get(只读)
查询定时任务调度器配置(读 `data_config.json`)。
- 参数:无
- 返回:`{sync_enabled, sync_time, download_enabled, download_time,
  download_lookback_days, download_markets, download_types, data_provider}`

### finboard_data_config_update **[写]**
更新定时任务调度器配置(合并写入 `data_config.json`,只更新非空字段)。
- 参数:`sync_enabled?` / `sync_time?` / `download_enabled?` / `download_time?` /
  `download_lookback_days?` / `download_markets?` / `download_types?`(均可选)
- 返回:更新后的完整配置(同 `config_get` 结构)。可带 `expected_revision`(取自上次读取的 `revision`)保存;版本变化时重读核对。

### finboard_etf_sync **[写]**
批量同步 ETF 元数据(akshare → 分类 → 写库 / 预览)。默认 `dry_run=True` 只预览。
- 参数:`dry_run?`(默认 True 只预览不写入,显式 False 才写库)/ `enrich_codes?`
  (额外拉单基金档案补充的标的列表)
- 返回:`{total, to_insert, to_update, skipped_override, needs_review,
  auto_adopted, dry_run}`
- 错误:`unavailable`(数据源依赖未安装 / 同步失败)

### finboard_etf_batch_confirm **[写]**
批量确认待复核 ETF(needs_review → manually_confirmed)。
- 参数:`codes`(ETF 代码列表,1-2000)/ `reason?`
- 返回:`{confirmed: 确认数量}`
- 错误:`invalid_argument`(codes 为空)

### finboard_etf_update **[写]**
人工修正研究用 ETF 多维分类(写审计流水,设 `manual_override=True`,后续自动同步不再覆盖)。
- 参数:`code` / `reason`(必填,变更理由)/ `execution_profile?`
  (domestic_equity_etf|cross_border_etf|bond_etf|money_market_etf|commodity_etf)/
  `underlying_market?`(domestic|hk|overseas|global)/ `strategy_type?`(index|active)/
  `underlying_index?`
- 返回:更新后的 ETF 元数据 dict(22 字段)
- 错误:`not_found`(instrument 不存在)/ `conflict`(非 ETF)

### finboard_etf_review_queue(只读)
查询 ETF 元数据待复核队列(默认查 needs_review)。
- 参数:`review_status?`(auto_adopted|needs_review|manually_confirmed|
  manually_overridden,默认 needs_review,传 None 查全部)/ `limit?`(1-2000,默认 200)
- 返回:`list[ETF 元数据 dict]`

## finboard_factor_* / finboard_feature_snapshot_*(✅ #125)

因子实验室工具(8 只读 + 4 写)。写操作按客户端作用域校验(`research.write` /
`research.run`)。

### finboard_factor_catalog
查询因子目录(三源,`source` 参数选择,#427):`source` 缺省或 `"lab"` =
实验室混合目录——builtin(当前注册的 alpha/risk/market_input 因子)+
user_defined(沙箱执行的自定义因子,#217)。
**builtin 目录(#214 起)是因子定义的唯一事实来源**——v1 选股规则目录
(`finboard_data.factors.FACTOR_CATALOG`,8 因子)逐字段从这里投影生成,
selection 可用因子集 = 其子集(market_cap/pb/turnover_rate/momentum/
volatility_20d/roe/gross_profit_margin/revenue_yoy)。
user_defined 条目来自 `research_code_artifacts`(kind=factor),标注
artifact commit、status 与 promotion_status;引用名为 `u_<artifact_name>`,**仅
status=active 且 promotion_status=passed 可被规格引用**(retired/未晋级后入队秒级拒绝),观测来自
`finboard_research_code_run` 落库的快照。
`source="predefined"` = 平台预置因子只读目录(#427,与注册表实时同构;
批次 6/#429 起 260+ 条,覆盖量价/动量/换手/质量/价值/风险/规模/市场回归/
三表等家族;全量清单对账见 `docs/research/predefined-factor-mapping.md`;
同构摘要 name/family/direction/signal_eligible/title(截断 120 字符)/window/
min_history_bars)——「公式即代码」的平台可信因子,**引用名 = `p_<name>`**
(与用户因子 `u_` 对称),消费路径 = `finboard_factor_series_build`
(kind=predefined_factor)按 name 批量构建序列后在策略规格中以 `p_<name>` 引用。
- 参数:`role?: str`(alpha|risk|market_input,仅过滤 builtin)、
  `include_user_defined?: bool = true`、
  `source?: "lab" | "predefined" | null`(缺省 = lab 语义,现状零变化)
- 返回:`list[{name, origin: builtin|user_defined|predefined, version, role, ...}]`;
  user_defined 条目另含 `{artifact_name, status, commit, artifact_id,
  code_checksum, created_at, note}`;predefined 条目不含 version/role
  (预置因子无 artifact 版本,family 承担分组)。
- builtin 部分无 DB 依赖;user_defined 查 `research_code_artifacts` 表;
  predefined 无 DB 依赖(内存注册表投影)。

### finboard_feature_snapshot_list
列出特征快照(版本化、时点化、不可变)。**默认 header-only(#309)**:
不含 observations 逐条值——大快照单条可达 MB 级,默认全量会被 MCP 客户端截断。
- 参数:`dataset_release_id?: str`、
  `source_run_id?: str`(按产出 run 精确过滤,**RCR→快照映射一条查询完成**,
  替代逐个单查)、`include_observations?: bool = false`(显式 true 才返回
  完整 observations,旧行为,响应大)、`limit?: int = 100`
- 返回(header):`list[{snapshot_id, dataset_release_id, source_run_id,
  decision_at, published_at, framework_version, feature_names, symbol_count,
  observation_count, code_version, checksum, ...}]`
  (include_observations=true 时每条另含 observations)

### finboard_feature_snapshot_get
查询单个特征快照详情(含完整 observations 因子值;list 瘦身后取全量的常规路径)。
- 参数:`snapshot_id: str`
- 返回:`{snapshot_id, ..., observations, checksum}`;未找到返回 `not_found`。

### finboard_feature_snapshot_create **[写]**
同步构建并发布价格特征快照(从冻结数据发布计算因子值)。
- 参数:`dataset_release_id: str`、`decision_at: str`(ISO datetime,必须在发布范围内)
- 写操作需要对应客户端作用域。大发布建议用异步 `job_start`。
- 返回:`{snapshot_id, ..., observations, checksum}`

### finboard_feature_snapshot_job_start **[写]**
异步登记特征快照计算任务到统一 `background_jobs` 队列(issue #136/#144 适配,
由独立 worker 消费,不再进程内执行)。
- 参数:同 `feature_snapshot_create`
- 返回:`JobOut`(`job_id, status=queued, progress_done/total, phase, result_ref, ...`)
- 轮询模式:调用后用 `feature_snapshot_job_status(job_id)` 或
  `finboard_job_get(job_id)` 查询,直到 succeeded(`result_ref=snapshot_id`)
  或 failed(含 `error_*`)。
- worker 单并发保证同一时刻只一个 feature_snapshot 任务;幂等冲突返回 `conflict`。

### finboard_feature_snapshot_job_status
查询特征快照任务进度(读持久化 `background_jobs` 表)。
- 参数:`job_id: str`
- 返回:`JobOut`(`status/progress_done/progress_total/phase/result_ref(=snapshot_id)/
  error_code/error_summary`);未找到返回 `not_found`。
- 等价于 `finboard_job_get(job_id)`,保留语义化命名。

### finboard_factor_signal_list
列出因子信号(版本化、带研究状态)。
- 参数:`factor_name?: str`、`research_status?: str`(hypothesis|validated_oos|rejected)、`limit?: int = 100`
- 返回:`list[{signal_id, factor_name, factor_version, feature_snapshot_id, research_status, items, validation_experiment_id, ...}]`

### finboard_factor_signal_get
查询单个因子信号详情(含完整 items 逐标的信号)。
- 参数:`signal_id: str`
- 返回:`{signal_id, ..., items, checksum}`;未找到返回 `not_found`。

### finboard_factor_experiment_list
列出因子实验(冻结、带状态机和验证终态)。
- 参数:`status?: str`、`comparison_group?: str`、`limit?: int = 100`
- 返回:`list[{experiment_id, hypothesis, factor_names, plan, status, validation_experiment_id, result, failure_reason, ...}]`

### finboard_factor_experiment_get
查询单个因子实验详情(含 plan/result/failure_reason)。
- 参数:`experiment_id: str`
- 返回:`{experiment_id, ..., plan, result}`;未找到返回 `not_found`。

### finboard_factor_experiment_create **[写]**
冻结因子实验注册(不启动回测/模拟盘)。
- 参数:`hypothesis: str`、`factor_names: list[str]`、`dataset_release_id: str`、`feature_snapshot_id: str`、`plan: {in_sample_start, in_sample_end, oos_start, oos_end, trial_budget, benchmark_symbol, transaction_cost_bps, quantiles?}`、`comparison_group: str`、`validation_experiment_id?: str`
- snapshot 与 release 必须匹配,否则 `conflict`。
- 返回:`{experiment_id, ..., status: hypothesis}`

### finboard_factor_experiment_sync_validation **[写]**
同步因子实验的 #57 机器验证终态(不接受调用者传入 passed_oos)。
- 参数:`experiment_id: str`
- 读取绑定的 validation_experiment_id 的 trial 结果,推进状态机。
- 返回:`{experiment_id, ..., status, result?}`;冲突返回 `conflict`。

## finboard_validation_experiment_*(✅ #138 + #233)

#57 机器验证实验(OOS 样本外验证)元数据 CRUD + 执行入队,暴露 REST
`/api/research/experiments` 的 6 个端点。与因子实验(登记簿)是**两套独立但
耦合的系统**:因子实验通过 `validation_experiment_id` 引用本批工具创建的 #57
实验,再经 `finboard_factor_experiment_sync_validation` 同步终态,补齐 OOS
过拟合控制闭环。实验执行(#233)经 `finboard_validation_experiment_run`
任务化:`kind=validation_experiment` 后台任务由 worker 单并发执行
ValidationRunner(IS → walk-forward → 一次性揭盲),`finboard_job_get`
轮询(result_ref=experiment_id;validated_oos → succeeded,rejected → failed
附阈值原因)。按客户端作用域授权。

**结论语义(#310)**:list/get 返回派生 `oos_outcome`
(supported|not_supported|inconclusive)—— `validated_oos` 只代表 **OOS
流程完成**,不代表**假设获支持**:#245 决策 A(screen 门取 abs(rank_ic))下
best trial OOS 被拒不阻止揭盲,此时 status=validated_oos 而
oos_outcome=not_supported;全 trial OOS 被拒仍揭盲时打具名 WARNING
`unseal_with_rejected_trials` 并写入实验 notes(明示 final test 揭盲机会
消耗在被拒配置上),不硬阻断、状态机与揭盲一次性语义零变化。解读规则:
supported=best trial OOS 门过且揭盲达标;not_supported=best trial OOS 被
拒或揭盲未达标;inconclusive=无 trial / OOS 无可判定证据 / 流程未走完。
晋级证据 `gates.validation.oos_outcome` 同步携带该字段。

### finboard_validation_experiment_create **[写]**
创建 #57 机器验证实验 —— 假设 / 计划 / 门一次性冻结(创建后 hypothesis
不可修改,变更需新建实验并设 `supersedes_id`)。
- 参数:
  - `hypothesis: str`(≥10 字符)
  - `version_stamp: {matching_model_version, asset_rules_version,
    strategy_kind}`(必填);`factor_version?`、`dataset_versions?`、
    `selection_config?`
  - `plan: {mode(rolling|expanding), train_start, train_end,
    validation_start, validation_end, test_start, test_end}`(必填);
    `train_window_days?=504`、`test_window_days?=63`、`step_days?=63`、
    `trial_budget?=50`、`random_seed?=0`、`benchmark_symbol?`
  - `thresholds?: {min_in_sample_sharpe?=1.0, min_oos_sharpe?=0.5,
    max_oos_drawdown?=0.25, min_oos_calmar?=0.5,
    min_oos_information_ratio?=0.0, max_param_sensitivity_sharpe_drop?=0.5,
    min_pbo_pass?=True, max_pbo?=0.5, min_deflated_sharpe?=0.0,
    min_probabilistic_sharpe?=0.95}`
  - `robustness?: {neighbourhood_steps?=5, neighbourhood_relative_step?=0.1,
    cost_multipliers?=[1.0,2.0,3.0], slippage_stress_bps?=[0,5,10,20],
    execution_delay_bars?=[1,2],
    stress_phases?=[2018-Q4,2020-Q1,2022-Q1,2024-Q1]}`
  - `strategy_params_space?: dict`、`supersedes_id?: str`、`notes?: str`
- 返回:`{experiment_id, hypothesis, version_checksum, plan, thresholds,
  robustness, status: hypothesis, trials_used: 0, ...}`
- 错误:`invalid_argument`(schema 不完整 / 计划日期非法 / 假设过短)

### finboard_validation_experiment_list
列出 #57 机器验证实验(可选按状态过滤)。
- 参数:`status?: str`(hypothesis|in_sample|validated_oos|rejected|superseded)、
  `limit?: int = 100`
- 返回:`list[{experiment_id, hypothesis, version_checksum, plan, thresholds,
  robustness, status, trials_used, final_test_unsealed, oos_outcome(#310),
  ...}]`
- 错误:`invalid_argument`(非法状态)

### finboard_validation_experiment_get
查询单个 #57 验证实验详情 + **全部 trial(包括 FAILED / REJECTED —— 多重试验
修正需要真实试验总数)**。
- 参数:`experiment_id: str`
- 返回:`{experiment_id, ..., oos_outcome(#310: 派生结论语义,validated_oos
  也可能是 not_supported), trials: [{trial_id, trial_index, parameters,
  status, failure_reason, ...}]}`;未找到返回 `not_found`。

### finboard_validation_experiment_reject **[写]**
主动拒绝 #57 实验(设置 REJECTED + 原因,不可回退)。
- 参数:`experiment_id: str`、`reason: str`(不能为空)
- 返回:更新后的实验;`validated_oos` / `superseded` 终态不可拒绝 →
  `conflict`(409 语义);未找到 → `not_found`。

### finboard_validation_experiment_add_trial **[写]**
手动登记一次 trial(不通过 runner 自动跑;外部 worker / CLI 跑完回测后回写
结果,失败也算试验)。
- 参数:`experiment_id: str`、`parameters: dict`、
  `status?: str = "candidate"`(candidate|running|selected|rejected|failed|
  skipped)、`failure_reason?: str`
- 返回:`{trial_id(前缀 {experiment_id}-mcp-), trial_index, parameters,
  status, ...}`;预算耗尽或终态实验 → `conflict`(409 语义);未找到 →
  `not_found`。

### finboard_validation_experiment_delete **[写]**
删除 #57 实验(级联删除全部 trial,不可恢复)。
- 参数:`experiment_id: str`
- 返回:`{deleted: true, experiment_id}`;未找到返回 `not_found`。

### finboard_validation_experiment_run **[写]**(✅ #233)
入队执行 #57 实验:`kind=validation_experiment` 后台任务(worker 单并发)。
按冻结计划跑 IS 参数搜索(`strategy_params_space` 网格)→ walk-forward OOS
(稳健性 + DSR/PSR/PBO)→ **一次性揭盲最终测试集**;逐 trial 落库(失败也算
试验),断点续跑不重复计数;揭盲不可重做(终态后重复执行秒级拒绝)。
- 参数:`experiment_id: str`、`idempotency_key?: str`(默认
  `validation_experiment:<experiment_id>`)、`requested_by?: str`(默认
  `agent:mcp`)
- 返回:`{job_id, kind, experiment_id, status, created, idempotency_key,
  detail_hint}`;`finboard_job_wait` 有界等待,超时续等同job
- 前置:实验的 `version_stamp.selection_config` 须声明
  `validation_trial_runner: {strategy, symbols, provider?, params?, capital?}`
  (注册表策略回测;capital 必须为数值 int/float/数字字符串,params 必须为对象,
  strategy 必须是注册表策略名;缺省执行期报 `trial_runner_unconfigured`,
  声明了但配置不合法在首个 trial 前报 `trial_runner_invalid_config`)
- 错误:不存在 `not_found`;终态 / 已揭盲 `conflict`(揭盲不可重做);
  预算耗尽 `invalid_argument`;执行意外中断 `experiment_execution_failed`
  (实验状态保留,修复后可重新入队断点续跑)
- 场景:#219 晋级链的 OOS 门入口 —— 完成后把 experiment_id 传给
  `finboard_research_code_promote`

## finboard_strategy_* / finboard_preset_*(✅ #126)

策略规格工具(8 只读 + 8 写)。无代码版本化规格生命周期,写操作需要对应客户端作用域。**不接受 Python 源码 / 模块路径 / 可执行表达式**——
规格由白名单组件组合而成,经 Pydantic schema 与编译器双重校验。

### finboard_strategy_registry
查询策略规格注册表(可用策略 kind / 特征源 / 算子 / 生命周期阶段)。
- 参数:无
- 返回:`{strategies, feature_sources, operators, lifecycle_stages,
  publication_starts_run: false, accepts_python: false}`
- 无 DB 依赖。

### finboard_strategy_template
生成指定 kind 的策略规格模板(无代码起点)。
- 参数:`kind: str`、`strategy_id: str`、`dataset_release_ids: list[str]`
- 返回:完整 `ResearchStrategySpec` payload;未知 kind → `invalid_argument`
- `user_code` 用手工规格声明 `strategy_kind=user_code` 和 `code_artifact={name, commit}`，再调用 `finboard_strategy_validate`。

### finboard_strategy_list
列出策略规格(每个 strategy_id 的最新版本)。
- 参数:`limit?: int = 100`
- 返回:`list[{strategy_id, version, status, checksum, spec, ...}]`

### finboard_strategy_history
查询指定策略的全部版本历史。
- 参数:`strategy_id: str`
- 返回:`list[版本]`;策略不存在 → `not_found`

### finboard_strategy_version_get
查询单个版本详情。
- 参数:`strategy_id: str`、`version: int`
- 返回:`{strategy_id, version, ..., spec, checksum}`;未找到 → `not_found`

### finboard_strategy_diff
计算两个版本间的结构化 diff。
- 参数:`strategy_id: str`、`from_version: int`、`to_version: int`
- 返回:`{strategy_id, from_version, to_version, changes: [{path, before, after}]}`;
  版本不存在 → `not_found`

### finboard_preset_list
列出全部策略参数预设(内置策略 kind 的已保存参数组合)。
- 参数:无
- 返回:`list[{id, name, strategy, params, selection, created_at, updated_at}]`

### finboard_preset_get
查询单个策略参数预设。
- 参数:`preset_id: int`
- 返回:预设 dict;未找到 → `not_found`

### finboard_strategy_validate **[纯计算]**
纯计算:编译/校验策略规格,**不持久化**。agent 反复修改规格 → validate 预览 →
满意后 `draft_create`。
- 参数:`spec: dict`、`disabled_factors?: list[str]`
- 返回:`{valid, checksum, feature_order, required_factor_sources,
  required_datasets, dataset_release_ids, lifecycle_stages, can_execute,
  universe_precheck, user_factor_anchor_warnings}`
  - `universe_precheck`(issue #186/#213):`{total_candidates, included, excluded,
    is_empty, excluded_by_condition, missing_fields, warnings, explicit_total,
    explicit_missing}`,来自主数据发布 instruments 的静态评估 ——
    - 评估域(#254):声明 `universe.explicit_symbols` 时只评估 explicit ∩
      发布标的,`total_candidates` 即交集规模(不再对全市场产出
      `not_in_explicit_symbols` 噪音);声明但发布中缺失的标的计进
      `explicit_missing` 并发 `universe_explicit_symbol_missing` warning ——
      全部缺失时 `is_empty=true`,入队必然秒级失败;
    - `warnings` 是具名过滤降级提示(filter 依赖字段缺失):如
      `universe_listing_days_unavailable`(min_listing_days 依赖 list_date,
      发布 list_date 全空 → 将过滤全部标的)、`universe_delist_metadata_unavailable`
      (exclude_delisted 无 delist_date)、`universe_st_pit_approximate`
      (exclude_st 名称历史不覆盖决策日,回退当前名称近似判定)、
      `universe_st_filter_inactive`(exclude_st 无名称数据,ST 过滤不生效)、
      `universe_average_amount_unavailable`(min_average_amount 无
      average_amount 特征)、`universe_market_cap_unavailable`
      (min/max_market_cap 无 market_cap 特征——附 daily_metrics 研究发布
      或含 market_cap 观测的因子快照即可解析)、
      `universe_required_field_unavailable` / `universe_ranking_field_unavailable`
      (required_data_fields / ranking.field 无数据源);
    - universe 支持 `min_market_cap`/`max_market_cap`(人民币元,中小盘/大盘
      池过滤,取 daily_metrics 的 market_cap 特征观测);exclude_st 按发布
      instruments 名称历史在决策日 PIT 判定(issue #213);
    - `is_empty=true` 时入队必然秒级失败,先修复元数据(如 data_sync profiles
      回填 list_date)或放宽过滤再入队。
  - `user_factor_anchor_warnings`(issue #355,不阻断,全匹配为空列表):
    规格引用的 u_ 用户因子存在既有沙箱快照、其锚定发布 ⊄ 本次
    `dataset_release_ids` 时逐因子具名提示
    (`{code: "user_factor_anchor_mismatch", factor_name, run_id, snapshot_id,
    anchored_release_ids, missing_release_ids, message}`)—— 直接引用该快照
    入队将被 `snapshot_anchor_mismatch` 秒拒;先按提示二选一:(a) 把缺失
    发布一并加入 dataset_release_ids;(b) 对新 bars 发布重算
    (`finboard_research_code_run` → 质量门 → 新快照)后引用。
    典型触发:更换 bars 主发布后引用旧快照的所有 run。

### finboard_strategy_draft_create **[写]**
保存策略规格草稿版本(change_type=create,首版本)。
- 参数:`spec: dict`、`expected_version?: int`
- 先 validate 再持久化;版本冲突 → `conflict`
- 返回精简回执(#206):`{strategy_id, version, status, checksum, created_at,
  view: "ack", detail_hint}` —— 完整 spec 走 `finboard_strategy_version_get`

### finboard_strategy_supersede **[写]**
为已存在的策略创建后继草稿(change_type=supersede)。
- 参数:`strategy_id: str`、`spec: dict`、`expected_version: int`
- path strategy_id 必须与 spec.strategy_id 一致,否则 `invalid_argument`

### finboard_strategy_publish **[写]**
发布策略规格的指定版本(draft→published)。
- 参数:`strategy_id: str`、`version: int`、`expected_version: int`
- 发布前重新编译校验;版本不存在 → `not_found`,状态转换非法 → `conflict`
- 返回精简回执(#206,同 draft_create 形态);完整 spec 走 version_get

### finboard_strategy_rollback **[写]**
回滚策略规格到指定目标版本(change_type=rollback)。
- 参数:`strategy_id: str`、`target_version: int`、`expected_version: int`
- 回滚前重新编译校验目标;目标不存在 → `not_found`

### finboard_preset_create **[写]**
创建策略参数预设(参数经对应策略 params_model 校验)。
- 参数:`name: str`、`strategy: str`、`params?: dict`、`selection?: dict`
- 名称唯一;冲突 → `conflict`;未知 kind / 参数非法 → `invalid_argument`

### finboard_preset_update **[写]**
更新策略参数预设(仅传入字段更新)。
- 参数:`preset_id: int`、`name?`、`strategy?`、`params?`、`selection?`
- 预设不存在 → `not_found`;名称冲突 → `conflict`

### finboard_preset_delete **[写]**
删除策略参数预设。
- 参数:`preset_id: int`
- 返回:`{deleted: true, preset_id}`;未找到 → `not_found`

## finboard_backtest_*(✅ #127 + #174 + #175)

回测引擎(行情回放 + 纸面撮合)。复用 `BacktestEngine` +
`BacktestRunRepository` + `list_strategy_definitions`;已发布规格回测走
research_run 管线轻路由(#174)。

### finboard_backtest_strategy_list(只读)
列出回测双入口(issue #174):
- 参数:无
- 返回:`{builtin_strategies: list[{kind, name, description, supports_backtest,
  params: [...]}], published_specs: list[{strategy_id, strategy_kind, name,
  status, version, version_count, execution_hint}], execution_note: str}`
- 内置策略中仅 `ma_cross` 支持事件驱动回测(`supports_backtest=true`);
  `published_specs` 是已发布研究策略规格(走 research_run 管线,不是
  事件驱动引擎),`execution_hint` 给出直达入口

### finboard_backtest_run **[写]**

读探索回测结果时，`metrics.win_rate_version=fifo_symbol_net_v2` 表示按标的、买入先后顺序配对。
同时给出 `profitable_pairs/realized_pairs`。部分平仓匹配的每个成交片段计一次，佣金与税按原始数量分摊，
成交价已含滑点。未平仓部分不计，无样本 `win_rate=null`。无版本的历史值未扣费，可能跨标的错配，
保留原始记录并避免和新版排名比较。该统计不能用作未来涨幅、目标价命中率或样本外验证结论。
双形态(二选一,互斥,同时给出报 `invalid_argument`):
- **形态 1(strategy)**:事件驱动回测(纸面撮合,**不发真实订单**),默认同步
  返回 metrics/equity/fills 并落库。**同步形态只适用于小规模**(数只标的 x 短
  区间,总工作量 ≲ 阈值);大任务必须异步,否则 MCP 客户端会 30s 超时后响应
  丢失(服务端继续跑完落库,只能事后查 history)。**issue #189**:
  `run_async: bool | None = None`——`true` 强制入队 `kind=backtest_run` 后台
  任务返回 job_id、`false` 强制同步、省略时按估算工作量「标的不数 x 交易日」
  自动切换(≥ `backtest_auto_async_symbol_days`(settings,默认 15000,0=关闭
  自动切换)即异步)。异步任务用 `finboard_job_wait(job_id, timeout_seconds=30)` 有界等待,超时续等同job:成功后
  `result_ref=str(run_id)`,再用 `finboard_backtest_history_get(run_id)` 查完整
  结果。`async_mode` 返回 explicit / auto_threshold 便于核对决策。
  - 参数:`strategy: str`、`symbols: list[str]`、`start: str`、`end: str`、
    `capital: str = "100000"`、`adjust: str = "qfq"`、`params: dict`、
    `selection: dict`、`commission_rate: str`、`commission_min: str`、
    `stamp_tax_rate: str`、`slippage_bps: str`、
    `benchmark_symbol: str | None = None`(issue #184:显式基准标的代码,如
    `000300.SH`,指数日线自动走 akshare 指数接口,引擎单独拉取基准 bars 计算
    `benchmark_return`/`excess_return`;基准缺失时
    `benchmark_return`/`excess_return` 为 null)、
    `equity_mode: str = "summary"`(summary 降采样到 max_points 个关键点,首末
    点保留;full 返回完整曲线)、`max_points: int = 200`、
    `selection_snapshots: str = "none"`(issue #258:逐决策选股快照裁剪,
    `none` 默认不返回快照列表只回 `selection_snapshot_count`;`summary` 为
    每期决策时点+状态+`selected_symbol_count` 投影;`full` 才回全量列表——
    带 selection 的 run 此字段是单次响应 MB 级的主膨胀点,要审计具体选了哪些
    标的时才传 full)、
    `run_async: bool | None = None`(issue #189)、
    `requested_by: str | None = None`(异步任务归属,默认 agent:mcp:backtest_run)
  - `selection.factor_version` 仅支持 `"v1"`(**选股规则版本**);`"v2"` 等会报
    「不支持的 factor_version」错误并列出合法值。可用因子集见
    `finboard_factor_catalog`(v1 选股目录是其投影子集,#214)。特征快照的
    `framework_version` 是另一契约字段,不传给 selection
  - `selection.inputs_mode`(#173):
    - `research_db`(默认):从 research 数据表读 profile/daily_metrics/
      financial_indicators/industry_memberships。**必需数据集批次未发布时
      入队秒级拒绝(#255)**:`dataset_unpublished:{dataset}` 具名
      `invalid_argument`(摄取 ≠ 发布——`dataset_sync` 质量门通过才
      自动发布;发布状态核验 SQL 与修复步骤见 `docs/research/data-ops.md`);
      执行端(grid 旁路)由 worker 以 `selection_dataset_unpublished` 具名拒绝
    - `bars`:纯价格因子(momentum/volatility_20d)从回测行情计算,不要求
      daily_metrics 发布;dataset 未发布降级为 snapshot warnings,不整日
      SKIPPED;ST/上市天数过滤在 instrument_profiles 缺失时降级不生效
    - `snapshot`:因子值直接来自冻结 FeatureSnapshot,需 `snapshot_ids:
      list[str]`;观测按 available_at <= decision_at 过滤
  - **selection_diagnostics(#255)**:selection 启用时 metrics 附带逐期诊断
    `{total_snapshots, published_snapshots, skipped_snapshots, skip_reasons,
    selection_pool_ever_active, zero_trading_suspected?}`——整期 SKIPPED 的
    0 交易 run 在 summary/诊断中显式标注,不再伪装成功
  - 返回:`{run_id, metrics, equity_curve, equity_point_count, fills, summary,
    selection_snapshots(默认 none 不回,#258;full 时 snapshot 含 warnings
    降级提示), selection_snapshot_count, ...}`(同步;
    metrics 里 sharpe_ratio=主口径 rf=3%/ddof=0,sharpe_rf0=rf=0 对照口径
    ddof=1,risk_free_annual=实际 rf;与 research_run 报告同屏比较 Sharpe 用
    sharpe_rf0 —— issue #262;`benchmark_source`=基准曲线实际来源
    `explicit_symbol:<code>` / `equal_weight_selection_pool`(选股启用时按每期
    选股结果动态等权,#254)/ `equal_weight_static_pool` / `first_symbol`,
    回退来源可见);
  - **timing(#285)**:metrics.timing =
    `{total_elapsed_seconds, data_load_elapsed_seconds, parquet_reads
    {read_ops, read_elapsed_ms, read_bytes, ops_by_entry}}` —— job 级分段
    耗时,判定「慢在 IO 还是计算」;research_run 侧 `finboard_run_get` 的
    result.timing 另有 `decision_load_elapsed_seconds` /
    `decision_execute`(count/min/avg/max + slowest_decision_date)/
    `report_elapsed_seconds`。纯可观测性,不参与任何 checksum;
    异步返回 `{job_id, status, created, idempotency_key, async_mode,
    symbol_days_estimate, auto_async_threshold, execution_path}`
  - `fills[].date` = 该笔成交实际发生的交易日(issue #205 起);此前旧记录
    是任务运行日,按 `created_at` 区分,勿混排分析
- **形态 2(strategy_spec)**:按已发布规格路由入队 research_run 管线(issue
  #174),不阻塞等待完成。
  - 参数:`strategy_spec: {strategy_id: str, version: int}`、
    `queue_payload: dict`(与 `finboard_run_queue` payload 同构,不含
    strategy_id/strategy_version;必填 idempotency_key /
    dataset_release_ids / code_version / initial_capital / requested_by;
    `queue_payload.parameters` 声明 `decision_schedule`(四频 + custom)时为多期再平衡回放,#183/#361)
  - 校验:规格版本存在且 `status == "published"`,否则 `invalid_argument`;
    入队时同样做 universe 候选池非空预检(issue #186,与 run_queue 一致),
    空池秒级 `invalid_argument` 并附排除统计与缺失字段
  - 返回:`{run_id, job_id, status, strategy_id, strategy_kind,
    execution_mode, manifest_checksum, execution_path}` —— 已入队异步执行,用
    `finboard_job_wait` 有界等待或按需 `finboard_run_get` 查进度;`execution_mode` 为
    single_shot(默认)或 multi_period(#183,报告含 annualized_return 与
    全区间每日 equity_curve)
  - 研究运行按冻结的 `benchmark_config.symbol` 计算 `benchmark_return` 和
    `excess_return`。新提交的显式基准须在预检通过行情校验。查询历史运行时，
    缺行情且没有冻结手动收益的结果会给出空指标与具名 warning。
    基准标的必须**在同一个 bars 主发布内**(#256:
    manifest 只允许一个 bars 发布;先用 data_sync 登记指数 →
    bulk_download_start(instrument_type=index)拉指数日线 → 发布
    multi_asset_mixed 时把指数代码一并放进 symbols)。指数自动不进候选池
    (只做基准数据,不可撮合,#256)
- 错误:`invalid_argument`(互斥 / 规格不存在 / 未发布 / 参数校验失败 /
  equity_mode 非法 / snapshot 模式缺 snapshot_ids)、`permission_denied`
  (只读模式)、`conflict`(异步重复 idempotency_key)、`unavailable`
  (同步数据源连接错误;异步任务的数据源失败在 job 的 error_code/error_summary)

### finboard_backtest_history_list(只读)
列出最近回测历史记录(摘要,不含完整 equity/fills)。
- 参数:`limit?: int = 50`
- 返回:`list[{id, strategy, symbols(前 10 只,#206), symbol_count, start,
  end, capital, metrics, ...}]`

### finboard_backtest_history_get(只读)
可选 `include_performance=true` 读取 `performance`。使用历史全量曲线计算后再对传输曲线降采样。核对实际 `benchmark.source`、`period`、`years`、`trailing_12m`、`previous_12m` 和 `cash_returns`。短历史、基准缺失或日期不齐需说明原因，不填零。
查询单条回测历史详情(equity 默认降采样,fills 分页,选股快照默认不回)。
- 参数:`run_id: int`、`equity_mode: str = "summary"`、`max_points: int = 200`、
  `fills_limit: int | None = 200`(默认有界 200 条,#206;`null` 返回全部)、
  `fills_offset: int = 0`、
  `selection_snapshots: str = "none"`(issue #258:`none` 默认不返回逐决策
  选股快照只回 `selection_snapshot_count`——带 selection 的 run 此字段是
  单次响应 MB 级的主膨胀点;`summary` 为每期决策时点+状态+
  `selected_symbol_count` 投影;`full` 才回全量,审计具体选了哪些标的时用)
- 返回:`{id, ..., equity_curve, equity_point_count, fills, fills_total,
  fills_offset, summary, selection_snapshots, selection_snapshot_count, ...}`
  (symbols 全量,列表才有预览;
  metrics 含 sharpe_ratio/sharpe_rf0/risk_free_annual 双口径标注,#262)
- 错误:`not_found`、`invalid_argument`(equity_mode / selection_snapshots 非法)

### finboard_backtest_history_delete **[写]**
删除一条回测历史记录。
- 参数:`run_id: int`
- 返回:`{run_id, deleted: true}`
- 错误:`permission_denied`(只读模式)、`not_found`

### finboard_backtest_grid_submit **[写]**
批量参数网格回测提交(issue #175):一次提交 N 组参数,逐组合展开 + 上限封顶
+ 参数校验后,各登记一个 `kind=backtest_run` 后台任务(网格定义与任务**同一
事务**落库,全有或全无),返回 grid_id + job 指针,异步执行。支撑「合理实验」:
一个假设下多组参数对比择优,替代逐个手跑再人工对比。
- 参数:
  - 公共:`strategy: str`、`symbols: list[str]`、`start/end: str`(ISO 日期)、
    `capital: str = "100000"`、`adjust: str = "qfq"`、`params?: dict`(公共参数,
    被组合覆盖)、`selection?: dict`(基础选股配置,被 selection_grid 覆盖)、
    `commission_rate/commission_min/stamp_tax_rate/slippage_bps: str`
  - params 组合维度(二选一,互斥):
    - `params_list: list[dict]`(显式列表,每个元素是一组覆盖参数,优先)
    - `params_grid: dict[str, list]`(笛卡尔积 `{字段: 值列表}`,跨字段全组合;
      展开后总数受上限约束)
  - selection 组合维度(#259):`selection_grid: dict[str, list]`(选股维度
    笛卡尔积 `{selection字段: 值列表}`,如 `ranking_factor`/`momentum_lookback`/
    `max_symbols`,字段名同 `FactorSelectionParams`;与 params 侧做笛卡尔积,
    也可**单独使用**做纯选股扫描——如因子×窗口
    `{"ranking_factor": ["momentum", "pb"], "momentum_lookback": [20, 60]}`);
    逐组合 selection 过 `FactorSelectionParams` 校验,非法组合具名
    `invalid_argument` 不落库不入队
  - 三者(params_list / params_grid / selection_grid)至少提供一个;总组合数
    = params 覆盖 × selection 覆盖
  - `max_combos: int = 20`(组合数上限,硬上限 50,超限 `invalid_argument`,
    防误操作打爆队列)、`grid_idempotency_key: str`(幂等键,≥8 字符,重提交
    返回同一网格 created=false;组合定义不同 → conflict)、`requested_by: str`
- 校验:未知策略 / `supports_backtest=false` / 任一组合参数非法 / selection
  (基础或任一组合)非法 / 日期非法 → `invalid_argument`,不落库不入队
- 返回:`{grid_id, created, strategy, symbols, start, end, capital, adjust,
  combo_count, max_combos, jobs: [{combo_index, label, job_id, params,
  selection?}], polling_note}`(组合携带 selection 覆盖时 jobs/落库 combos
  才含 selection 键;label 在有 selection 覆盖时为 `{params, selection}`
  结构化差异 JSON,无则与历史扁平格式一致)
- 错误:`permission_denied`(只读模式)、`invalid_argument`(形态互斥/上限/
  参数校验)、`conflict`(幂等冲突 / 并发冲突)
- 完成后用 `finboard_backtest_grid_get(grid_id)` 查询聚合对比表,或
  `finboard_job_get(job_id)` 逐任务查询

### finboard_backtest_grid_get(只读)
查询批量参数网格回测的聚合对比表(issue #175):
- 参数:`grid_id: str`、`equity_mode: str = "none"`(**默认不返回 equity 曲线**,
  只保留 `equity_point_count` 点数提示,响应最轻;`summary` 降采样到
  max_points 个关键点,首末点保留;`full` 返回完整曲线;复用 #172 形态 +
  #190 默认响应瘦身)、`max_points: int = 200`
- 返回:
  - 网格元信息(公共字段 strategy/symbols/start/end/capital/adjust/params=
    base_params/selection=基础选股配置 在头部只出现一次,#206/#259;combo
    完整参数 = params/selection + label 的覆盖差异)+ `complete: bool`
    (全部组合到终态)/ `completed_count` /
    `pending_count` / `failed_count`
  - `metric_fields: list[str]`(指标矩阵列:收益/年化/夏普/回撤/胜率/换手/超额/
    费用等,按规范顺序;Sharpe 口径见下方「绩效指标口径」)
  - `combos: list[{combo_index, label, job_id, job_status, run_id?,
    metrics?, equity_curve?(仅显式 equity_mode 时返回), equity_point_count?,
    rank?{指标: 竞争排名,同值
    同排名}, best?{指标: 是否最优}}]`(成功组合带指标矩阵 + 排名 + 最优标注;
    未到终态组合只有 job_status;组合的 params/selection 覆盖差异都由 label
    承载,含 selection 覆盖时 label 为 `{params, selection}` 结构 JSON)
  - `ranking: {指标: {combo_index, label, value}}`(每关键指标最优组合;
    全部「越高越好」,max_drawdown 为负值越高=回撤越小)
  - `failures: list[{combo_index, label, job_id, job_status, error_code,
    error_summary}]`(失败/取消/中断/产物缺失的组合**带错误码单列**,不影响
    成功组合返回)
- 错误:`not_found`(网格不存在)、`invalid_argument`(equity_mode 非法)
- 部分失败不吞错;`complete=false` 时稍后重试;多组合对比择优默认不传
  equity_mode(避免 9 组合 x 200 点 ~100-200KB 响应被截断),确需曲线再显式请求

## finboard_sim_*(✅ #127 + #139)

持久化模拟盘(独立 `simulation_*` 表,`SIM-` ID)。复用 `SimulationService` +
`SimulationRepository` + `simulation_schemas`。
**边界(#83)不变**:只接受结构化目标仓位(→ 生成订单),不直接创建订单 /
修改持仓;不连 broker;不自动晋级实盘。模拟域异常映射:
`SimulationNotFoundError`→`not_found`、`SimulationConflictError`/
`SimulationTransitionError`→`conflict`、`SimulationRiskError`→`invalid_argument`。

### finboard_sim_account_list(只读)
列出模拟账户。
- 参数:`limit?: int = 100`
- 返回:`list[{simulation_account_id, name, status, currency, cash, equity, ...}]`

### finboard_sim_account_get(只读)
查询单个模拟账户详情。ID 须以 `SIM-A-` 开头。
- 参数:`account_id: str`
- 错误:`invalid_argument`(ID 前缀)、`not_found`

### finboard_sim_account_create **[写]**
创建模拟账户。
- 参数:`name: str`、`initial_cash: str`(>0)、`actor: str`、`currency: str = "CNY"`
- 返回:`SimulationAccountOut`
- 错误:`invalid_argument`(校验失败)

### finboard_sim_session_list(只读)
列出模拟会话。
- 参数:`account_id?: str`、`status?: list[str]`、`limit?: int = 100`
- 返回:`list[SimulationSessionOut]`
- 错误:`invalid_argument`(未知 status)

### finboard_sim_session_get(只读)
查询单个模拟会话详情。ID 须以 `SIM-S-` 开头。
- 参数:`session_id: str`
- 错误:`invalid_argument`、`not_found`

### finboard_sim_session_create **[写]**
创建模拟会话(绑定已发布策略版本 + completed ResearchRun + 数据发布)。
- 参数:`simulation_account_id: str`(SIM-A-)、`strategy_id: str`、
  `strategy_version: int`、`validation_run_id: str`(RR-)、`data_release_id: str`、
  `source_mode: str`、`actor: str`、`matching?: dict`、`risk?: dict`、`clock_speed: str = "1"`
- 返回:`SimulationSessionOut`
- 错误:`invalid_argument`、`conflict`(账户非 active / 已有活动会话 / 策略未发布)

### finboard_sim_session_start **[写]**
启动模拟会话(created/paused → running)。
- 参数:`session_id: str`、`actor: str`
- 错误:`conflict`(非法状态转换)

### finboard_sim_session_pause **[写]**
暂停模拟会话(running → paused)。
- 参数:`session_id: str`、`actor: str`

### finboard_sim_session_stop **[写]**
停止模拟会话(→ stopped,撤全部活动单 + 重估)。
- 参数:`session_id: str`、`actor: str`

### finboard_sim_session_archive **[写]**
归档模拟会话(stopped → archived,账户同步归档,记 `session_archived` 审计)。
- 参数:`session_id: str`、`actor: str`
- 错误:`conflict`(非 stopped 状态转换);归档后仅 reset 可用

### finboard_sim_session_reset **[写]**
重置模拟会话(stopped/archived → 新账户 + 新会话,原会话不动,经
`reset_of_session_id` 关联)。
- 参数:`session_id: str`、`actor: str`、`initial_cash?: str`
- 返回:`{account: SimulationAccountOut, session: SimulationSessionOut}`

### finboard_sim_decision_submit **[写]** ⭐
提交结构化目标仓位决策(→ 模拟 runner 生成订单)。**agent 不直接创建订单**。
- 参数:`session_id: str`、`decision: dict`(字段:decision_id / source_run_id(RR-)/
  source_decision_id / targets[{symbol, target_quantity(期望总仓位,非增量),
  signal_trace_id, reason, ...}] / actor)
- 返回:`{decision: SimulationDecisionOut, orders: list[SimulationOrderOut], duplicate: bool}`
- 幂等:相同 decision_id + checksum 返回已有 + 其订单(duplicate=true)

### finboard_sim_market_event **[写]** ⭐
投递单条 OHLCV K 线驱动撮合(仅 running 会话接受)——**agent 推进模拟盘撮合
的唯一入口**。对应 `POST /api/simulation/sessions/:id/market-events`。
- 参数:`session_id: str`、`bar: dict`(字段:source_event_id(幂等)/symbol/market/
  period(`1d`)/timestamp(ISO 带时区)/open/high/low/close/volume/amount/
  actor/contract_id(期货必填))
- 返回:`SimulationProcessOut`:`{source_event_id, duplicate, fill_ids,
  rejected_order_ids, equity, clock_at}`
- 幂等:同 source_event_id + 同内容 → duplicate=true;同 id 不同内容 → conflict
- 错误:`conflict`(非 running 会话 / 市场时钟倒退 / checksum 冲突)、`invalid_argument`(bar 校验失败)

### finboard_sim_session_evaluate **[写]**
模拟晋级评估(仅 stopped 会话)。对应 `POST /api/simulation/sessions/:id/evaluate`。
- 参数:`session_id: str`、`actor: str`、`minimum_trading_days: int = 2`(≥2)
- 返回:`dict`:promotion_status(eligible/failed)、trading_days、max_drawdown、
  minimum_trading_days、automatic_live_promotion(**恒 false**,不自动晋级实盘/影子盘)
- 错误:`conflict`(非 stopped 会话)

### finboard_sim_order_cancel **[写]**
撤销模拟订单(running/paused 会话内的活动单)。
- 参数:`session_id: str`、`order_id: str`、`actor: str`
- 返回:`SimulationOrderOut`

### finboard_sim_orders(只读)
列出模拟会话的订单。
- 参数:`session_id: str`、`status?: list[str]`、`symbol?: str`、`limit?: int = 1000`

### finboard_sim_fills(只读)
列出模拟会话的成交。
- 参数:`session_id: str`、`limit?: int = 1000`

### finboard_sim_positions(只读)
列出模拟会话(账户)的持仓。
- 参数:`session_id: str`

### finboard_sim_ledger(只读)
列出模拟会话的账本流水。
- 参数:`session_id: str`、`limit?: int = 1000`

### finboard_sim_audit(只读)
列出模拟会话的审计事件。
- 参数:`session_id: str`、`limit?: int = 1000`

### finboard_sim_report(只读)
生成模拟会话绩效报告。
- 参数:`session_id: str`
- 返回:`dict`(含 initial_cash/final_equity/simulation_return/max_drawdown/
  order_count/fill_count/`simulation_is_not_return_proof=true`/
  `automatic_live_promotion=false`)

## finboard_portfolio_*(✅ #128)

组合计算(纯计算,无 DB 写入,无副作用)。复用 `finboard_backtest.portfolio`
(`build_portfolio` / `solve_sizing` / `evaluate_capital_tiers` /
`compute_attribution`)。输入参数与 REST `POST /api/portfolio/*` 一致。
需要 `research.read`。

### finboard_portfolio_allocate **[纯计算]**
目标权重分配(equal_weight / inverse_volatility / erc / max_ir)+ 约束 +
风险报告。对应 `POST /api/portfolio/allocate`,调 `build_portfolio`。
**max_ir(#266)**:最大 IR(切点)组合 —— LW 协方差 + 信号强度代理预期
超额收益,capped simplex 投影梯度求解(确定性,零随机成分);依赖协方差,
缺协方差/信号全中性按 `covariance_failure_mode` 分流(默认 fail_closed)。
**风险因子中性化(#266)**:`risk_factor_limits`([{factor, max_active_exposure}])
+ `factor_exposures`({因子: {标的: 暴露观测}})启用 active 暴露硬上限
`|Σ(w−baseline)·f| ≤ 阈值`(`neutralization_baseline?` 提供基准权重,缺省
现金基准)—— 只减仓投影、逐项审计(`risk_factor_neutralization` 硬约束行);
暴露观测缺失的因子降级为具名 warning 审计行
(`risk_factor_neutralization_skipped`,passed=false,不静默);
约束本体不可满足报 `invalid_argument`(fail-closed)。research_run 侧经
`portfolio_config.overrides.risk_factor_limits` 声明同一约束(因子名与冻结
特征 feature_id 同名)。
- 参数:`signals: list[{symbol, score, confidence?}]`、`as_of: str`(ISO 日期)、
  `method: str = "equal_weight"`、`strategy_id? = "mcp"`、
  `max_weight_per_asset? = 0.25`、`max_weight_per_sleeve? = 0.40`、
  `min_cash_buffer? = 0.05`、`max_leverage? = 1.0`、`long_only? = true`、
  `target_volatility?`、`max_volatility?`、`rebalance_threshold? = 0.05`、
  `min_weight_to_trade? = 0.001`、`returns_by_ticker?: dict[str, list[float]]`、
  `sleeve_map?: dict[str,str]`、`disabled_symbols?: list[str]`、
  `current_weights?: dict[str,float]`、`target_gross_exposure?`、
  `betas?: dict[str,float]`、`max_drawdown? = 0.0`、
  `max_risk_contribution? = 1.0`、`conflict_policy? = "net"`、
  `covariance_failure_mode? = "fail_closed"`、
  `risk_factor_limits?: list[{factor, max_active_exposure}]`(#266)、
  `factor_exposures?: dict[str, dict[str,float]]`(#266)、
  `neutralization_baseline?: dict[str,float]`(#266)
- 返回:`{weights, weights_before_constraints, cash_buffer, gross_weight,
  net_weight, configured_max_leverage, n_assets, contract_version,
  covariance_shrinkage, covariance_fallback_used, adjustments, risk}`
- 错误:`invalid_argument`(signals 为空 / 日期非法 / 约束非法 /
  AllocationError / 协方差失败 fail_closed)、`permission_denied`(只读模式)

### finboard_portfolio_sizing **[纯计算]**
离散手数 sizing(目标权重 → 可执行手数 + 费用 / 保证金 / 滑点)。
对应 `POST /api/portfolio/sizing`,调 `solve_sizing`。
- 参数:`weights: dict[str,float]`、`as_of: str`、`capital: float`、
  `lot_info: list[{code, lot_size?, multiplier?, margin_rate?,
  commission_rate?, commission_min?, stamp_tax_rate?, slippage_bps?,
  max_participation?, available_volume?, tradable?, unavailable_reason?}]`、
  `prices: dict[str,float]`、`strategy_id? = "mcp"`、`max_leverage? = 1.0`、
  `long_only? = true`、`commission_rate? = 0.0003`、`commission_min? = 5.0`、
  `stamp_tax_rate? = 0.0005`
- 返回:`{trades, total_capital, cash_before, cash_after, est_commission,
  est_tax, total_turnover, n_active_trades, est_slippage, margin_required}`
- 错误:`invalid_argument`(TargetWeight / SizingError,如权重非法 / 标的缺价格)、
  `permission_denied`(只读模式)

### finboard_portfolio_feasibility **[纯计算]**
固定资金档位(10万/20万/50万)可行性评估。
对应 `POST /api/portfolio/feasibility`,调 `evaluate_capital_tiers`。
- 参数:`weights: dict[str,float]`、`as_of: str`、
  `lot_info: list[{...}]`(同 sizing)、`prices: dict[str,float]`、
  `strategy_id? = "mcp"`、`max_leverage? = 1.0`、`long_only? = true`
- 返回:`list[{tier, capital, feasible, cash_utilization, tracking_error,
  unfillable_symbols, capacity_pressure, margin_required, estimated_costs,
  reasons}]`(每档一项)
- 错误:`invalid_argument`(TargetWeight / SizingError)、
  `permission_denied`(只读模式)

### finboard_portfolio_attribution **[纯计算]**
绩效归因分解(需协方差)。
对应 `POST /api/portfolio/attribution`,调 `compute_attribution`。
- 参数:`weights_history: list[dict[str,float]]`、
  `returns_by_ticker: dict[str, list[float]]`(需 ≥30 观测值)、
  `sleeve_map?: dict[str,str]`
- 返回:`{by_asset, by_sleeve, total_return, total_risk, total_turnover,
  max_drawdown, cash_utilization, leverage_ratio}`
- 错误:`invalid_argument`(weights_history 为空 / 协方差估计失败)、
  `permission_denied`(只读模式)

## finboard_job_*(✅ #136 + #221)

统一后台任务队列监控与提交。复用 `BackgroundJobRepository` + `background_jobs`
表(`BJ-` ID,与实盘 orders/fills/positions 完全隔离)。**任务队列只服务
研究/数据/回测类任务**;实盘交易内核(盘前检查/收盘撤单/日终核对/Broker 心跳/
Kill Switch)由专用 Scheduler 执行,不进入统一队列。

`enqueue` 的 kind 白名单:`echo` / `research_run` / `feature_snapshot` /
`bulk_download` / `dataset_publish` / `backtest_run` / `data_sync` /
`quality_repair` / `dataset_sync`(全是研究/数据域,不含实盘能力)。

`dataset_sync`(issue #392,自 #171 的 research_data_sync 改名迁移;#251/#265
扩展):数据集驱动统一同步框架(SyncSpec 注册表)编排研究数据集(档案 / 估值 /
财务 / 行业 / 名称历史 / 转债条款)摄取。payload:`{datasets?: [profiles,
name_changes, convertible_profiles, daily_metrics, suspensions(#396),
financial_indicators, industry_memberships, income_statements, balance_sheets,
cashflow_statements, dividends(#397)](默认全部十一类), start_date, end_date(ISO), symbols?: [str],
exchange?: str, listing_boards?: [str], instrument_type?: str}`。
scope 四元组决定逐标的同步池:symbols 显式声明 > exchange/listing_boards/
instrument_type 宇宙过滤(instruments 表 list_active,#385 语义)>
profiles 同步结果(此时 datasets 须含 profiles,否则入队即拒)。
profiles 同时拉取在市(L)与退市(D)档案(delist_date 上游);name_changes
全市场历史名称变更直接重建 `instrument_names`(半开区间,供 ST-PIT);
convertible_profiles(#265)tushare cb_basic 条款快照 upsert 主数据
`convertible_metadata`(转股价/到期日,评级与集思录强赎事件走 akshare 兜底,
失败降级为 warning 不阻断),顺带回填 `instruments.list_date/delist_date`。
行级质量口径按数据集枚举形态分发(#389 固化):全市场枚举=单行契约违规跳过
+ 具名告警 `tushare.dirty_row_skipped`(全脏行整批拒),按 symbol 精确查询
=整批拒。逐标的接口自动限流(tushare_budget 进程内共享)
并按确定性 dataset_version 断点续跑;预算耗尽退避重试,未配 token / 未装
SDK fail-fast。

按客户端作用域授权。

### finboard_job_list(只读)
列出后台任务(最近优先)。
- 参数:`kind?: list[str]`、`status?: list[str]`
  (queued|running|retry_waiting|succeeded|failed|cancel_requested|cancelled|
  interrupted)、`queue?: list[str]`、`limit?: int = 100`(1-500)、
  `archived?: "exclude"|"only"|"all" = "exclude"`(#221:默认只看未归档;
  `only` 只看已归档;`all` 不区分)、`topic_id?`、`request_source?`
  (web|mcp|worker|other，取自声明的请求者标签)、`created_from?` / `created_before?`
  (带时区的 ISO 时间，含起点，不含终点)
- 返回:`list[JobOut]`(`job_id/kind/queue/status/priority/payload/
  progress_done/progress_total/phase/result_ref/error_*/attempt/max_attempts/
  worker_id/heartbeat_at/lease_until/requested_by/created_at/started_at/
  finished_at/archived_at/updated_at`)
- 错误:`invalid_argument`(未知 status / 未知 archived 过滤值)

### finboard_job_get(只读)
查询单个后台任务详情。
- 参数:`job_id: str`、`view?: "none"|"summary"|"detail" = "summary"`、
  `data_hash?: str`
- 返回(默认 summary,#206):JobOut 全字段但**剥离 payload**,附 `data_hash`
  (状态指纹,含 run_status);`view=none` 只回轮询最小集(status/phase/
  progress_*/research_progress/result_ref/error_*/attempt/run_status);`view=detail` 完整含
  payload(诊断用)。轮询时把上次 `data_hash` 传回:状态未变 →
  `{unchanged: true, data_hash, status, run_status}` 不重发全量(成功后
  `result_ref` 携带产物引用,如特征快照的 snapshot_id)
- **run_status(#306)**:kind=research_run 的任务附关联 `research_runs.status`
  (查不到为 null)——「run interrupted 但 job 仍 running」的两表不一致一眼
  可见;REST `GET /api/jobs/{id}` 同口径,列表端点不 join 恒 null
- **实时进度 phase(#308)**:research_run 轮询期间 phase 即进度 —— 加载期
  `research_run:decision_load k/N`(k=已完成期数、N=推导出的决策期总数,
  multi_period/single_shot 同机制,首帧在 close 矩阵预建前透出),
  决策执行期 `research_run:<stage>#<序号>@<YYYY-MM-DD>`(序号 1-based),
  报告和终态保持 `research_run:report` / `research_run:<status>`。
  `research_progress` 提供 `decisions_done`、`decisions_total`、`decision_index`、
  `decision_date`、`decision_stage` 及 `stages_per_decision`。已知 N 期时
  `progress_total=13N+2`，总量未知时返回 `null`。报告开始时累计 13N，报告工件落库时
  累计 13N+1，作业成功收口时达到总量。
- 研究任务重试耗尽后，job 返回 `failed/max_retries_exceeded`，关联运行收口为可重放的 `interrupted`。`timing.attempt_history` 记录末次阶段和根因，`timing.checkpoint` 指向最近落库账本。重试先核验原 `RR-` 的冻结清单与断点。
- 错误:`not_found`、`invalid_argument`(view 非法)

### finboard_job_wait(只读,#443)
有界阻塞等待后台任务进入终态,替代循环调 `finboard_job_get` 轮询。
- 参数:`job_id: str`、`timeout_seconds?: int = 60`(上限 300,超限夹 300)、
  `poll_interval_seconds?: int = 2`(下限 1s 防轮询风暴)
- 返回:`finboard_job_get(view=summary)` 同形状(JobOut 剥离 payload,附
  `run_status`/`data_hash`)+ 等待元信息 `completed` / `waited_seconds`。
  进入终态(succeeded/failed/cancelled/interrupted)立即返回
  `completed: true`;**超时不抛错**:返回当前快照 + `completed: false`,
  调用方可再次调用续期等待
- 注意:服务端不主动断开连接,客户端应自带调用超时(各 Harness 的 MCP 超时
  配置只管工具列表抓取,不管调用时长);服务端 asyncio.sleep 轮询实现,单次调用
  最长阻塞 `timeout_seconds`,不阻塞服务端事件循环
- 错误:`not_found`

### finboard_job_enqueue **[写]**
登记一个 queued 后台任务并立即返回 202 + job_id(不等待执行,由独立 worker 消费)。
- 参数:`kind: str`(白名单)、`idempotency_key: str`(8-128 字符)、
  `requested_by: str`、`queue?: str = "default"`、`payload?: dict`(任务参数,
  结构取决于 kind)、`priority?: int = 0`(-1000..1000)、`max_attempts?: int = 3`(1..10)
- 入队期 payload 契约(#260;#392 起 `dataset_sync`,REST `POST /api/jobs`
  与本工具共用同一校验):**未知键拒绝**(如误传 `data_types`,
  正确参数名为 `datasets`)、`start_date`/`end_date` 必填(ISO 日期)、
  `datasets` 枚举校验、scope 四元组类型校验、逐标的数据集(`financial_indicators`/
  `industry_memberships`)在未提供 `symbols`、未声明宇宙过滤且 `datasets`
  不含 `profiles` 时拒绝(否则 symbol 池解析为空、任务静默零迭代);
  执行器入口重放同一契约,覆盖旁路入队的存量行
- 返回:`JobOut + created`(首次提交 true / 幂等命中 false)
- 错误:`permission_denied`(只读模式)、`invalid_argument`(kind 不在白名单 /
  schema 校验失败 / payload 契约失败`[unknown_payload_key|
  missing_required_field|invalid_field_value|empty_symbol_pool]`)、
  `conflict`(幂等冲突 / 重复 idempotency_key)
- kind payload 契约示例:
  - `feature_snapshot`:`{dataset_release_id, decision_at}` → `result_ref=snapshot_id`
  - `research_run`:`{run_id, strategy_kind}` → 与 `finboard_run_queue` 双写
  - `bulk_download`:`{market, source, start, instrument_type}`
  - `dataset_publish`:`{release_id, release_kind, symbols, version, start_date, end_date}`
  - `backtest_run`:`{request, provider_name}` → `result_ref=str(run_id)`
  - `dataset_sync`:`{start_date: "YYYY-MM-DD"(必填), end_date:
    "YYYY-MM-DD"(必填), datasets?: [profiles|name_changes|convertible_profiles|
    daily_metrics|suspensions|financial_indicators|industry_memberships|
    income_statements|balance_sheets|cashflow_statements|dividends]
    (缺省=全部十一类;convertible_profiles=#265 转债条款快照,
    suspensions=#396 停复牌,三表+dividends=#397 财务面按标的 x 公告日窗),
    symbols?:
    ["000001.SZ",...], exchange?: "SSE", listing_boards?: ["sse_main"],
    instrument_type?: "stock"(scope 四元组:逐标的池 symbols > 宇宙过滤 >
    profiles 结果,此时 datasets 须含 profiles)}` → 研究数据表摄取
    (batch 发布后 selection 可命中)

### finboard_job_cancel **[写]**
请求协作式取消后台任务。运行中先返回 `cancel_requested`，清理完成后变为 `cancelled`。
排队、等待重试或尚未归档的中断任务可直接取消。
- 参数:`job_id: str`
- 返回:更新后的 `JobOut`
- 已成功、失败、取消或归档的任务返回当前状态。应用重启后沿用原 `BJ-` 查询，已收到取消请求的作业不会再次执行。
- 错误:`permission_denied`(只读模式)、`not_found`

### finboard_job_archive **[写,#221]**
归档后台任务:从默认列表(`archived=exclude`)隐藏但**不删除**,
`finboard_job_get` 单查与 `archived=only|all` 列表始终可达,可 unarchive 恢复。
仅终态任务可归档;归档即冻结(worker 不再自动重排该任务)。
- 单个:参数 `job_id: str`(幂等,已归档原样返回)→ 返回 `JobOut`
- 批量:省略 `job_id`,参数 `kinds?: list[str]`、`statuses?: list[str]`
  (终态子集,空=全部终态)、`queues?: list[str]`、
  `finished_before?: str`(ISO 时间,只归档完成早于该时刻的)、
  `limit?: int = 100`(1-1000,从旧到新)→ 返回 `{archived_count}`
  (只回计数不回全量,#206 精神)
- `job_id` 与批量过滤参数互斥(同传报 `invalid_argument`)
- 错误:`permission_denied`(只读模式)、`not_found`、`conflict`(非终态)、
  `invalid_argument`(statuses 含非终态 / finished_before 非法 / 参数互斥)

### finboard_job_unarchive **[写,#221]**
取消归档单个后台任务:任务重新出现在默认列表;幂等(未归档原样返回)。
- 参数:`job_id: str` → 返回更新后的 `JobOut`
- 错误:`permission_denied`(只读模式)、`not_found`

## finboard_watchlist_*(✅ #140)

自选股标的组(watchlist)—— 用户标的组:保存常用回测标的集合,为回测 / 研究
准备标的池(前端 Backtest.tsx 已用 watchlist 作为回测标的选择器,#39)。
复用 `WatchlistRepository`(REST `routes/watchlist.py` 直接调用 repository,
无独立 service 层,MCP 与 REST 同层同行为)。`symbol_code` 是普通
`String(20)` 代码(如 `000001.SZ`),无外键约束指向 instruments;删除级联
(DB 外键 `ondelete=CASCADE`)。与 strategies / simulation 无关联,独立用户
管理查找列表。按客户端作用域授权。

### finboard_watchlist_list(只读)
列出全部标的组(含成员数)。
- 参数:无
- 返回:`list[{id, name, description, item_count, created_at}]`

### finboard_watchlist_get(只读)
获取标的组详情(含成员列表)。
- 参数:`watchlist_id: int`
- 返回:`{id, name, description, item_count, created_at, symbols: list[str]}`
- 错误:`not_found`(标的组不存在)

### finboard_watchlist_create **[写]**
创建标的组。
- 参数:`name: str`、`description?: str`
- 返回:`WatchlistOut`(item_count=0)
- 错误:`permission_denied`(只读模式)

### finboard_watchlist_update **[写]**
更新标的组名称 / 描述(**partial:只更新提供的字段,不传的字段保持原值**;
REST PUT 是全量语义,这里更安全)。
- 参数:`watchlist_id: int`、`name?: str`、`description?: str`(均可选)
- 返回:`WatchlistOut`
- 错误:`permission_denied`(只读模式)、`not_found`

### finboard_watchlist_delete **[写]**
删除标的组(DB 外键级联删除成员)。
- 参数:`watchlist_id: int`
- 返回:`{deleted: true, watchlist_id}`
- 错误:`permission_denied`(只读模式)、`not_found`

### finboard_watchlist_add_symbols **[写]**
向标的组添加标的(**输入按序自动去重 + 已存在自动跳过**,不触发
`(watchlist_id, symbol_code)` 唯一约束冲突)。
- 参数:`watchlist_id: int`、`symbols: list[str]`(如 `["000001.SZ", "510300.SH"]`)
- 返回:`WatchlistDetailOut`(含最新 symbols)
- 错误:`permission_denied`(只读模式)、`not_found`

### finboard_watchlist_remove_symbol **[写]**
从标的组移除单个标的(不存在时为空操作,与 REST 一致)。
- 参数:`watchlist_id: int`、`symbol_code: str`
- 返回:`WatchlistDetailOut`(含最新 symbols)
- 错误:`permission_denied`(只读模式)、`not_found`

## finboard_report_*(✅ #141)

报告聚合与导出(3 只读)。聚合逻辑复用 `ResearchRunRepository` /
`BacktestRunRepository`,渲染在 `finboard_mcp/reporting.py`(纯标准库 csv +
字符串模板,零新依赖;PDF 留后续 issue)。导出文件写入 `FINBOARD_EXPORT_DIR`
(缺省系统临时目录下 `finboard_exports`),返回绝对路径,不持久化到 DB。
模拟盘报告生成已有 `finboard_sim_report`,导出暂不覆盖。

### finboard_report_run(只读)
聚合单个 ResearchRun 报告。
- 参数:`run_id: str`(RR-)、`view?: "summary"|"detail" = "summary"`、
  `decision_id?: str = null`(#458,仅 view=detail;summary 传它返回
  `invalid_argument`)
- 返回(默认 summary,#206):`{run_id, status, strategy_id, strategy_kind,
  created_at, completed_at, metrics(剔 equity_curve), artifact_count, view,
  universe: {total, included, excluded_by_reason}, fills: {total, by_decision}}`
  —— 不序列化逐标的全量 payload
- 返回(view=detail):`{..., artifacts: [{artifact_id, sequence, stage,
  decision_id, trace_id, checksum, payload}]}`(含 report / equity / decisions
  各阶段 payload,可达 MB 级,诊断用)
- 返回(view=detail + decision_id,#458):artifacts 只含该决策的产物
  (单决策仍先SQL估计载荷,不豁免护栏);`artifact_count`
  保持 run 全量,另附 `decision_id` 与 `filtered_artifact_count`;run 级
  artifact(report 等)decision_id 为 null 不参与匹配
- 载荷护栏(#480/#501):detail/单决策/导出均在加载前SQL
  `SUM(octet_length(payload::text))` 估计所选范围,超64MB → `payload_too_large`。
  估算和工件读取使用同一数据库快照及同一 `run_id` / `decision_id` 条件。
  超限可读 summary 或通过 `finboard_decision_projection` 缩字段和分页。
- 错误:`not_found`(研究运行不存在;detail 下钻 decision_id 无匹配)、
  `invalid_argument`(view 非法;summary 传 decision_id)

### finboard_report_backtest(只读)
聚合单条回测历史报告:运行元信息 + metrics + equity_curve + fills + summary
(标准化结构;equity 默认降采样,issue #172)。
- 参数:`run_id: int`、`equity_mode: str = "summary"`、`max_points: int = 200`、
  `fills_limit?: int | null = 200`(默认有界,#206;`null` 全量)、
  `fills_offset?: int = 0`
- 返回:`{run_id, strategy, symbols, start, end, capital, adjust, created_at,
  metrics, equity_curve: [{date, equity, benchmark?}], equity_point_count,
  fills: [...](分页), fills_total, fills_offset, summary}`
- 错误:`not_found`(回测记录不存在)、`invalid_argument`(equity_mode 非法)

## 绩效指标口径(issue #262,2026-09-02)

**Sharpe 双口径,跨报告比较必须用 rf=0 口径**:
- 回测(事件驱动)metrics:`sharpe_ratio` = 主口径(rf=`risk_free_annual`
  默认 3%/年,按 rf/252 日化,总体标准差 ddof=0,√252 年化);
  `sharpe_rf0` = rf=0 对照口径(样本标准差 ddof=1)。
- research_run 报告:`sharpe_ratio` = rf=0 / ddof=1 / √252(即引擎的
  `sharpe_rf0` 口径),`risk_free_annual=0.0` 标注实际 rf。
- **同屏比较规则**:引擎报告取 `sharpe_rf0`,研究报告取 `sharpe_ratio`——
  这两个字段同口径。勿拿引擎 `sharpe_ratio` 与研究报告 `sharpe_ratio` 直比
  (rf 与 ddof 双重口径差;低收益策略主口径会被 rf=3% 拖近 0,如 run 277
  年化 3.05% 显示 Sharpe 0.05 的误读)。旧回测记录(2026-09-02 前)无
  `sharpe_rf0`/`risk_free_annual` 键,其 `sharpe_ratio` 恒为主口径。
- mean_reversion / futures_tsmom / validation 统计的 Sharpe 已统一委托
  `finboard_backtest.metrics` 实现;validation 默认口径与引擎主口径一致
  (PBO 排名场景显式 rf=0)。

### finboard_report_export(只读)
把报告聚合后导出为文件,返回绝对路径 + 元信息。
- 参数:`kind: str`(run|backtest)、`id: str`(run_id 或回测记录 id)、
  `format: str`(csv|markdown)、`decision_id?: str = null`(#458,仅
  kind=run,过滤导出单个决策的 artifacts;kind=backtest 传它返回
  `invalid_argument`)
- 返回:`{path(绝对路径), kind, id, format, size_bytes, lines}`
- CSV:UTF-8 BOM(Excel 打开中文不乱码),每节 `# 标题` 注释行 + 表头 + 行,
  节间空行;Markdown:`#` 标题 + `##` 分节表格
- 载荷护栏(#458):kind=run 的全量导出与 `finboard_report_run(view=detail)`
  共用 SQL 估算、快照和查询范围。可用 `decision_id` 只加载单决策，估计
  超过 64MB 时仍会在加载前返回 `payload_too_large`。
- 错误:`invalid_argument`(未知 kind / format / 非整数回测 id / backtest
  传 decision_id)、`not_found`(run/backtest 不存在)、`payload_too_large`

## 研究代码仓库与晋级(#215/#219,agent 代码入口:只存储与版本化)

web 通道仍禁代码(无代码规格);仅 MCP agent 通道开放受控代码提交。
提交的代码进入本地 bare git 仓库(`research_code_repo_path`),git 写操作
收敛在服务端(你的工作目录文件系统对研究 Agent 只读)。提交后只登记 `draft/pending`,执行须走
#216 沙箱(`finboard_research_code_run`,见下节);LLM 产出仍须走 研究→回测→OOS→
模拟→影子→小资金 完整晋级链。正式 composite/模拟盘只消费
`status=active` 且 `promotion_status=passed` 的 artifact。

### 目录约定与静态校验

- 一因子/策略一目录:`factors/<name>/{factor.py, manifest.toml}`、
  `strategies/<name>/{strategy.py, manifest.toml}`,files 的键是相对该目录的路径
- manifest.toml 必填 `[manifest] entry`;`params` 须为表(参数 schema)
- 入口签名:factor 须定义模块级 `compute(data, ...)`,strategy 须定义
  `decide(...)`,至少一个输入参数,不接受 `*args`
- import 白名单:`pandas` / `numpy` / `polars` / `math` / `statistics` /
  `finboard_research_kit`;禁 subprocess/socket/os/sys/ctypes/shutil/importlib、
  禁相对 import、禁 eval/exec/compile/`__import__`/system/popen、
  禁 `open()` 写模式(w/a/x/+)
- 上限:文件数 ≤ 32(settings `research_code_max_files`)、单文件 ≤ 256KB
  (`research_code_max_file_bytes`);只收文本(.py/.toml/.md/.txt/.json),拒二进制

### finboard_research_code_submit(写)
提交一版研究代码,静态校验通过后生成新 commit 并登记
`research_code_artifacts`(created_by=agent:mcp,status=draft,
promotion_status=pending)。同名重复提交生成新 commit,不会替换当前
active 版本。
- 参数:`kind: "factor"|"strategy"`、`name: str`(不含路径分隔符/点号)、
  `files: {相对路径: 文件内容}`
- 返回:`{name, kind, commit, checksum, path, artifact_id, status=draft,
  promotion_status=pending}`
- 错误:`invalid_argument`(逐条列出可操作问题,如
  `[import_not_whitelisted] factor.py: import requests 不在白名单 [...]`)、
  `denied`(缺少所需作用域)

### finboard_research_code_list(只读)
列出代码产物登记(新→旧,可按 kind/name/status 过滤)。
- 参数:`kind?`、`name?`、`status?`(active|retired|draft)、
  `include_files: bool = false`(结果唯一时附该版本文件)、`commit?`、`limit=100`
- 返回:`{artifacts: [{artifact_id, kind, name, commit, path, checksum,
  status, promotion_status, validation_experiment_id, screen_run_id,
  promotion_evidence, created_by, created_at, updated_at}], count, files?}`

### finboard_research_code_get(只读)
读某版本全部文件 + 提交历史;`diff_from` 传旧 commit 附 unified diff。
- 参数:`kind`、`name`、`commit?`(省略=最新 main)、`diff_from?`
- 返回:`{kind, name, ref, files: {路径: 内容}, history: [{commit, date,
  message, author}], diff?}`
- 错误:`not_found`(代码不存在 / commit 无效)

### finboard_research_code_rollback(写)
把 (kind, name) 的历史 commit 重新登记为 draft(不替换当前 active,git
历史不重写)。旧 commit 必须重新完成 screen + #57 OOS 后才能 promote。
- 参数:`kind`、`name`、`commit`
- 返回:新登记行 `{artifact_id, kind, name, commit, checksum, status=draft,
  promotion_status=pending}`
- 错误:`not_found`(历史 commit 不在登记表)、`denied`(只读模式)

### finboard_research_code_promote(写,✅ #219)
将指定 draft artifact 置为正式 active。必须传同一 artifact 的
`screen_run_id`(ResearchRun 的 `factor_screen`/`strategy_screen`:completed,
或 rejected+partial —— 组合阶段硬约束拒绝但保留的 screen 证据,#304,证据
`execution.source_run_status` 显式标注来源 run 状态;或成功 RCR 的 screen
指标)与 `validation_experiment_id`(#57),且实验为
`validated_oos`、`final_test_unsealed=true`,version_stamp 绑定相同
artifact/name/kind/commit。
- 默认 screen 门:`abs(rank_ic) >= 0.02`、平均换手率 `<= 0.80`、相关性
 绝对值 `<= 0.80`、至少 2 期;阈值随 evidence 冻结。rank_ic 取绝对值是
 有意设计(#245 用户决策 A):门只证「存在非噪声信号」,方向正确性由因子
 目录 preference 与 screen 权益/换窗复测承担——负 IC 方向型因子(如反向
 动量)过门不是缺陷,但采用前应换窗复测方向稳定性并在研究记忆中记录。
- 相关性证据 fail-closed(#311):screen 证据缺 `correlation` 键或为空
  对象 → `screen.correlation_missing`;`correlation_baselines=[]`
  (screen run 横截面确无 baseline 因子可比)→
  `screen.correlation_not_evaluated`,修复路径:重跑 screen 时横截面需含
  至少一个非用户因子特征(builtin 因子或价格特征)。两种情况均不 pass,
  只引用 u_ 因子、无对照特征的 screen run 不能用于晋级。
- gate 逐项结果(`evidence.gates.screen_checks`:`n_periods` /
  `rank_ic` / `average_turnover` / `correlation` →
  `pass|fail|not_evaluated`)随 evidence 归档并出现在失败返回信息里。
- 失败:`promotion_status=failed` 证据保留在 draft,返回具名门失败;
  通过后当前同名 active 自动 retired,并返回 `promotion_status=passed`。
- 晋级 evidence 固定四向引用:code commit、dataset release/checksum、
  参数/checksum、output checksum,并保留沙箱镜像/日志/资源归档位置。
  `gates.validation.oos_outcome`(#310)携带派生 OOS 结论:`validated_oos`
  只是晋级门,OOS 流程完成 ≠ 假设获支持——best trial OOS 被拒不改变门判定
  (#245 决策 A),但 `not_supported` 结论在证据中可见,采用前应自行评估。
- 错误:`invalid_argument`(证据缺失/门失败)、`not_found`(artifact 或实验
  不存在)、`conflict`(非 draft)、`denied`(只读模式)

## 研究代码沙箱执行(#216、#597)

通过晋级门的 active 因子代码在一次性沙箱内执行 `factor.compute(ctx) -> scores`
(协议 v1 纯截面函数)。执行需要 `research_sandbox_enabled=true` 和可用的隔离后端。
Windows 原生研究版使用受限的 AppContainer，开发或服务端可选择 Docker 镜像。
两种后端都提供断网、只读代码与 PIT 数据、资源限额和墙钟超时。

### 执行协议 v1(ctx / 输出)

- `ctx: finboard_research_kit.FactorContext` 只读输入:
  `decision_at`(带时区)、`symbols`(候选池)、`bars`(长表
  symbol/date/open/high/low/close/volume/amount,合并全部 bars 类发布)、
  `daily_metrics` / `financial_indicators`(研究发布 PIT 视图,缺为 None)、
  `params`(payload.params 覆盖 manifest.params 的合并结果)
- 返回:`FactorResult(scores)` / `pd.Series`(index=symbol)/ `dict` /
  `DataFrame(symbol,score)`;NaN 合法(计 nan_ratio),候选池外 symbol /
  重复 symbol / 空结果 = 输出契约违规
- PIT 由物理隔离保证:挂载内容即 decision_at 之前的数据,容器内不存在
  未来数据文件;容器 `--network none`(socket 连任何地址失败)、根
  `--read-only`(写挂载路径失败,输出仅出现在 /out)、非 root、CPU/内存/
  pids 限额、墙钟超时 kill

### finboard_research_code_run(写,入队)
入队 `kind=research_code_run` 后台任务(worker 单并发),返回 job_id。
- 参数:`kind: "factor"`(v1 仅 factor)、`name`、`dataset_release_ids`
  (均已登记且至少一个 bars 类发布)、`decision_at`(带时区 ISO)、
  `commit?`(须=目标 artifact 引用,否则先 rollback)、`artifact_id?`(显式指定
  draft 可用于生成供 screen ResearchRun 使用的快照,默认查询只取
  active+passed)、
  `symbols?`、`params?`
- 返回:`{job_id, status, created, idempotency_key, detail_hint}`
- 轮询:`finboard_job_get`(进度 phase `research_code_run:<stage>`,
  result_ref=RCR-...);终态后 `finboard_research_code_run_get` 取结果
- 错误:`invalid_argument`(沙箱未开启 / kind 非 factor / 无 bars 发布 / active
  artifact 未通过晋级门)、`not_found`(无 active+passed 代码 / 发布不存在)、
  `denied`(只读模式)
- #217:成功输出先过**质量门**(NaN 比例 ≤ `research_sandbox_max_nan_ratio`
  且覆盖率 ≥ `research_sandbox_min_coverage`,默认各 0.5),不合格
  run failed=`quality_gate_failed` 且错误信息指明阈值与实际值;通过则
  有限值观测落库为 feature snapshot(`u_<name>` 因子),见 run_get 的
  `output_snapshot_id`。

### finboard_research_code_run_get(只读)
查询单次执行记录(`research_code_runs`,RCR- 前缀)。
- 参数:`run_id`、`view: "summary"|"detail" = summary`
- 返回 summary:三向引用(code commit / dataset_release_ids /
  scores_checksum)、镜像 digest、status、error_code/summary、exit_code、
  timed_out/oom_killed、usage(峰值内存/CPU)、metrics(coverage/nan_ratio +
  `quality_gate` 段:#217 质量门结果与阈值)、`output_snapshot_id`
  (#217:落库快照引用,可进 research run 的 `factor_snapshot_ids`)
- 返回 detail:另附 `scores_preview`(前 20 行)与容器 `error.json`
- 失败分类:`static_validation_failed` / `runtime_error` / `timeout` /
  `oom_killed` / `output_contract_violation` / `sandbox_unavailable`
  (docker 缺失,可重试)/ `quality_gate_failed`(#217,NaN 超标或覆盖不足)
- 归档:`<workspace>/<RCR-id>/{code,data,out,stdout.txt,stderr.txt,
  container.json,usage.json}`(stdout/stderr/退出码/资源用量完整可查)

### 用户自定义因子引用链(#217 + #234 screen 通道)
把沙箱产出变成可被选股管线引用的一等公民。**首次晋级闭环**(draft 无法被
普通运行引用,必须走 screen 显式绑定通道):
1. `finboard_research_code_submit` 提交因子代码(kind=factor,name 如
   `mom20`)→ artifact draft/promotion_status=pending;
2. `finboard_research_code_run` 沙箱执行(dataset_release_ids +
   decision_at,**至少两个不同 decision_at**——screen 门要求 ≥2 期)→
   质量门通过后快照落库,因子观测名 = `u_mom20`;
3. 建 screen 用规格(feature_graph 按 `u_mom20` 引用)+ 声明
   `screen_artifact_bindings: [{kind: "factor", name: "mom20",
   artifact_id, commit?}]` 显式绑定 draft 产物 → 编译期放行(#234);
   validate → draft → publish 照常;
4. `finboard_run_queue` 入队 screen RR(single_shot;把各次
   `output_snapshot_id` 都放进 `factor_snapshot_ids`):入队按 DB 实绑
   校验(存在/非 retired/name/commit 一致,错绑秒级 invalid_argument),
   并要求绑定产物的快照已在冻结清单;
5. run 完成后 report 的 `factor_screen` 段给出 rank_ic / rank_ic_ir /
   分层收益(5 桶)/ 换手率 / 与既有因子的相关性矩阵;
6. `finboard_validation_experiment_create`(version_stamp 四向绑定该
   artifact)+ `finboard_validation_experiment_run` 跑 OOS →
   `validated_oos`;
7. `finboard_research_code_promote`(screen_run_id=RR id)通过
   IC/换手率/相关性 + 四向绑定门后 → `active/promotion_status=passed`;
8. 晋级后:普通(无绑定)规格即可按 active 名单引用 `u_mom20`;
   `finboard_factor_catalog` 确认 origin=user_defined、status=active、
   promotion_status=passed。非 screen 普通运行引用 draft/retired 仍被
   编译期/入队门秒级拒绝(行为不变)。

**换 bars 主发布后(#355)**:既有 u_ 快照锚定的是重算时的发布集合,
换新发布直接引用会入队秒级 `snapshot_anchor_mismatch`(逐快照清单 +
修复路径);`finboard_strategy_validate` 的 `user_factor_anchor_warnings`
提前可见。标准动作:对全部待引用因子按新发布重跑
`finboard_research_code_run`(每个 decision_at 一次 RCR → 质量门 →
新快照),再用新 `output_snapshot_id` 入队;或把旧锚定发布一并放进
`dataset_release_ids`(保持 ⊆ 约束,不推荐与新发布混用作主行情)。

## 因子序列工件(#360,内容寻址缓存 + 托管重建)

因子序列(FS- 前缀,`research_factor_series`)把 u_ 因子观测从「绑定单一
decision_at 的点快照」升级为**内容寻址派生工件**:`series_key` =
sha256(代码 commit | bars 主发布 | 研究发布联合集(排序) | params(canonical
json)| 窗口)。逐日观测唯一来源是 Parquet 工件，数据库保存相对路径与文件
SHA-256。研究加载按决策日投影，读取损坏或缺失工件时拒绝执行。
冻结时机移到 **run 入队**(入队 payload 新键 `factor_series_ids`,
manifest 冻结 `{series_id, content_checksum}` 并入 `input_checksum`;
未声明序列的旧 manifest checksum 零漂移)。声明序列的 run:加载器按
(因子名, 决策日) 从 series.values 取观测(双轨优先,回退快照路径),
被覆盖的 u_ 因子**跳过 multi_period 拒绝**(序列按决策日索引,不再绑定
单一 decision_at)—— 换发布从死墙变为托管批量重建。

**平台预置因子(#398/#400)**:目录注册的因子(return_21d/63d/126d/252d
动量族 + alpha101_1..101 31 个 Alpha101 量价因子等,实现 =
finboard_backtest/factors/predefined 算子库组合,全名单以
`predefined_factor_names()` 为唯一事实源)以
kind=predefined_factor 走同一构建通道(**进程内执行,免容器**)、同一
research_factor_series 落库,引用名 = `p_<name>`(与 u_ 对称)。
消费规则:single_shot 引用 p_ 因子必须以 factor_series_ids 声明
(predefined_factor_series_undeclared);multi_period 未声明则做覆盖检查
反查(params={},预置因子构建恒无参数;predefined_factor_series_coverage_
missing 具名拒绝 + 重建命令)。

### finboard_factor_series_build(写,入队)
入队 `kind=factor_series_build` 后台任务(worker 并发 2;沙箱内存默认 4096MB,并发 x 4096MB 不得超当前沙箱宿主可用内存)。
- 参数:`name: str`(因子产物名 / 预置因子目录裸名)、
  `release_id: str`(bars 主发布锚定,**自动进挂载**且必须为 bars 类发布,
  非 bars 秒拒 #371)、`window_start/window_end: ISO 日期`、
  `dataset_release_ids?: list[str]`(研究发布联合集,排序冻结,不得含
  bars 主发布)、`commit?`、`artifact_id?`、`params?`、
  `kind?: "factor"|"predefined_factor" = "factor"`
- **kind=factor(用户沙箱因子)**:sandbox 开启 + (factor,name) 有已晋级
  active+passed 产物(显式 artifact_id 同样要求非 retired;指定 commit 须
  等于 active 引用),容器执行;**manifest.entry 须为
  `factor.compute_series` —— v1 `factor.compute` 逐日入口已废弃**(#461,
  逐日全历史面板重算 O(决策日数 × 面板行数) 不可行;违规入队/执行具名
  `v1_series_deprecated` 拒绝,迁移 = 实现 compute_series(ctx) 向量化
  整段序列、头部历史不足产出缺测 → 重新 submit → 晋级链 → 重建)
- **kind=predefined_factor(平台预置因子,#398)**:`name` 须为注册目录
  裸名(批次 6/#429 起 260+ 个,覆盖量价/动量/换手/质量/价值/风险/规模/
  市场回归/三表等家族;全量以 `finboard_factor_catalog(source="predefined")`
  为准),不接受
  commit/artifact_id/params(实现版本由目录锚定),**进程内执行免容器
  (无 Docker 前置)**;序列引用名 = `p_<name>`(与用户因子 `u_` 对称),
  multi_period run 引用前需先对目标发布+窗口构建 series(与 u_ 同一
  覆盖检查通道);未注册名 → not_found,版本锚漂移 → 
  `predefined_version_mismatch`
- **缓存检查**:series_key 已存在且 content_checksum 一致 → 直接返回
  `unchanged=true`(不创建任务,不启动容器);同参数任务此前
  failed/cancelled 时重提交**新建任务**(#371,不会命中失败尸体);否则
  入队返回 job_id
- 执行:一次容器执行覆盖整个决策窗口(协议 v2,manifest.entry 须为
  `factor.compute_series`,v1 逐日入口 #461 起废弃)→
  抽 2 个截断点做前缀不变性审计(基线复用主构建产物,变体挂载由基线
  Arrow 过滤派生,#371;检出前视 → failed=`lookahead_detected`,错误具名
  首个分歧日期,与 output_contract_violation 同级)→ 内容寻址落库
- 轮询:`finboard_job_get`(成功 result_ref=FS-...;error_summary 含
  `cache_hit` 表示命中缓存)

### finboard_factor_series_get(只读)
查询序列内容(`research_factor_series`,FS- 前缀)。
- 参数:`series_id`、`view: "summary"|"detail" = "summary"`
- 返回 summary:三向代码引用(code_artifact/commit/kind)、release 锚定
  与联合集、窗口、date_count/symbol_count、content_checksum、quality
  (#217 质量门归档)、source_run_id(RCR-);**不含逐日 values**(#206 瘦身)
- 返回 detail:另附 dates(升序)与 values 全量;估计超 64MB →
  `payload_too_large`(#458,不静默截断;summary 不受影响,全量消费走
  research_run 的 factor_series_ids 加载通道)

### 换 bars 发布的托管重建(解反馈 #8 本体)
入队/validate 发现引用序列的 `release_id` 不在本次 `dataset_release_ids`
→ 入队秒级具名拒绝 `series_release_mismatch`(附失效 series 清单 +
重建代价预估 N 条 × 预计分钟);`finboard_strategy_validate` 的
`factor_series_anchor_warnings` 提前可见。**重建 = 一次入队 N 个
`finboard_factor_series_build`**(复用 job 基础设施,不新造编排器;
内容寻址缓存使未受影响的输入组合自动 unchanged);窗口扩展重建后重叠
前缀 checksum 必须一致(前缀不变性审计免费充当一致性自检)。

## 用户代码策略执行(#218,逐日决策函数)

agent 编写的**策略**代码进入回测。与因子不同,策略代码不落快照,而是经
strategy_spec 引用后由 research run **逐决策日**在沙箱容器内执行:

```python
# strategies/<name>/strategy.py(经 finboard_research_code_submit 提交)
def decide(ctx):
    # ctx: StrategyContext —— decision_at / symbols / bars / daily_metrics /
    #      financial_indicators / params(同 FactorContext),另有:
    #   ctx.current_weights: 引擎回显的当前组合权重(pd.Series,上一决策
    #     成交后的实际持仓市值占比;首轮为空;跨日路径依赖由此覆盖)
    #   ctx.constraints: 组合约束只读视图(max_weight_per_asset / long_only /
    #     max_gross_exposure / min_cash_buffer)
    targets = {...}  # {symbol: 目标权重};权重和可 < 1(持现金)、可为空(观望)
    return targets   # 或 StrategyResult(targets, meta)
```

- 规格侧:`strategy_kind: "user_code"` + `code_artifact: {name, commit?}`
  (引用 kind=strategy 的 active 且 `promotion_status=passed` artifact;commit
  省略 = 当前 active,入队时冻结进 manifest)。`feature_graph` / `signal_rules` 允许为空(特征由代码自行
  计算);其余 kind 携带 code_artifact 非法。web 通道仍禁代码。
  **首次晋级 screen 通道(#234)**:draft 策略 artifact 经规格声明
  `screen_artifact_bindings: [{kind: "strategy", name, artifact_id,
  commit?}]` 显式绑定 → 编译期放行,入队按 DB 实绑校验并把
  commit + artifact_id 冻结进 manifest(code_artifact);screen RR 的
  `strategy_screen` + `sandbox_provenance` 即 promote 证据,四向校验兜底。
- 执行:声明 `parameters.decision_schedule`(四频 + custom)走 multi_period
  (multi_period,决策日由发布日历推导);single_shot 需冻结快照提供决策
  时点。每个决策日一个一次性容器(`--network none` / 只读 / PIT 物理隔离,
  挂载清单含权重回显与约束视图)。
- 权重语义与越权处理:目标权重 → 信号(score=权重)→ **#91 组合管线**
  (硬约束截断审计 / 风险退出 / 三档资金可行性 / 撮合 / 账本)—— 策略只出
  目标权重,不触任何订单语义。**候选池 = universe 过滤后的 included 集**
  (#254,与 multi_factor 引擎同一口径;不再透传发布全 ready 标的);
  decide 输出的池外/缺执行元数据标的**丢弃记 warning**(#218 兜底不变);
  负权重与超上限由管线约束投影**逐项截断并审计**(constraints 阶段可见)。
- 入队门控(REST+MCP 共享):artifact 非 active / commit 与 active 不一致 /
  沙箱未启用 / single_shot 缺快照 → 秒级 `invalid_argument`;
  **screen 绑定(#234)例外**:显式绑定的 draft 产物实绑校验通过即放行。
- report:`sandbox_provenance` 段归档 code commit + 沙箱镜像 digest +
  逐决策 targets checksum;`strategy_screen` 段给出机器 screen 指标
  (rank_ic / 换手 / n_periods,#234);与 multi_factor 同一决策日/候选池口径,
  报告**同屏可比**。
- 晋级:screen RR + `finboard_validation_experiment_run`(#233 OOS 门)→
  `finboard_research_code_promote` → `active/promotion_status=passed`
  → 消费门(普通入队/编译)放行。
- v1 边界:逐日决策函数(decide),**不做**事件驱动 on_bar(日内止损 /
  执行形态研究如需,另行开 issue);纯离线研究域,不连 broker 不下单。


## 投资者访谈（#640）

在外部助手中逐问。只说“涨 5%”时先传 `target_pct=5`，暂不填 `success`，按下一问确认达标口径。字段范围、完整示例、重试和链接规则见 [interview.md](interview.md)。

### finboard_topic_interview_preview

`research.read`。可选 `topic_id`、`answers`。无参数返回首问。带 ID 时，按已存答案合并增量，
`null` 清除字段。返回 `ready`、`missing`、`next_question`、`review`、`question`、`criteria`、
`assumptions`、`preview_checksum`、`links` 和当前版本。没有任何写入。
`signal=pullback` 明确指向主板回撤筛选。`opportunity_fit` 只指示能否继续核对该口径的证据，不能据此声称通过验证。

### finboard_topic_interview_save

`research.write`。`mode="draft"` 首次给非空 `answers` 与 `idempotency_key`。
续填草稿和 `mode="confirm"` 均传 `topic_id` 与 `expected_revision`。确认须给同一预览的
`answers` 增量与 `preview_checksum`。返回最新预览、`result` 与 `goal`。已确认目标修订生成新版本。
用 `finboard_source_check` 验证 `goal.source` 的 `kind="interview"`、`ref_id`、`version`、`checksum`。
它仅验证外部助手归档的目标。正式复核仍须已核验的文档。旧课题继续用原有工具。

## 研究课题与冻结解释（#499/#500）

本节描述当前真实注册工具，工具数量以 server 注册表为准。没有新执行或晋级能力。

| 工具 | 参数 / 返回 | 边界 |
|---|---|---|
| `finboard_topic_read` | topic_id?、entries=false、limit=20(1–50)、offset=0(≤100000)、view=context\|branches\|refs\|artifacts、entry_id、status、sort=updated\|created、rounds=10(≤20)、refs=10(≤10)；无ID返回课题分页(可按status筛选)，有ID返回详情，entries=true返回轮次分页，view=context返回≤64KiB续接上下文(含experiment_links与entry_types)，view=branches按分支聚合，view=refs逐条核验最近轮次引用(≤20条/次，offset续页)，view=artifacts读因子实验/沙箱/OOS链接(≤50)，entry_id读精确RE-ID(跨课题404) | 先读工作目标/开放问题，再核对 canonical 文档；context截断时excerpted=true，next_actions只是服务端建议；OOS先看oos_outcome |
| `finboard_topic_write` | operation=create/draft_create/update/activate/transition/append、payload；update需topic_id+expected_revision，append需topic_id+idempotency_key，create/draft_create可带idempotency_key(同键同内容返回原记录created=false，跨创建模式conflict)，activate需topic_id+expected_revision+payload.goal，transition需topic_id+expected_revision+payload.action(pause/resume/close/reopen/discard，close/reopen/discard须reason) | 研究写，readonly_only拒绝；创建者服务端固定；create只支持active(paused/closed先建后转移)；update不能改状态、草稿不能带goal；非法转移返回conflict(message内含allowed/current的JSON details)，版本冲突含current_revision/changed_fields；append的entry_type=round/evidence/plan/review，plan不执行且outcome须completed，review须document_ref(相对docs/research的.md+checksum)；不运行回测 |
| `finboard_memory_page` | limit=20、offset；1200字SQL摘录、status/created_by/confirmed_by/supersedes_id/refs | 历史状态不隐藏，unknown/空refs不可验证 |
| `finboard_source_check` | kind/ref_id、version?、checksum?；status=matched/missing/version_required/version_mismatch/checksum_mismatch，facts自动事实 | matched只证引用，不证盈利/晋级；document根目录内md |
| `finboard_strategy_explain` | run_id，或strategy_id+version；provenance/spec/factors/effective_policies/overrides/gaps/warnings | 指定冻结运行优先；不读最新版本替代历史；因子commit不匹配就缺证据 |
| `finboard_decision_explain` | run_id、symbol?、decision_id?、business_date?、limit=100(≤200)、offset；items/has_more | 无symbol列决策目录；下钻须symbol+ID或日期；字段白名单/SQL先分页，每条16KiB；不拉全量artifacts |

合法课题创建：
```json
{"operation":"create","payload":{"title":"小盘反转复核","question":"净收益是否依赖执行近似？","goal":{"version":"2026-09-01","criteria":"年化>=15%；最大回撤<=20%；后续OOS必须另验","source":{"kind":"document","ref_id":"ROADMAP.md"}},"status":"active","conclusion":"unknown","open_questions":["同策略OOS与成本压力仍缺证据"],"next_step":"核对冻结运行"}}
```
更新传完整同形payload及expected_revision（并发冲突后重新读取，不覆盖）；goal换版本追加目标快照，不改历史验收。

两步建题（先存问题，再补目标激活，保存与执行分离）：
```json
{"operation":"draft_create","payload":{"title":"先存问题","question":"哪些证据还没有核验？"},"idempotency_key":"draft-20261109-001"}
```
```json
{"operation":"activate","topic_id":"RT-<草稿ID>","expected_revision":1,"payload":{"goal":{"version":"v1","criteria":"年化>=15%；最大回撤<=20%","source":{"kind":"document","ref_id":"ROADMAP.md"}},"summary":"先整理历史证据","open_questions":["同源OOS是否齐备"],"next_step":"核验并关联历史证据"}}
```
回执丢失用同一幂等键重试返回原课题（created=false）；已激活且目标相同为幂等成功，目标不同会被拒绝。

生命周期转移（每次都要最新revision；close/reopen/discard必须写原因）：
```json
{"operation":"transition","topic_id":"RT-<ID>","expected_revision":2,"payload":{"action":"pause"}}
```
```json
{"operation":"transition","topic_id":"RT-<ID>","expected_revision":3,"payload":{"action":"close","reason":"门槛已达成，等待新证据"}}
```
非法转移返回 conflict（allowed/current），版本冲突返回 current_revision/changed_fields；先重新读取再续接，不覆盖。

续接与精确读取：
```json
{"view":"context","topic_id":"RT-<ID>","rounds":10,"refs":10}
```
```json
{"view":"branches","topic_id":"RT-<ID>"}
```
```json
{"view":"refs","topic_id":"RT-<ID>","rounds":10}
```
```json
{"topic_id":"RT-<ID>","entry_id":"RE-<完整ID>"}
```
context 含目标、最近生命周期、开放问题、最近轮次摘录、断链引用与 next_actions（服务端建议，不是执行）；总载荷≤64KiB，截断时 excerpted=true。跨课题 entry_id 返回 404。

合法轮次追加：
```json
{"operation":"append","topic_id":"RT-<已有ID>","idempotency_key":"round-20261003-input-audit","payload":{"entry_type":"round","goal_version":"2026-09-01","objective":"核对冻结输入","action":"读取指定运行说明书并核验来源","rationale":"避免混源或使用最新目录解释旧策略","outcome":"completed","conclusion":"尚缺同策略OOS，当前不能认定可信","confidence":"low","next_step":"记录压力证据缺口","source_refs":[{"kind":"research_run","ref_id":"RR-e909662f7b2c9f7ad30e89c4"}],"branch":"baseline-audit"}}
```
同键重试保持payload完全一致；改内容换新键。纠正用supersedes_id链接同课题旧轮次。来源种类research_run/strategy/dataset/experiment/memory/document/factor_series/simulation/backtest；策略关联补version，checksum有则传。禁止created_by字段。摘要与解释不是正式接受结论，docs/research仍经PR维护。

### 已有证据归入课题

课题是持续更新的锚点，目录由轮次source_refs与#515运行链接共同构成；`finboard_run_topics` 可反查一个 run 被哪些课题引用。先topic_read检查已有课题，memory_page/原run及实验查询选精确ID，source_check核验，再topic_write create（完整输入见上）和append evidence。不是改原run或记忆的topic_id，原产物可被多课题引用，不能为了归类调用memory_correct。完整流程见 `docs/research/topic-organization.md`。

#516 起 `source_refs.kind` 还可精确指向 `factor_experiment` / `code_artifact`（version=git commit）/ `code_run`（RCR-，checksum=输出 scores checksum）/ `validation_experiment`（checksum=version_checksum，附 oos_outcome/trial 预算/揭盲状态）/ `factor_snapshot`（version=framework version）；原 9 类语义不变，`experiment` 仍指验证实验。只记设计用 `entry_type=plan`（不执行），复核结论用 `entry_type=review`（必须带 document_ref：**相对 `docs/research`** 的 .md 路径 + checksum，例如 `rounds/2026-11-09-x.md`，证据等级 reviewed_conclusion）。真正执行只走 `finboard_topic_action`。

```json
{"operation":"append","topic_id":"RT-<已有ID>","idempotency_key":"historical-evidence-v1-001","payload":{"entry_type":"evidence","goal_version":"<该课题已有目标版本>","objective":"组织历史研究证据","action":"核查选定运行、记忆与实验的精确ID后追加引用","rationale":"保留历史并跨会话续接","outcome":"completed","conclusion":"归档动作完成，策略可信度仍待复核","confidence":"unknown","next_step":"核对冻结版本与OOS结论","source_refs":[{"kind":"research_run","ref_id":"RR-<完整ID>"},{"kind":"memory","ref_id":"RM-<完整ID>"},{"kind":"experiment","ref_id":"<完整实验ID>"}],"branch":"historical-evidence"}}
```

占位ID替换为已核查ID；未找到的实验不添加，写入缺口。每条最多30个refs，分批用稳定幂等键，同键同payload重试。topic_read entries=true默认20条，has_more时按offset续页；先读当前目标再挑相关轮次，不加载全量长文。update必须expected_revision+完整输入payload，去掉读取响应的ID/revision/作者/时间/evidence_level字段；内容改动换goal.version，冲突重新读取。supersedes_id纠正误关联，不删除旧条目。

先读 `oos_outcome` 再读实验 `status`。validated_oos+not_supported不能称验证通过；published/completed不能称晋级。决策目录→选ID/日期+symbol→翻has_more，目标与成交分开解释，空阶段说明缺记录。成本/滑点/延迟配置不等于已执行，真实能力缺口仍见#502/#503。

课题列表为excerpted摘要（问题/摘要/下一步最多1200字、开放问题最多5项各300字），查精确ID详情才取完整工作目标。目标同版本不可换门槛，轮次goal_version须已归档。记忆refs超过16KiB标refs_truncated且不可验证；说明书冻结manifest限1MiB、因子params限16KiB，超限不退回全量run_get。

## finboard_topic_run_*（✅ #515：3 只读 + 3 写）

从课题发起 ResearchRun，服务端在同一事务写 run + background_job + 课题链接 +
审计；链接不可变，实时状态由读取时 join `research_runs` / `background_jobs`
派生。旧 `finboard_run_queue` 独立入口不变，已存在的独立 run 可后来关联（仅 REST
`POST /api/research/runs/{run_id}/link`，不扩到 agent 工具面）。

| 工具 | 作用域 | 参数 | 返回/限制 |
|---|---|---|---|
| finboard_topic_run_start | research.run | topic_id, goal_version, payload, operation_id? | 201 新建 / 同 operation_id 重放返回原 RR-/BJ-（created=false）；payload 与 finboard_run_queue 同构 |
| finboard_topic_run_list | research.read | topic_id, limit=20(1–50), cursor? | items[link + state/progress/error/result_checksum], next_cursor |
| finboard_topic_run_get | research.read | topic_id, run_id | 单条链接 + join 状态 + `/research/runs?run=RR-` 深链；跨课题 not_found |
| finboard_topic_run_retry | research.run | topic_id, run_id, payload{idempotency_key,requested_by}, operation_id | 仅 completed/interrupted 重放；新 RR-（replay_of_run_id）+ 新链接；failed/cancelled → conflict（run_not_replayable）；必须换新 operation_id |
| finboard_topic_run_cancel | research.run | topic_id, run_id | 代理既有协作式取消；queued/running/interrupted 可取消，completed/failed/cancelled → conflict（run_terminal） |
| finboard_run_topics | research.read | run_id, limit=50(1–100), cursor? | 反查引用该 run 的课题列表；has_more/next_cursor 分页，不静默截断；一个 run 可被多课题引用 |

`topic_run_start` 前置：课题 `status=active` 且 `goal_version` 等于当前目标版本，
否则 conflict（`topic_not_active` / `goal_version_mismatch`）；同 `operation_id`
跨课题复用 conflict（`operation_id_bound`）。发起是显式写动作，保存课题/追加轮次
永远不会自动启动运行；运行状态是机器事实，轮次是人类/agent 解释，不要互相替代。
`retry` 复用既有 replay 守卫（completed/interrupted 可重放；cancelled/failed 仍按
原错误处置），因此“失败后重试”应先确认源状态或重新入队新运行。

## finboard_topic_action（✅ #516：1 写，白名单）

正式规格实验可先用 `action="validation_experiment.create"`、`preview_only=true` 读取冻结版本、发布、窗口、门槛和覆盖参数。登记实验时把返回的 `preview_checksum` 放入 payload 的 `expected_preview_checksum`；摘要变化需重新预览。预检和登记均不会揭盲。已登记实验从原课题显式提交一次性揭盲。

探索回测与快照生成可分别用 `finboard_backtest_run`、`finboard_feature_snapshot_job_start` 的 `preview_only=true` 核对生效输入；原工具仍接受直接提交。

课题内**显式执行**入口，与 REST `POST /api/research/topics/{id}/actions` 同一实现。
工具级作用域 `research.write`；运行类动作在服务端再按 `research.run` 强制。
`payload` 按 action 校验，未知字段拒绝（`extra="forbid"`），**没有任何代码字段**。

| action | 作用域 | payload | 链接 entity_type |
|---|---|---|---|
| `run.submit` | research.run | 同 `finboard_run_queue` 入队字段 | research_run |
| `run.replay` | research.run | `run_id` + 原 replay 字段{idempotency_key,requested_by}；声明的 `goal_version` 须等于当前目标版本 | research_run |
| `factor_experiment.create` | research.write | hypothesis/factor_names/dataset_release_id/feature_snapshot_id/plan/comparison_group?/validation_experiment_id? | factor_experiment |
| `code_run.execute` | research.run | `artifact_id` 或 `name`（二选一）+kind=factor+dataset_release_ids+decision_at(+symbols/params) | code_run |
| `validation_experiment.create` | research.write | hypothesis/version_stamp/plan/thresholds?/robustness?/strategy_params_space?/supersedes_id? | validation_experiment |
| `validation_experiment.add_trial` | research.write | experiment_id+parameters+status?+failure_reason? | validation_experiment |
| `validation_experiment.unseal` | research.run | experiment_id(+idempotency_key?/requested_by?) | validation_experiment |

- 共同前置：课题 `active` 且 `goal_version` 等于当前目标版本（`topic_not_active` /
  `goal_version_mismatch`）；`operation_id` 是响应丢失锚：**链接唯一键不足以锚定同一
  产物的第二次动作**，服务端用只追加回执表 `research_topic_action_receipts`
  （`UNIQUE(topic_id, operation_id)`）保证重放返回原结果、不重复执行；同键用于不同
  动作返回 conflict（`operation_id_bound`），并发同键返回 conflict
  （`operation_id_in_flight`，重试即命中回执）。返回 `artifact_created` /
  `link_created` / `replayed` 区分新建与回放。
- `code_run.execute` 只能执行 `research_code_artifacts` 已登记条目（draft 可跑，
  retired 拒绝，active 未晋级拒绝），commit 由服务端固定；要改代码先
  `finboard_research_code_submit` / `rollback`，不要在 payload 里塞 Python
  （所有 action 的 `code`/`module`/`expression` 等键一律 `code_channel_forbidden`）。
- `validation_experiment.unseal` 已揭盲（`final_test_unsealed=true`）返回
  conflict（`already_unsealed`），揭盲不可重做；同 `operation_id` 重放返回原
  job，不会误报已揭盲。新证据请新建实验 + `supersedes_id`。
- 读取：`finboard_topic_read(view=artifacts)` 或 `view=context.experiment_links`；
  OOS 先看 `oos_outcome`，再看 `status`、`trial_budget{used,limit}`、
  `final_test_unsealed`，以及 join 出的最近揭盲任务
  `unseal_job_id/unseal_job_status/unseal_job_error/unseal_job_pending` 与
  `evidence_gaps`（`no_trials` / `final_test_not_unsealed` / `oos_inconclusive` /
  `trial_summary_oversized` / `status_not_terminal` / `run_not_created` /
  `unseal_job_failed|interrupted|cancelled`）。排队中的揭盲任务不要重复入队。
- `operation_id` 在 run 链接与动作回执之间共享：同一键先绑定运行再用于非 run 动作
  返回 conflict（`operation_id_bound`），不会落到 `link_conflict`。
- 失败/拒绝/中断与成功同列展示；动作永不自动触发，保存课题或追加 plan/review
  轮次不会创建 run/job。

## finboard_data_backfill_*(✅ #511:2 只读 + 2 写)

课题缺口 → 全局补数 → 复用发布。复用 `finboard_backtest.data_backfill`
(与 REST `/api/data/backfills` 同源):预检纯读,提交写;执行器只编排既有
`dataset_sync` / `bulk_download` / `quality_repair` / `dataset_publish`,
不复制同步或发布逻辑。补数只产生**新的不可变发布**,旧发布只读。

`spec` 结构 = `{scope(#510 DataScopeSpec), datasets:[{dataset, source?,
adjustment?, start?, end?, symbols?, publish?}], quality_profile?}`;
显式 `start/end` 必须落在 scope 窗口内(否则 `invalid_argument`)。

### finboard_data_backfill_preview
预检缺口范围、支持来源、配额、补齐步骤与发布影响。需要 `research.read`。
- 参数:`spec: object` / `as_of?: str`(ISO 时间)
- 返回:`request_fingerprint` / `scope_checksum` / `plan_checksum` /
  `items[{dataset, source, action, start, end, missing_ranges,
  missing_symbols{count,preview}, covered_by, estimated_requests,
  publish_preview, blockers}]` + `quota` + `overlaps` + `publish_impact` +
  `blockers` / `warnings`
- 纯读:不建请求、不触发同步或发布;日历缺失 / 窗口越界 → `invalid_argument`;
  `item.symbols` 是冻结的补数标的(逐标的数据集),`universe_filters` 是
  大宇宙过滤器;`missing_ranges` 是冻结的缺口区间(执行器只补这些区间)
- 行情批量路径支持单市场 `qfq`。股票、可转债、指数和期货可用 Tushare 或
  AkShare，ETF 用 AkShare 或 yfinance，沪深股票也可用 yfinance。有界且可枚举的
  已登记沪深北 A 股股票日线支持 `source=tushare`、`adjustment=none`。
- 既有发布覆盖命中时回 `action=noop` 和 `covered_by`。待补数据见
  `missing_ranges` 和 `missing_symbols`。不支持的复权配置、来源配置和配额受限原因
  在 `blockers` 中具名返回，例如 `backfill_adjustment_unsupported`。

### finboard_data_backfill_submit(写)
显式提交补数请求，需要 `data.write`。
- 参数:`spec: object` / `expected_plan_checksum?` / `idempotency_key?`
  (缺省 `mcp:<fingerprint>`,等价重试回同一请求)
- 返回:`request_id` / `job_id` / `status` / `created` / `reused` /
  `plan_checksum` / `items`
- 命中幂等键或同 fingerprint 在途请求 → `created=false` 复用;
  提交前复算 plan 与 `expected_plan_checksum` 不一致 → `conflict`
  `backfill_plan_drift`(**必须重新预览**,禁止按旧计划执行);受阻需求落
  `blocked` 请求(不建 job),来源/额度开通后可直接 retry。

### finboard_data_backfill_list
只读:补数请求列表 / 详情。
- 参数:`request_id?`(给了返回详情)/ `status?`(逗号分隔)/ `dataset?` /
  `requested_by?` / `limit?: int = 20`(1..100)/ `offset?: int = 0`
- 返回:列表 `{items, total, limit, offset}`;详情含逐 item 的
  action/status/batch_ids/release_id/error;请求不存在 → `not_found`

### finboard_data_backfill_cancel(写)
协作式取消补数请求(只读模式拒绝)。
- 参数:`request_id: str`
- 返回:`{request_id, status, job_id, cancel_requested}`
- 未完成 item 标 `cancelled`;**已成功 item 的发布不回滚**(发布不可变);
  终态(含 partial)拒绝取消
- 失败/取消后重试**只补剩余项**(新建请求,`retry_of_request_id` 血缘)——
  MCP 侧用 `finboard_data_backfill_submit` 带上剩余 spec 重新提交。

### finboard_audit_query(只读,scope `audit.read`)
研究操作审计查询(#518)。常规研究客户端预设**不含** `audit.read`;需要时由
运维签发审计客户端 `finboard mcp client create --scopes audit.read`。

- 参数:`audit_id?`(给了返回单条)/ `actor?` / `client_id?` / `source?`
  (web|mcp|worker|system)/ `topic_id?` / `entry_id?` / `entity_id?` / `job_id?` /
  `run_id?` / `operation?` / `outcome?`(succeeded|failed|rejected|denied)/
  `from?` / `to?` / `before?`
  (ISO 时间)/ `limit?: int = 100`(1..200)
- 返回:`{event}` 或 `{items, count, has_more, limit, filters, coverage_note}`;
  每条含 `audit_id / occurred_at / actor / actor_type / source / client_id /
  topic_id / entry_id / operation / entity_type / entity_id / outcome /
  result_code / correlation / params_summary / params_digest / error_summary /
  trust`
- `trust=server_observed`(服务端事实)与 `trust=client_declared`(Harness
  上报)并列展示,后者永不覆盖前者;`params_summary` 已脱敏且截断,原文不入库
- 迁移/接入前的写操作没有审计行:空结果 = 「此前无审计记录」,不等于没有操作
- REST 同源:`GET /api/research/audit`、`/api/research/audit/{audit_id}`、
  `/api/research/audit/coverage`

审计只记录 scope_checksum / fingerprint / 数据集清单,不记录完整 symbols;
`POST /api/jobs` 与 `finboard_job_enqueue` 不开放 `data_backfill` kind。

## 冻结发布包（#559）

- `finboard_data_bundle_export(release_ids)` 需 `data.write`。导出原 release ID 与 checksum 到托管目录，返回 `bundle_id`、`checksum`、`archive_bytes`、清单摘要。
- `income_statements`、`balance_sheets` 和 `cashflow_statements` 可各自进入冻结发布包，保留公布版本及 `available_at`。
- `finboard_data_bundle_status(bundle_id | job_id)` 需 `research.read`。读取脱敏文件索引或队列阶段。
- 文件导入走本机 CLI 或 REST/Web 的预览与显式提交。MCP 不接收文件路径。
