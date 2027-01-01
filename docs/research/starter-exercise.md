# FinDashboard 入门练习 · 同期比较

## 练习 v1

问题是“每周调整一次的组合，在这段合成行情里能跑赢基准吗？”使用扣除费用后的组合区间收益减去同期基准收益。差值大于 0 才叫跑赢，差值为 0 叫持平，负值表示跑输。没有基准数据就不能下结论。还要报告从先前高点到随后低点的最大回撤。

使用 `synthetic-starter-v1` 的 8 个合成候选 FBDEMO01.SH 至 FBDEMO08.SH。FBDEMOIDX.SH 只用于比较。决策期为 2024-01-02 至 2024-02-23，之前 100 个交易日用于准备指标，之后 1 个交易日用于估值。起始资金为 200000 元。每周按动量 80% 和低波动 20% 的复合得分选择标的，使用等权政策及既有研究约束。策略为 `synthetic-starter-momentum` 版本 1。

随版报告展示同一套输入的参考结果。打开报告只读。复现需逐步确认导入、保存草稿、激活目标、保存策略、发布版本、预检和运行。已有匹配的内容可以复用。数据、文档或策略不一致时，应暂停并核对来源。完成后从练习或课题的运行记录打开本人报告。练习用的数据不反映真实行情，结果不具备正式样本外验证效力，也不会进入模拟或实盘。

## Exercise v1

Did a weekly portfolio beat the benchmark over this synthetic period? Compare portfolio return after costs with same-period benchmark return. Outperformance requires a positive difference. Zero means a tie. A negative difference means underperformance. With no benchmark return, leave the comparison unknown. Also report the largest decline from a previous peak.

Use the eight synthetic candidates FBDEMO01.SH through FBDEMO08.SH and the comparison-only FBDEMOIDX.SH from `synthetic-starter-v1`. Make weekly decisions from 2024-01-02 through 2024-02-23 with 100 warm-up sessions, one final valuation session and CNY 200,000. Strategy `synthetic-starter-momentum` version 1 combines 80% momentum and 20% low volatility with equal weighting and the existing research constraints.

Reading the included report changes nothing. Confirm each step to reproduce it, reusing matching items. Stop to check mismatched inputs. Open your own report from the exercise or the topic's runs. This synthetic exercise provides no formal out-of-sample evidence and starts no simulation or live trading.

## 可复核来源 / Reproduction

- `scripts/build_research_starter.py` 生成合成数据，固定随机种子、日历范围和发布日期。
- `uv run pytest tests/integration/test_research_starter_run.py` 在独立测试库中导入、发布、预检、运行并重连回读。测试从实际结果生成 `starter-reference.json` 到测试临时目录，逐项核对 `web/src/lib/starter-reference.json` 的输入、费用、收益和每日权益。指标或格式改变时需复核缘由，不自动更新随版样例。
