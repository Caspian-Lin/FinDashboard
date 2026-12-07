# FinDashboard 期货数据交接

期货数据从供应方导出的文件进入冻结发布。交付已用股指期货 IF 和黄金期货 AU 的合成样本验证。正式数据验收需要补行情、合约日历、按日规则和它们实际发布时间的证据。

期货月份合约使用统一代码。股指期货在中金所 `CFFEX`。商品场所覆盖上期所 `SHFE`、上期能源 `INE`、大商所 `DCE`、郑商所 `CZCE` 和广期所 `GFEX`。例如 `IF2506.CFFEX`、`AU2508.SHFE`、`SC2512.INE`。构包也识别天勤的 `CFFEX.IF2506` 形式。郑商所三位短码如 `SR509.CZC` 要随行给 `delivery_month=2025-09-01`，才能确定具体年月。连续合约和主连仍可用已有的基准发布。

## 准备本地文件

每个文件用 UTF-8 JSONL，一行一个 JSON 对象。执行日表和盘中样本按合约连续分组。组内按交易日，盘中再按行情时刻和顺序号递增。数字建议用十进制字符串保存，日期用 `YYYY-MM-DD`，时间用带时区的 ISO 8601。以下说明和示例使用北京时间 `+08:00`。盘中时间戳支持微秒精度，时间相同的记录由顺序号区分。

| 文件 | 必需字段和含义 |
| --- | --- |
| `contracts.jsonl` | `symbol`、`name`、`list_date`、`last_trade_date`、`available_at`。`available_at` 是合约资料首次可用时点。有适用交割窗口时提供 `delivery_start_date`。三位郑商所代码另填 `delivery_month`。 |
| `calendar.jsonl` | `exchange`、`cal_date`、`is_open` 和 `source`。每个所选交易所须覆盖整个发布窗内的自然日，含明确关市的周末与节假日。 |
| `daily.jsonl` 身份与时间 | `symbol`、`source`、`rules_source`、`trade_date`、`session_open_at`、`session_close_at`、`available_at`、`rules_available_at` 和 `trading_status`。夜盘开盘时间可以在前一个开市日，收盘时间落在 `trade_date`。 |
| `daily.jsonl` 行情 | `open`、`high`、`low`、`close`、`settlement_price`、`previous_settlement_price`、`volume`、`amount`、`open_interest`。本日及昨结算价需有官方依据。 |
| `daily.jsonl` 执行规则 | `upper_limit`、`lower_limit`、`multiplier`、`tick_size`、`margin_rate`，以及 `open_fee_rate`、`open_fee_per_lot`、`close_fee_rate`、`close_fee_per_lot`、`close_today_fee_rate`、`close_today_fee_per_lot`。`0` 表示该项据实为零。 |
| `intraday.jsonl` 可选 | `symbol`、`source`、`trade_date`、`kind`、`event_at`、`available_at` 和 `sequence`。同一合约在一份样本发布使用同一事件种类。 |

