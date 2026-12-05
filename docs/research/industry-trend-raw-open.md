# FinDashboard 原价开盘研究

## 冻结数据

- `dataset_sync` 显式指定 `quarterly_income_statements` 可逐标的获取 Tushare 类型 1、2、3。`income_statements` 发布需至少冻结报告期、公告日、报表类型、修订标志 `update_flag` 和 `basic_eps`。仅有公告日期时，按上海时间次日零点生效。跨年按季度序号定位。非一季度使用直接单季 EPS，计量基础不明的拆送转股区间及冲突修订有具名缺失原因。 [利润表字段](https://tushare.pro/document/2?doc_id=33)
- `industry_membership_history` 摄取申万分类区间，`industry_memberships` 在数据目录可查且可冻结。每次独立同步可登记新观测。研究先对每个成员键取 `available_at <= decision_at` 的最新观测，再应用 `effective_from <= 业务日 < effective_to`。区间结束为空表示仍在生效，重拉缺行不构成撤销证据。源端仅给出业务日期时，以响应收齐时间作为可见下界。不同申万版本可以并存，同一版本在同日的多个一级归属记为冲突。 [行业成员字段](https://tushare.pro/document/2?doc_id=335)
- `H00300.CSI` 和 `H00852.CSI` 分别为沪深 300 和中证 1000 日频收盘全收益指数。主 bars 发布的逐标的清单保留代码、来源、日历、校验和及 `index_return_basis=total_return_daily_close`。如源端仅有收盘点位，日线存储的 OHLC 同为收盘，成交量和成交额置零。全收益指数只用于研究比较，开盘价格读取拒绝。 [中证指数计算](https://www.sse.com.cn/market/sseindex/calculation/c/10765000/files/fa4fc087fde8418d8f86265d511446bd.pdf#page=38)

## 运行预检与复算

从 `multi_factor` 模板构建发布规格。设 `execution_model.timing=next_open`，`portfolio_policy` 等权、12 个持仓上限、目标股票敞口 0.9。候选池保留沪深 A 股、历史风险警示和退市过滤，`universe.ranking` 留空，`selection_limit` 覆盖所绑定的股票池。关闭规格或 `risk_config` 中生效的 `portfolio_drawdown_derisk` 规则。保留正式组合硬约束。

对同一冻结发布和参数，分别提交 A、B、C。下面是运行字段示例。行业基准值按已冻结的指数代码填写，范围预览需要包含主基准、同敞口基准和行业基准。入队检查两条全收益基准从 200 交易日预热起点到估值末日的收盘覆盖，以及每期行业基准的 61 交易日收盘覆盖。显式决策列表中的日期都需要留出冻结开盘执行与续单窗口。

```json
{
  "parameters": {
    "execution_price_mode": "verified_raw",
    "decision_schedule": {"kind": "monthly"},
    "raw_open_policy": {"version": "settled_open_retry_v1", "delay_sessions": 0},
    "industry_rotation": {
      "version": "industry_trend_v1",
      "variant": "B",
      "taxonomy": "SW2021",
      "industry_benchmarks": {"一级行业代码": "冻结全收益指数代码"}
    }
  },
  "benchmark_config": {"symbol": "H00852.CSI", "exposure_symbol": "H00300.CSI"},
  "fee_config": {"stamp_duty_schedule": "cn_stock_stamp_duty_v1"}
}
```

`verified_raw` 同时需要用 `parameters.execution_release_ids` 绑定 `raw_bars`、`daily_constraints`、`corporate_actions`。`dataset_release_ids` 绑定唯一 bars 主发布，以及 `daily_metrics`、`industry_memberships`、`income_statements`。决策留足至少 200 个交易日的历史和最后一次续单的估值尾部。调试可以声明一小组 `custom` 决策日期。

三组均在上海时间 18:00 使用当时可见的流通市值分位、上市历史、20 日成交额中位数、行业有效归属和四期可比单季 EPS。有效 EPS 低于共同池的 85% 时运行具名终止，并提供分行业的分子与分母。入选行业为相对宽基 60 日全收益最强的三分之一，在行业内按确定性分位排序。A 使用价格分数，B、C 各使用 50% 价格和盈利加速分数。权重槽位 7.5%，单股上限 8%，单行业上限 25%。当沪深 300 全收益收盘低于 200 日均线，C 的目标按 `40/90` 缩放。名单不足时保留现金。个股历史收益以已核公司行动和原价计算。

`settled_open_retry_v1` 采用原价开盘、昨收参考的申报数量和盘前可用现金。当天卖出款按日频假设在收盘时可用，剩余合格委托在下一交易日开盘重试一次。`delay_sessions=1` 将首开盘和续单各移后一交易日，费税按实际成交日选择。订单工件保存现金与数量依据，逐日账本计入成交、公司行动和权益。流动性上限沿用冻结模型的历史成交量参与率，开盘竞价容量仍需时段数据校准。

同敞口报告将上日收盘的股票市值除以上日净权益，再乘当日全收益指数收益。现金按零息处理，公司行动应收从可投资股票敞口扣除。报告附指数发布校验和、逐日对比区间和权重时点。这一比较覆盖收盘到收盘的日频收益。

## 数据验收范围

Tushare 的浦发银行样本在开发窗内取得 32 份累计、27 份单季和 17 份单季修订。2024-12-30 冻结时点的四期可比检查报 `quarterly_eps_missing_value_q_minus_1`。全市场利润表批量接口需要额外授权。

两个全收益指数的 2020-01-02 至 2024-12-30 样本发布各有 1,211 个交易日。逐日回读与源端收盘一致，开盘读取触发拒绝。临时验收发布的清单 SHA-256 为 `b12d9fbafff8e31dd22a6b4c11b3bb06cc05dbb7e4e7be3984a53405d8e71383`。

申万源接口的小样本未能提供可证明开发窗历史已知的成员资料。月度 EPS 覆盖、行业归属补证、行业全收益历史和真实开发窗联合账本仍需完整发布后验证。2026 年独立保留窗保持封存。
