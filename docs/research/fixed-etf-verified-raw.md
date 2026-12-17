# FinDashboard 双 ETF 原价研究交接

本流程研究 513100.SH（国泰纳斯达克 100 ETF）和 518880.SH（华安黄金 ETF）的月末等权组合。两只均在上交所交易，以 100 份为一手，最小价位为 0.001 元，支持当日回转。研究发布记录各自的分类和上市日。
[纳指 ETF 产品概要](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-03-19/513100_20260319_RA9X.pdf) · [黄金 ETF 产品概要](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-03-06/518880_20260306_F316.pdf) · [上交所 ETF 交易规则问答](https://www.sse.com.cn/assortment/fund/etf/question/c/c_20240118_5734754.shtml)

## 1. 登记和冻结原价

1. 调 `finboard_etf_sync`，传入 `catalog_symbols=["513100.SH","518880.SH"]`，先预览，随后传 `dry_run=false` 写入。REST 可用 `POST /api/instruments/etf-register`，字段为 `symbols` 和 `dry_run`。此操作读取产品目录，登记完成后可用 `finboard_instrument_get` 查到标的。
2. 以两只标的、沪市日历、明确的决策窗及预热和估值尾部调用数据范围预览。使用 `bars_adjustment="none"`，补数明细声明 `dataset="bars"`、`source="tushare"`、`adjustment="none"`、`publish=true`。补数预检后提交同一计划，读回作业、新发布 ID 和逐标的覆盖。如用数据范围提交运行，携带其预览返回的 `data_scope_resolution_id`。
3. Tushare 的 `fund_daily` 保存场内未复权开高低收，成交量从手转成份，成交额从千元转成人民币元。逐接口页与权限总表的积分写法存在差异，以账号实际取样权限为准。先查两只各一个月，再决定扩展区间。 [Tushare 场内基金日线](https://tushare.pro/document/2?doc_id=127) · [Tushare 权限表](https://tushare.pro/document/1?doc_id=108)

## 2. 提供日频状态和公司行动

证据包绑定上一步原价发布的 ID 和 SHA-256。准备一份 UTF-8 JSON，按下表填写。两只标的都需覆盖原价共同上市的区间，从最早预热日到最后估值日。

| 字段 | 填写要求 |
| --- | --- |
| `schema_version` | `etf_execution_evidence_v1` |
| `source` | 简短来源、版本或内部数据批次标识，使用小写 ASCII 字母、数字、点、连字符或下划线 |
| `calendar_reference`、`sessions` | 日历出处和该发布窗的全部已开市交易日。日期按 `YYYY-MM-DD` 去重并升序排列 |
| `action_coverage` | 每只 ETF 都提供能对账的公司行动覆盖证据引用，即使整段没有公司行动 |
| `daily_constraints` | 每只 ETF 每个交易日一行。给出 `symbol`、`trade_date`、带时区的 `available_at`、`evidence_url`、`limit_status`、`adj_factor` 和 `suspension_events` |
| `corporate_actions` | 每次实际现金分配或正向拆分一行。给出 `symbol`、带时区的 `available_at`、`evidence_url`、公告日 `announcement_date`、登记日 `record_date` 及除权日 `ex_date`。现金金额填 `cash_per_share_pre_tax`（元/份）并给 `pay_date`，拆分填 `bonus_per_share`（每旧份增加的份数）并给 `listing_date` |

`limit_status="reported"` 需要实际的 `up_limit` 和 `down_limit`，单位元/份。已核实无涨跌幅限制填 `verified_no_limit`。证据缺口填 `unverified`，运行会记录该日无法撮合。未停牌写空数组，全天停牌写 `["S:"]`，盘初临停写 `["S:09:30-10:30"]`。有日线且全天停牌、缺日线且未证明全天停牌、缺交易日状态、复权因子变动却无对应事件都会得到具名错误。现金按已冻结的每份金额到账。数据接入时需要拿基金公告及实际净到账凭证核对每份金额。

数据候选是 Tushare `etf_limit`、`fund_adj` 和 `fund_div`，临停和拆分以交易所与基金公司公告交叉核对。Tushare 在 2026 年 9 月将 ETF 限价数据迁往 `etf_limit`。有集合竞价验收需求可另核验 `etf_auction`，官方注明从 2025 年 1 月开始且需要单独开权。
[Tushare ETF 限价](https://tushare.pro/document/2?doc_id=491) · [Tushare 基金接口表](https://tushare.pro/document/1?doc_id=108) · [Tushare 更新日志](https://tushare.pro/document/1?doc_id=9) · [Tushare ETF 集合竞价](https://tushare.pro/document/2?doc_id=493) · [513100 盘初临停公告示例](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-09-17/513100_20260917_CVNO.pdf)

在仓库根目录运行以下命令。将参数中的路径和代码版本换成实际值。

```powershell
uv run python -m scripts.build_etf_execution_bundle --raw-release data_releases/RAW_RELEASE_ID --input etf-evidence.json --output etf-evidence.zip --code-version GIT_COMMIT
uv run finboard data bundle import etf-evidence.zip
```

发布脚本打印日频状态和公司行动两个发布 ID 及校验和。日状态缺限价证据和仅用日线开盘价估算撮合会保留在质量报告。重新提交或扩展区间需要重新生成证据包。
[研究数据包导入说明](release-bundles.md)

## 3. 生成并复核正式 ResearchRun

用 `finboard_strategy_template(kind="fixed_etf")` 生成规格，验证并发布后在 `finboard_run_queue` 提交。模板以纳指 ETF 作默认比较基准。复核其它基准时，需由信号主发布同时冻结该基准。策略的两腿必须有当期价格和固定分类。对这个模板，同一份原价日线可以同时作信号主发布和原价撮合发布。可以另有一份信号发布，只要两只 ETF 同样有完整覆盖和分类。

```json
{
  "strategy_id": "nasdaq_gold_fixed",
  "strategy_version": 1,
  "dataset_release_ids": ["RAW_RELEASE_ID"],
  "idempotency_key": "nasdaq-gold-raw-1",
  "code_version": "GIT_COMMIT",
  "initial_capital": "500000",
  "parameters": {
    "decision_schedule": {"kind": "monthly"},
    "execution_price_mode": "verified_raw",
    "raw_open_policy": {"version": "settled_open_retry_v1"},
    "execution_release_ids": {
      "raw_bars": "RAW_RELEASE_ID",
      "daily_constraints": "DAILY_CONSTRAINTS_ID",
      "corporate_actions": "CORPORATE_ACTIONS_ID"
    }
  },
  "portfolio_config": {
    "max_risk_contribution": 1.0,
    "max_weight_per_sleeve": 0.5
  },
  "fee_config": {
    "commission_rate": 0.0003,
    "minimum_commission": 5,
    "sell_tax_rate": 0,
    "slippage_bps": 5
  }
}
```

风险贡献默认 0.35 对两腿组合在数学上不可行，预检会阻止运行。上例用 `1.0` 显式取消单资产风险贡献上限，只用于执行固定 50/50 对照。要保留风险贡献约束，需提高到可行阈值并接受组合可能减仓留现金。每腿实际持仓会受整手、费用、可买资金、停牌、涨跌停和容量影响。费率和原价及证据的发布校验和随运行冻结。

历史 `settled_open_retry_v1` 支持次一交易日开盘，并在再下一交易日续单一次。尝试使用前序最多 20 个有量交易日的均量估算容量，历史结果属于日线估算。反馈单中的集合竞价实际成交、五次续单和前 20 日成交额中位数需要真实行情及只读模拟流水。真实行情接入后，需对照券商费表、临停公告、实际竞价成交和分配回单另做验收。

首次完成后检查两腿 50% 名义目标、临停日拒绝且成交记在可交易日、整手、价格刻度、买卖手续费和印花税、分红现金及拆分份额，以及账户权益能从原价账本复算。最后将完成的 `RR-`、相同策略版本与信号发布作为只读模拟会话的来源。
