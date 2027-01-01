<h1 align="center">FinDashboard</h1>

<p align="center">
  <strong>Auditable quantitative research, bounded by design.</strong><br>
  A modular Python and PostgreSQL platform for point-in-time A-share research, controlled agent workflows, isolated simulation, and a human-owned trading core.
</p>

<p align="center">
  <a href="./README.zh-CN.md">简体中文</a> ·
  <a href="https://caspian-lin.github.io/FinDashboard/">Interactive demo</a> ·
  <a href="./docs/demo/README.md">Demo notes</a>
</p>

<p align="center">
  <a href="https://github.com/Caspian-Lin/FinDashboard/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Caspian-Lin/FinDashboard/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/Caspian-Lin/FinDashboard/actions/workflows/pages.yml"><img alt="GitHub Pages" src="https://github.com/Caspian-Lin/FinDashboard/actions/workflows/pages.yml/badge.svg"></a>
  <a href="./LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-0ea5e9"></a>
</p>

> [!WARNING]
> FinDashboard is a research and engineering project, not investment advice or a hosted trading service. Live broker activation remains behind manual validation gates. The software is provided as-is, without warranty.

## What FinDashboard is

FinDashboard is built around one premise: **a research agent is only as trustworthy as the system in which it operates.** It does not let an LLM connect to a broker or mutate positions. Instead, it gives external agents a least-privilege research surface while the platform enforces reproducibility, point-in-time discipline, validation gates, and domain isolation.

- **Frozen evidence:** data releases, strategy specifications, manifests, fees, constraints, artifacts, and result checksums remain traceable.
- **Point-in-time by construction:** every decision input obeys `available_at <= decision_at`; code sandboxes receive physically isolated data mounts.
- **Promotion through evidence:** research moves through screen, backtest, OOS validation, simulation, shadow, and small-capital gates.
- **Negative results persist:** refuted hypotheses are registered with evidence so later sessions cannot silently repeat them.
- **Live authority stays human:** orders, position mutation, credentials, broker connectivity, and the Kill Switch are never exposed as agent tools.

## See the evidence loop