- `available_at` 取整行行情及官方结算都有可验证的发布时间。`rules_available_at` 指当日费率、限价、保证金等整套规则已经可取到的时刻，需早于或等于会话开盘。交易所和供应方任一字段在后来更正时，保留原时点证据和修订记录，另发新版本。同一发布中相邻交易日的结算与昨结算需勾稽一致。
- 每个合约从上市日至最后交易日，发布窗内的开市日都要有一行。`trading_status` 为 `trading`、`close_only`、`suspended` 或 `no_trade`。停牌或零成交需明确记录，量额填零，四价可同时为空，仍须提供可核对的官方结算与规则。`last_trade_date` 和 `delivery_start_date` 由合约表写入每个冻结日行。
- `volume` 和 `open_interest` 用整数手，`amount` 用人民币元。按 Tushare `fut_daily` 映射时，`pre_settle` 和 `settle` 分别对应昨结算和本日结算，`vol`、`oi` 按原手数，`amount` 万元乘 `10000`。费率和保证金率写小数比例，`0.12` 代表 12%。每手固定手续费以人民币元计价。核对供货方的单边或双边成交统计与交易所实际口径。 [Tushare 期货日线](https://tushare.pro/document/2?doc_id=138)
- `minute_bar` 表示一分钟结束时的 OHLC、分钟增量 `volume` 和 `amount`，需填这六项。`l1_snapshot` 表示一档快照，必填 `cumulative_volume`，可以附 `last_price`。`bid_price`/`bid_size` 和 `ask_price`/`ask_size` 在对应方向有档位时成对提供。每个交易日快照序列严格递增、累计手数不倒退。快照保留同一时间戳的真实序列先后。
- `event_at` 表示行情发生时刻，`available_at` 表示实际收到该记录的时间。盘中样本需要落在执行日表给定的会话内。覆盖率是有数据的交易日比例，样本报告保留 `sample_completeness_unverified`。完整逐笔成交、逐笔委托和盘口重建各自需要对应授权资料及单独验收。

### 最小单日样本

下面三段依次保存为 `contracts.jsonl`、`calendar.jsonl`、`daily.jsonl`。示例为合成行情，能用于验证构包和目录，正式趋势研究仍需要足够预热、决策和尾部估值交易日。

```json
{"symbol":"IF2506.CFFEX","name":"股指期货测试合约","list_date":"2025-05-19","last_trade_date":"2025-06-20","delivery_start_date":"2025-06-20","available_at":"2025-05-16T18:30:00+08:00"}
```

```json
{"exchange":"CFFEX","cal_date":"2025-06-16","is_open":true,"source":"fixture_calendar"}
```

```json
{"symbol":"IF2506.CFFEX","source":"fixture_daily","rules_source":"fixture_rules","trade_date":"2025-06-16","session_open_at":"2025-06-16T09:30:00+08:00","session_close_at":"2025-06-16T15:00:00+08:00","available_at":"2025-06-16T15:50:00+08:00","rules_available_at":"2025-06-16T08:00:00+08:00","open":"3800","high":"3804","low":"3798","close":"3802","settlement_price":"3801","previous_settlement_price":"3799","volume":100,"amount":"114030000","open_interest":1000,"upper_limit":"4178.8","lower_limit":"3419.2","multiplier":"300","tick_size":"0.2","margin_rate":"0.12","open_fee_rate":"0.000023","open_fee_per_lot":"0","close_fee_rate":"0.000023","close_fee_per_lot":"0","close_today_fee_rate":"0.00023","close_today_fee_per_lot":"0","trading_status":"trading"}
```

## 冻结和登记

在包含 `build-futures` 命令的开发版本，使用仓库根目录的 CLI。先离线构包，再在目标研究实例核对并登记。命令 `preview` 和 `import` 使用目标实例的数据库与发布根目录配置。

```powershell
uv run finboard data bundle build-futures futures-20250616.zip --contracts contracts.jsonl --calendar calendar.jsonl --daily daily.jsonl --source fixture_daily --release-prefix futures-20250616-v1 --start 2025-06-16 --end 2025-06-16
uv run finboard data bundle preview futures-20250616.zip
uv run finboard data bundle import futures-20250616.zip
```

额外指定 `--intraday intraday.jsonl --intraday-source fixture_l1` 输入盘中样本。包使用标准 `finboard-release-bundle-v1` 格式，其中期货执行日表和盘中样本的 schema 版本为 `v1`。

| 发布 ID 后缀 | 数据集 | 用途 |
| --- | --- | --- |
| `-bars` | `bars`，数据集名 `multi_asset_mixed` | 原价日线、资产目录和 `DataScope` 主发布。无成交日保留在覆盖统计，价格文件只记真实四价。 |
| `-execution` | `futures_execution_daily` | 正式期货研究的信号、执行规则、结算与估值。`available_at` 控制可见性，`rules_available_at` 确认规则在开盘已知。 |
| `-intraday` | `futures_intraday` | 按交易日存储分钟或一档快照样本，可查序列及覆盖。清单采用 `1d` 表示交易日分区，实际粒度由各行 `kind` 区分。 |

同一包可按原 ID 和 checksum 重试导入。修订资料用新 `--release-prefix` 重新构包，保留旧发布以便复核。保留供应方原始文件校验和、取数时间、规则公告出处和授权规格。由对应授权的本地数据操作人员构包和登记。MCP 读取目录使用 `research.read`，通过 `finboard_data_catalog_list`、`finboard_data_catalog_get` 和 `finboard_dataset_release_instruments` 验收。 [通用冻结发布包](release-bundles.md)

研究范围使用 `universe.markets=["future"]`，在 `explicit_symbols` 逐个填真实月份合约，`bars_adjustment=none`。`datasets.required` 填 `bars` 和 `futures_execution_daily`，锁定对应两个发布 ID，核对预览给出的 `resolution_id`。历史月份合约可能上市不足默认的 60 日，选择它们时按研究设计显式设置 `universe.filters.min_listing_days`。系统按被选合约场所复核开闭市和窗口范围。


## 数据源候选

| 途径 | 适用场景与拿样要求 |
| --- | --- |
| Tushare | 先拿月份合约和日线，核对交易所结算、手数和成交额。结算参数可补证据，历史费率和保证金的盘前有效时间另向数据供应方核实。分钟数据需单独授权。 [日线](https://tushare.pro/document/2?doc_id=138) · [结算参数](https://tushare.pro/document/2?doc_id=141) |
| 天勤 TqSdk 专业版 | 有历史分钟和标签为 tick 的导出。按具体合约分别下载，避免多合约同表按第一合约时间轴对齐。先用原始样本确认记录是行情快照还是逐笔明细。 [DataDownloader](https://doc.shinnytech.com/tqsdk/latest/reference/tqsdk.tools.download.html) |
| 米筐 RQData | 可比较内地期货月份合约的历史日频、分钟和 tick 接口。要求提供六场所覆盖表和样例，检查历史已退市合约、时间字段与序列。 [RQData API](https://rqdatad-us2.ricequant.com/doc/rqdata/python/generic-api) |
| 交易所和授权行情商 | 交易所明细和公告用于核对官方结算、规则、交易日。以上期所为例，实时行情接入指引描述登录后的快照及增量服务。历史逐笔采购时逐所确认是成交、委托还是快照，并确认授权范围。 [上期所行情接入指引](https://www.shfe.com.cn/services/technology/technical_download/201906/P020240320683540957803.pdf) |

公开网页适合采集明确公开的日表及规则公告。Tick 研究更适合先核验授权下载或行情接入，再验证延迟、丢包、顺序号和数据分发条件。仅凭公开行情图或定时网页采样无法恢复逐笔序列。

## 拿到数据后验收

1. 先拿 IF 和 AU 各两个交割月份，至少覆盖一次换月，以及一次周末前后的夜盘。再从每个商品场所各补一个合约，复核日历、代码、手数和报价单位。
2. 按交易所对账开盘、结算、合约乘数、单日上下限、保证金、开仓／平仓／平今费率。让供应方给出实际可见时间、历史修订及覆盖声明，优先保留可追溯的公告或采集时间。
3. 对同一天下载分钟和快照样本，检查累计量、夜盘交易日、同时间戳排序、端点覆盖及时间戳精度。供应方可说明授权、历史最早日期、缺口和序列编号含义后再扩大采购。
