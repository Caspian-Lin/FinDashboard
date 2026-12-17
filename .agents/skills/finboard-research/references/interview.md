# 在外部助手中把想法变成可检验的问题

## 先判断用户需要什么

- 只想看某只股票、数据样本或已有结果，直接查真实工具结果，说明日期、来源、样本和局限。
  只有用户想保存、持续追踪或验证一个想法时才建题。不要要求安装交易软件或填写仓库路径。
- 续接时先读 `finboard_topic_read(topic_id="RT-…", view="context")`。若已带访谈，预览同一题。
  没有访谈的旧题保留原来的目标与来源。暂停和已关闭课题只读，需要恢复时走原生命周期。
- 新题先把用户已经说清的内容整理成答案，调用 `finboard_topic_interview_preview`。
  只追问 `next_question.prompt` 所需的信息，选项用中文说。用户一次回答多个问题就一起填。
  例如“我只看 000001.SZ，想拿二十天，涨 5% 就行”，先追问“盘中摸到就算，还是第 20 个交易日收盘也要达到？”。
  用户说的是持仓成本、离场规则或不支持的条件时，说明差异，不把它偷换成买入价触价。
  不确定的交易所和股票身份先查证，不从简称猜代码。用户不清楚如何选时给出建议并说清假设。

## 只归档结构化答案

| 字段 | 含义与可选值 |
| --- | --- |
| `scope` | `one` 单只、`watchlist` 自选、`main_board` 沪深主板、`a_shares` 全部 A 股 |
| `symbols` | 单只或自选时必填，数组，1 到 20 个不同的六位代码加 `.SH`、`.SZ` 或 `.BJ`。单只只能填一个 |
| `signal` | `trend` 量价、`value` 估值、`quality` 盈利质量、`combined` 综合趋势估值与盈利质量、`pullback` 主板五日跌幅至少 8% 结合市盈率、市净率、换手与低波动筛选 |
| `horizon_sessions` | 1 到 250 个交易日，买入日算第 1 天 |
| `success` | `net_gain` 持有到期扣费后盈利、`touch` 期间盘中触及、`close_above` 到期收盘达标、`close_confirmed` 期间收盘达标、`exit_net_gain` 收盘达标或到期后下一开盘试算退出的扣费净盈利 |
| `target_pct` | 除 `net_gain` 外必填，上涨百分数，大于 0 且不超过 100。5 表示 5% |
| `check` | `close` 每天收盘后、`intraday` 盘中、`weekly` 每周末。仅表示看盘能力，不能证明会在提示价格成交 |
| `loss_limit_pct` | 大于 0 且小于 100 的亏损提醒百分数，或 `observe` 表示暂不设线、先看历史风险。它不会触发卖出 |
| `min_success_pct` | 用户明确给出最低达标比例时才填，大于 0 且不超过 100。例如“70% 的情况上涨 5%”，这里填 70，`target_pct` 填 5。两者都只是待检验要求 |
| `budget_cny` | 可选，每次拟投入的整数元，1 到 100000000。只有用户愿意把它保存在可被研究读者访问的课题和历史版本时才填 |

不要传原始对话、账户信息、实际持仓或凭据。省略字段沿用旧值，`null` 清除当前值。历史版本仍保留。
范围改变时重新确认名单。改为到期扣费盈利后无需目标涨幅。

### 与机会页对照

只在用户明确选择 `pullback` 时对照主板回撤规则。买入日为第 1 日，第 2 日至末日分开统计盘中触价和收盘达标。
收盘达标或到期后按下一开盘试算退出。只核对 5、10、20 个交易日、1% 至 30% 的整数目标、1 至 500000 整元预算。
`opportunity_fit=check_evidence` 仅提示参数可比，仍须查实际结果、样本口径与验证状态。未给预算仍可建题，请保留空值并避免推断可负担性。
`separate_test` 需另行检验，不得拿这套规则替代 `combined`、`quality`、固定到期收盘或超范围的研究。
不要为套用现有结果擅改用户目标。

## 草稿、确认和修订

以下是工具参数示意。用实际回执替换占位值，每个新题用独立随机幂等键。

1. 只有 `research.read` 时可全程预览。每次传完整已知答案，未存的内容不会跨请求保留。
   直接给出预览并说明尚未保存。具备 `research.write` 且用户要建题时，先建一次草稿。

   ```text
   finboard_topic_interview_save(mode="draft", idempotency_key="interview-83de72", answers={"scope":"one","symbols":["000001.SZ"],"horizon_sessions":20})
   ```

2. 保存或重试用返回的 `topic_id` 和当前 `revision`。首次请求超时只用原键原内容重试。
   续填可以继续存草稿，或仅预览。回显 `question`、`review`、`criteria` 与 `assumptions`。
   明确触价不等于能成交，历史比例不保证未来收益。用户可以修正或暂存。

   ```text
   finboard_topic_interview_preview(topic_id="RT-…", answers={"signal":"combined","success":"touch","target_pct":5,"check":"close","loss_limit_pct":4})
   ```

3. 只有 `ready=true` 且用户已核对时才确认。带上刚才预览的同一增量、版本和摘要。
   若先保存了完整草稿，按新版本重新预览，可不传增量。不要把示例的版本号当成真实版本。

   ```text
   finboard_topic_interview_save(mode="confirm", topic_id="RT-…", expected_revision=1, preview_checksum="<刚才的摘要>", answers={"signal":"combined","success":"touch","target_pct":5,"check":"close","loss_limit_pct":4})
   ```

4. 已激活课题也按第 2、3 步修订，保留旧目标版本。遇到 `conflict` 或丢失确认回执，
   先按原 ID 回读，核对是否已保存，再向用户展示变化。不得用旧摘要盲重试。
   打开 `goal.source` 对应的核验结果可找到历史 `entry_id`。目标只反映助手归档的用户意图。
   草稿和确认均不会启动回测、补数或自动交易。只有另行开展了实际研究，才记录研究轮次和记忆。

## 返回结果

优先直接回复结论和关键数字。有需要时再用 `links` 中的路径跳转课题、个股或机会页。
已知可信 Web 地址时拼成可点击链接。端口未知时给相对路径，勿把 MCP 地址当成 Web 地址。
精确复盘按实际记录给 `/research/symbol?symbol=000001.SZ&date=YYYY-MM-DD&release=…&run=…`，
省略不存在的参数并对值编码。链接只带定位字段。不要带预算、凭据或原始对话。
没有历史检验结果时直接说“尚未检验”，不要给出虚构胜率或目标价。