The [interactive demo](https://caspian-lin.github.io/FinDashboard/) follows one hypothesis through frozen data, factor definition, OOS validation, ResearchRun lineage, portfolio constraints, isolated simulation, and job audit. The product window stays pinned while the evidence advances with the page.

The media is captured from the real English UI and local research database. Empty simulation state and unavailable agent footage remain explicit rather than being replaced with fabricated performance.

> [Open the demo](https://caspian-lin.github.io/FinDashboard/) · [Read the storyboard and verification record](./docs/demo/README.md)

## Check recent performance

Open **Stock & exit review** to compare a fixed single-holding study at five starting balances. A fresh visit uses ¥50,000 as an example. Switch between the continuous account and a cash start at the first close of each period. Inspect fills, drawdowns and net returns alongside price indices and historical cash rates. The calculator separates price changes, net returns on invested funds and returns on the full budget. [See the calculation and evidence limits](docs/research/rounds/2027-01-01-opportunity-review/report.md).

Enter a buy price and a hypothetical exit in the calculator. Expand **Budget range for this lot count** to see which budgets buy the same number of shares, the outlay for another lot and how that changes net profit or loss. The comparison leaves your budget unchanged.

The topic page links to the original data, runs, validation and rounds. Look up releases by symbol and date before requesting more data. Previewing gaps requires no submission. Backtests and research reports use their own archived benchmarks.

## Architecture

FinDashboard is a **modular monolith**. Research, simulation, and live trading share one deployable application and PostgreSQL instance, but use separate state models, queues, and authority boundaries.

```mermaid
flowchart TB
    HUMAN["Human operator"] --> WEB["React console"]
    AGENT["External agent harness<br/>Codex · OpenCode · ZCode · DeepSeek Harness"] -->|"sanitized and audited MCP calls"| MCP

    subgraph APP["FinDashboard modular monolith"]
        WEB --> API["FastAPI + WebSocket control plane"]
        HUMAN --> CLI["finboard CLI / composition root"]
        MCP["Standalone MCP server<br/>research tools only"] --> RESEARCH
        API --> RESEARCH["Research and data domain<br/>sync · frozen releases · factors · backtest · OOS · ResearchRun"]
        CLI --> RESEARCH
        RESEARCH --> PORTFOLIO["Portfolio pipeline<br/>hard constraints · capital feasibility · research orders"]
        PORTFOLIO -->|"published strategy + completed run targets"| SIM["Simulation domain<br/>independent SIM-* ledger"]

        API --> LIVE["Live trading kernel<br/>orders · positions · accounts · pre-trade risk"]
        CLI --> LIVE
        SCHED["finboard-scheduler<br/>live-only scheduling"] --> LIVE
        LIVE --> REC["Reconciliation + recovery"]
        LIVE --> BROKER["One configured broker adapter<br/>QMT or Mock"]

        RESEARCH --> JOBS["Research background_jobs + workers"]
        RESEARCH --> PG[("PostgreSQL 16<br/>research · simulation · live table sets")]
        PORTFOLIO --> PG
        SIM --> PG
        LIVE --> PG
    end

    RESEARCH -->|"PIT-isolated input mount"| SANDBOX["One-shot code sandbox<br/>no network · read-only root · non-root · resource limits"]
    SANDBOX -->|"quality-gated snapshots or target weights"| RESEARCH
    RESEARCH --> FILES["Local data_cache + immutable data_releases"]

    GUARD["Hard boundary: research and simulation never write live order, fill, or position state"]
    GUARD -.-> RESEARCH
    GUARD -.-> SIM
    GUARD -.-> LIVE
```

The two execution lanes are intentionally different:

- `background_jobs` serves research, data, backtest, and performance work.
- `finboard-scheduler` serves the trading kernel and is never exposed through MCP.

The MCP registry has no order placement, cancellation, position mutation, broker connection, credential probing, or Kill Switch tools.

## System boundaries

| Domain | What it owns | Non-negotiable boundary |
|---|---|---|
| Research | datasets, factor snapshots, experiments, backtests, `RR-*`, artifacts | Never writes live `orders`, `fills`, `positions`, or live audit semantics |
| Simulation | `SIM-*` sessions, paper orders, fills, positions, cash | Accepts published strategies and completed ResearchRun targets only; no broker connection or auto-promotion |
| Live trading | order lifecycle, positions, accounts, risk, reconciliation, recovery | Human-controlled; one account, one configured broker, one market during the current phase |
| Agent runtime | research planning, controlled MCP calls, versioned code submission | Deny-all by default; submitted code executes only in a one-shot sandbox |

## Core capabilities

### Research and data

- Dataset sync and immutable releases with quality gates, manifests, and checksums
- Point-in-time factor assembly, user-factor series, and reproducible feature snapshots
- Single-shot and multi-period backtests with explicit decision schedules
- Pre-registered OOS validation and one-way final-test reveal
- Unified ResearchRun lineage, artifacts, replay, reports, and durable job recovery

### Portfolio and simulation

- Long-only portfolio pipeline with concentration and risk-contribution constraints
- Discrete-lot solving, fee modeling, and three-tier capital feasibility
- Independent simulation ledger with paper orders, fills, positions, cash, and audit history

### Controlled agent research

- Audited MCP tools for research, data, factors, strategies, runs, jobs, reports, and memory
- Versioned Python submission with import and filesystem restrictions
- One-shot sandboxes with no network, read-only inputs, and resource limits. Windows uses AppContainer and Job Objects. Development and server deployments can use Docker.
- Promotion lifecycle from draft and screen through OOS validation to active artifacts
- External agent harnesses drive it over loopback MCP with a revocable per-client Bearer
  credential and a scope preset; **tested end to end with Codex CLI and external OpenCode**,
  while DeepSeek Harness and ZCode remain pending (no verified config path yet). The
  client-agnostic Skill lives in `.agents/skills/finboard-research/`; per-client setup and
  the tested/pending table are in [docs/agent-integration.md](docs/agent-integration.md).
  Configure desktop clients in the native manager. For server deployments, issue each
  credential with the CLI.

## Quick start

For Windows 11 x64, download the native Research Edition MSIX and its SHA-256 checksums from the same GitHub release. Select **Set up and open workspace** on first launch. The manager prepares the local database and opens the workspace when ready. The bundled synthetic example works offline with the system WebView2 runtime. Market data keys and external agents are optional. [GitHub Releases](https://github.com/Caspian-Lin/FinDashboard/releases) · [Windows desktop guide](docs/research-desktop.md)

The source checkout below runs the development stack. For a standalone Docker research server, use the versioned image and Compose configuration. [Docker research server guide](docs/research-edition.md)

Prerequisites: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 18+, and PostgreSQL 16.

```bash
git clone https://github.com/Caspian-Lin/FinDashboard
cd FinDashboard
make install
make web-install
docker compose up -d
cp .env.example .env
make migrate
make test
make dev
```

Open `http://localhost:5173`. The trading console uses a **Mock broker** by default. Configure database credentials in `.env`; do not enable QMT until the machine-verification gates in the project roadmap are complete.

`make dev` reclaims eligible research sandbox inputs after more than 30 days of inactivity. See the [development guide](docs/dev-guide.md#4-一键启动开发环境) for retention and the opt-out setting.

Useful checks:

```bash
uv run pytest tests/unit/ -v
uv run pytest tests/integration/ -v
uv run ruff check packages/ tests/
uv run mypy .
```

## Repository map

```text
packages/
  finboard-app/           composition root, CLI, settings, embedded runtime startup
  finboard-api/           FastAPI REST and WebSocket control plane
  finboard-data/          data sync, PIT releases, manifests, quality gates
  finboard-backtest/      factor research, replay, validation, ResearchRun execution
  finboard-simulation/    independent paper-trading ledger
  finboard-mcp/           least-privilege, audited research tool surface
  finboard-research-kit/  SDK available inside submitted-code sandboxes
  finboard-core/          trading kernel, event bus, orders, positions, accounts
  finboard-risk/          pre-trade checks and Kill Switch
  finboard-reconcile/     broker reconciliation and restart recovery
  finboard-scheduler/     live-kernel scheduled tasks
  finboard-broker*/       broker abstractions plus Mock, QMT, and CTP packages
  finboard-persistence/   SQLAlchemy models, repositories, migrations
  finboard-shared/        domain models, identifiers, errors, runtime utilities
web/                      React console for research and human trading control
docs/research/            canonical agent roadmap, findings, and research rounds
docs/memory/              cross-session engineering decisions and operational traps
docs/demo/                GitHub Pages demo, media, and recording plan
```

## Project status

- **Research platform:** operational for data publishing, factors, backtests, OOS validation, ResearchRuns, portfolio construction, simulation, and reporting.
- **Agent layer:** operational for least-privilege MCP research, sandboxed code execution, promotion gates, audits, and durable research memory.
- **Live trading core:** implemented and Mock-broker tested. Real QMT activation remains paused pending machine verification, instrument metadata completion, and continuous-run validation.

The current phase prioritizes research data releases, factor experiments, ResearchRuns, portfolio constraints, simulation, and performance pipelines. Advanced execution algorithms and multi-account routing are intentionally out of scope.

## Documentation

- [Development guide](./docs/dev-guide.md)
- [External agent integration](./docs/agent-integration.md) — per-client MCP setup, tested / pending matrix, and migration from the retired built-in workbench (#520).
- [MCP client credentials and scopes](./docs/mcp-client-auth.md)
- [Research data operations](./docs/research/data-ops.md) — the shared data base Web entry point is `/data` (overview / datasets / sync & publish / tech detail).
- [Research workbench paths and performance checks](./docs/research/web-workbench-verification.md)
- [Research roadmap and findings](./docs/research/)
- [One stock at a time](./docs/research/rounds/2026-12-17-single-rank/report.md) — open `/research/opportunities?mode=single` or call `finboard_opportunity_single` to review a rolling CNY 5,000 account, same-day ranks, fees and drawdown. Use `finboard_opportunity_carry_scan` for local dividend rankings. Independent forward validation is still missing.
- [Stock screening and exit review](./docs/research/rounds/2026-12-17-opportunities/report.md) — use `finboard_opportunities` for the separate event study. A complete market scan ranks eligible pullbacks by five factors. Scores do not predict the probability of profit.
- [Demo plan and verification](./docs/demo/README.md)
- [Production-grade system plan](./phase1_doc.md)

## License

Released under the [GNU Affero General Public License v3.0](./LICENSE). If you offer a modified version as a network service, you must make the corresponding source available under the same license.

研究复核入口：研究课题页保存非线性轮次、精确证据与下一步；策略说明书展示冻结规则及实际方向。契约见[研究课题与冻结说明书](docs/research/workspace-contract.md)，执行模型局限见[执行误差与数据粒度](docs/research/execution-uncertainty.md)。

确定性复核与压力：REST `/api/research/diagnostics` 和 MCP 共用分段指标、可比性、白名单决策投影及有限压力矩阵；配置计划与执行结果分开展示。正式规格验证通过 `kind=research_spec` 冻结完成的已发布multi_factor基线，复用原研究管线，登记已用窗口并一次性揭盲；不以注册表载体替代。见[复核操作手册](docs/research/verification-playbook.md)与[正式验证契约](docs/research/formal-validation-contract.md)。

#504/#505 原始评测日志和研究查询快照保存在仓库外本地目录 `../FinDashboard-research-archives/`；脚本通过 `FINBOARD_RESEARCH_ARCHIVE_ROOT` 可指定其他仓库外目录。PR 只保留报告、精简证据、复现参数与文件哈希索引；索引不提供公开原始数据下载，失败记录仍完整保留在本地。
