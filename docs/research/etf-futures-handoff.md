# FinDashboard 双 ETF 模拟盘与国内期货交接

2026-12-08 · [期货 #636](https://github.com/Caspian-Lin/FinDashboard/issues/636) · [双 ETF #637](https://github.com/Caspian-Lin/FinDashboard/issues/637)

```mermaid
flowchart LR
    A["供应商行情与交易所规则"] --> B["校验并冻结发布"]
    B --> C["正式研究运行与回测"]
    C --> D["样本外验证"]
    D --> E["已验证策略的调仓目标"]
    B --> F["按可用时点回放行情"]
    E --> G["独立模拟账本"]
    F --> G
```

## 一、纳指 ETF 与黄金 ETF

513100.SH 和 518880.SH 的流程从标的登记开始，经过原价研究，最后进入只读行情模拟。两只均以 100 份为一手，最小报价变动为 0.001 元。合成样本用于检验程序。原反馈单的 50 万元账户及课题等真实发布和准入运行齐备后再启动。

| 环节 | 已有入口 | 真实数据到手后复核 |
| --- | --- | --- |
| 标的和日线 | 定向登记两只 ETF，Tushare 补未复权日线，按新 ID 冻结数据和校验和 | 两只均有全窗口覆盖，成交量用份、成交额用元 |
| 正式研究 | fixed_etf 月末等权规格，经离线 worker 生成 RR- 和逐阶段产物 | 用实际盘初临停、限价与分红拆分记录复跑。回读每腿 50% 名义目标和实际持仓 |
| 模拟盘 | v2 只读会话保存月末目标和对应行情证据，次交易日开始撮合 | 用实际集合竞价、时段状态、收盘金额和 IOPV 驱动。账户回读订单、成交、可用资金及权益 |
| 成本和公司行动 | 成交按累计委托额扣佣金。经手费可单列在全佣内。公司行动记录到账现金、拆分份额及尚未到账的登记 | 券商费表、分配和拆分回单到手后逐笔核对 |

### 从账户到第一次前瞻决策

1. 用 [双 ETF 原价研究手册](fixed-etf-verified-raw.md) 定向登记、补两只原价日线，再构建日状态和公司行动证据包。历史原价研究使用日线开盘估算和一次续单。模拟盘按实际送达的时段行情推进，分别留存估算和前瞻结果。
2. 用手册的 `fixed_etf` 模板发布策略并生成 completed 的 RR-。两腿各占 50% 时，默认风险贡献上限 0.35 在数学上无法满足。按手册显式登记等权对照的覆盖值，读回策略、参数、发布和结果校验和。
3. 在模拟工作台选择同一策略版本和准入 RR-，填写该运行的原价信号发布 ID。选「只读行情」「使用开盘、盘中和结算行情」「固定等权 ETF 月末前瞻」。50 万元的单腿名义目标约 25 万元，单笔委托和单标的上限需显式覆盖目标。例如两项各 260,000 元。核对后启动。API 使用 `source_mode=readonly_market`、`schema_version=v2`、`forward_decisions=true`。
4. 行情接入方先回放决策前至少 20 个完整沪市交易日的两只收盘成交额。按可用时间顺序提交开盘和收盘。月末两只收盘均可见后，在页面点「生成月末决策」，也可调用 `POST /api/simulation/sessions/{id}/forward-decisions` 或 `finboard_sim_decision_forward`。接着提交下一交易日开盘事件。行情重投沿用同一事件 ID 和内容。休市、缺收盘或缺交易所日历时按回执补证据。
5. 基准档用前 20 日成交额中位数的 1%、每边 5 bp、最少半个价位、最多五个交易日。压力档另建会话，用 0.25% 和 20 bp。默认采用双边全佣万三及每笔委托最低 5 元。单笔委托累计成交 250,000 元时扣 75 元，累计成交 10,000 元时扣 5 元。拿到券商协议后，可用 `matching.etf_commission_rate` 和 `matching.etf_commission_min` 同时覆盖。知道全佣包含的经手费率时可填 `matching.etf_exchange_fee_rate`，账本单列估算分项。卖出款在成交日进入权益，下一交易日进入可买余额。
6. 用 `decisions`、`fills`、`ledger` 和 `report` 回读。对 2026-09-17 的 513100.SH 先对照 09:30 临停、10:30 恢复的实测行情。IOPV 连同发布时间一起提交，缺值记 `missing`。Web 报告和只读 `finboard_sim_report` 汇总三个完整持仓月的末日权益、净收益、回撤、费用和纳指 ETF 溢价贡献。前月末须有双腿收盘，观察月的每个交易日须有两腿收盘且两腿均有持仓。缺失收盘、未持有和 IOPV 缺失分别列日期，未完成原因从报告与审计回读。 [513100 盘初临停公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-09-17/513100_20260917_CVNO.pdf) · [模拟盘 API 和账本口径](../simulation_trading.md)

### ETF 数据建议

- 原价日线先用 Tushare 的场内基金日线。日限价单独取 ETF 专用接口。集合竞价另有接口和授权，先让账户试取两只各一个月。 [场内基金日线](https://tushare.pro/document/2?doc_id=127) · [ETF 涨跌停](https://tushare.pro/document/2?doc_id=491) · [ETF 集合竞价](https://tushare.pro/document/2?doc_id=493)
- IOPV、集合竞价和盘中数据优先向上证所信息网络或授权商要同一批次样本。索样单写明 513100、518880、竞价成交量、交易状态、场内价格、IOPV 和各自发布时间。分红、拆分和停复牌以基金公司及上交所公告核查，现金金额以回单为准。 [上证所行情历史数据](https://www.sseinfo.com/services/assortment/historical/)

## 二、期货数据、研究、模拟与回放

接入按六个交易场所分别记录规则。中金所覆盖 IF、IH、IC、IM。国内商品分上期所、上期能源、大商所、郑商所和广期所，上期所先验 AU、AG，再按场所各取一个商品品种。合约交易记录使用 `IF2612.CFFEX` 或 `AU2612.SHFE` 这类真实交割月代码。主连在研究和比较中使用，交易账本只记可交易合约。

| 要解决的问题 | 使用的证据和产物 |
| --- | --- |
| 行情能否用于研究 | 具体合约生命周期、按场所标记开闭市的日期、带可见时点的原价、昨结算和正式结算价、持仓量、有效费表、限价与保证金 |
| 信号和换月怎么计算 | 期货动量按各日选中的活跃月份计算。换月日也只用同一个月份自身的前后价格计算变动。旧合约先平，成功后新合约才开 |
| 怎么验成交和资金 | 日级研究用已知量约束下的次日开盘估算。整手、乘数、价位、开仓和平仓费、保证金随具体合约。成交及日结算驱动持仓和权益 |
| 怎么用盘中数据 | 冻结分钟和一档快照。历史分钟按可见时点生成回放事件，成交以上一完整分钟价格及当时已知的分钟量为代理。L1 快照留作观测 |
| 怎么对比和复核 | 正式 RR- 可做确定性重放。已发布基线可走研究规格验证和费用、滑点、资金压力档。样本外窗口及一次性揭盲按原流程 |

### 数据源怎么选

| 用途 | 推荐候选 | 采购或接入前要确认 |
| --- | --- | --- |
| 六场所逐合约历史日线 | Tushare `fut_basic`、`fut_daily`、`fut_trade_cal`。各所日报交叉核查 | 日期覆盖、开高低收、昨结算、结算、成交量与持仓量。成交额按供应商单位只换算一次。结算报告中的费率时间不能直接当开盘前已知规则。 [期货日线](https://tushare.pro/document/2?doc_id=138) · [交易结算参数](https://tushare.pro/document/2?doc_id=141) |
| 期货 Tick 和分钟 | 先比对天勤专业版和米筐 RQData。每个实际月份各导一份。中金所或商品交易所官方授权产品用于核验 | 区分 L1 或 L2 快照、成交明细、逐笔委托和撤单。拿到时间戳、顺序号、数量单位、盘口层数和缺口说明。 [天勤历史下载](https://doc.shinnytech.com/tqsdk/latest/reference/tqsdk.tools.download.html) · [米筐行情 API](https://rqdatad-us2.ricequant.com/doc/rqdata/python/generic-api) |
| 交易所原始产品 | 中金所的历史 Level-2 快照可对照中国投资信息（CIIS）。商品期货再向各场所授权方核样 | 历史可交付清单、授权存储和使用范围、补投能力。 [CIIS 中金所历史数据](https://www.ciis.com.hk/hongkong/sc/historicaldata1/his_introduction/index.shtml) · [上期所授权信息](https://www.shfe.com.cn/services/information/namelist/) · [上期能源授权信息](https://www.ine.cn/services/information/namelist/) · [大商所飞创](https://www.dfitc.com.cn/) · [易盛交易所行情资讯](https://www.esunny.com.cn/exchange/info/134) · [广期所](https://www.gfex.com.cn/) |

交易所公开日报适合补日级结算和核对。按官网爬取六场所全历史 Tick 缺少已核实的统一公开入口、历史档案和完整性证据。需要 Tick 时，先用授权历史文件或 API 拿样本。优先索取 IF 和 AU 各两个相邻月份、普通交易日、周五夜盘归下一交易日、一次换月和一次交易状态异常。再补其他场所样本。盘口快照只记录采样当时的报价和数量，逐笔撮合或排队还需要相应的数据粒度和撮合模型。

### 到手后怎么走

1. 按场所把已授权数据整理成合约、日记录、交易日历三个 JSONL 文件。盘中样本单独放第四个 JSONL。先按明确合约和短窗口抽样，保留原始文件摘要、供应源及供应时区。夜盘日期使用交易所交易日，事件时间保留实际时刻。对于费率比例和每手固定费用分别填写。保证金及费表记录首次可见时间。
2. 构包后预览再导入。`-bars` 帮助目录、候选和基准读取，`-execution` 提供信号与结算证据，`-intraday` 提供盘中样本。更新源或规则时，新建发布 ID。
3. 用 `futures_tsmom` 发布策略，声明具体合约和月内或日级决策日历。主发布选未复权 bars，同时冻结 `futures_execution_daily`。使用 DataScope 时先取预览并提交同一个 `data_scope_resolution_id`。指定基准时确保同一 bars 主发布中有该基准的对应窗口。默认需较长预热，模板最长回看 252 个交易日。执行样本至少提供每个品种两个相邻月窗口，确保有换月证据。
4. 读回 RR- 的三档资金可行性和订单。比如按 IF 的 300 元/点合约乘数，一手名义价值可能高于 50 万元档的单合约限制。先核对输出的手数和无法成交原因。已成交的订单复算结算时点、保证金和最终现金。历史研究默认按交易所日结算入账，压力档可单独检查费用、滑点和资金变动。
5. 历史模拟会话绑定同一策略和准入 RR-，选择「历史回放」和 v2。如果试验含期货空头，显式允许空头并核对模拟风控上限。先按可见时点提交决策日的冻结收盘和正式结算。会话时钟达到该决策的 `decision_at` 后，选择「回放期货决策」，填该 RR- 的原始决策 ID。REST 可向 `POST /api/simulation/sessions/{id}/forward-decisions` 提交 `actor`、`source_run_id` 和 `source_decision_id`。服务从冻结调仓计划取多空和整数手。空计划保留原持仓与挂单。
6. 接着推送下一交易日的开盘、分钟和结算事件，核对订单与权益。换月时旧腿未全成交，新腿等待。旧腿带剩余数量终止，新腿撤销。重投沿用原事件 ID。分钟按结束后可见的价量估算。实际开盘价和当时可见的成交量用独立 `open` 事件。
7. 选定供应商后对接其字段转换和只读行情进程。进程要按可见时点投递、保存检查点、断线补投同 ID，并在真实文件和交易所或券商证据上验收。真实资金额度、CTP 真机、交易所程序化申报和实盘风控属于独立验收。

```powershell
uv run finboard data bundle build-futures futures-sample.zip --contracts contracts.jsonl --daily daily.jsonl --calendar calendar.jsonl --intraday intraday.jsonl --source vendor_daily --intraday-source vendor_intraday --release-prefix futures-sample-v1 --start 2025-06-11 --end 2025-06-24
uv run finboard data bundle preview futures-sample.zip
uv run finboard data bundle import futures-sample.zip
uv run finboard data bundle export-futures-replay --execution-release futures-sample-v1-execution --intraday-release futures-sample-v1-intraday --symbol AU2508.SHFE --start 2025-06-16 --end 2025-06-16 | Set-Content -Encoding utf8NoBOM replay.jsonl
```

以上导出命令使用 PowerShell 7。回放多份合约可重复传 `--symbol`，输出统一按可见时间排序。带时区的事件时间可能以 UTC 序列化，交易日字段保留交易所口径。每行可作为 `POST /api/simulation/sessions/{id}/market-events` 的请求体。进程可将策略决策和行情按证据时点交替提交。 [期货字段、单位和最小样例](futures-data-import.md) · [发布包导入说明](release-bundles.md) · [模拟盘 API](../simulation_trading.md)

## 本轮验收的边界

隔离 PostgreSQL 与合成行情覆盖日历变化、临停、成交容量、费用、换月、账本、恢复和幂等性。156 项最终链路专项与 218 项 Web 测试通过。期货 CLI 已从空库跑通构包、预览、导入和导出，核对前一自然日夜盘与两合约结算的回放顺序。完整只读行情、实际费表、真实开盘及三个月前瞻结果依赖选定的数据源。日级开盘及分钟成交都带模型假设，证据里区分粒度。

按项目端到端验收核对时，本轮在模拟域检查账户、委托、成交、持仓、账本和恢复。数据和费用对账完成后，实盘准入依次走研究、回测、样本外、行情回放、模拟、影子和小资金验证。 [端到端验收](../../phase1_doc.md#34-端到端验收测试)
