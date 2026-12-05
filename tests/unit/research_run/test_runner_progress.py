"""research_run 分阶段进度上报单元测试(issue #188;phase 编码 #308)。

不依赖 PostgreSQL:用 InMemoryResearchRunStore + 固定样本 DecisionSequenceAdapter
验证 Coordinator 在 ``stage x decision`` 粒度回调 ``progress(done, total, phase)``:

* 每次决策落库后回调 13 个阶段,报告开始和工件落库后各回调一次;
* phase 命名:决策执行期 ``research_run:<stage>#<序号>@<YYYY-MM-DD>``(issue
  #308 的决策级编码,序号 1-based);REPORT 段保持 ``research_run:report``,
  终态 phase 仍由执行器/协调器按 status 收口;
* 已知计划期数时,total 固定为 13N+2,最后一个单元由 worker 成功收口;
* 进度回调抛错不影响运行状态机(尽力而为可观测性)。
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import cast

import pytest

from finboard_backtest.research_run import (
    DECISION_STAGE_COUNT,
    DecisionBundle,
    DecisionSequenceAdapter,
    InMemoryResearchRunStore,
    ResearchPosition,
    ResearchPositionSide,
    ResearchRunCoordinator,
    ResearchRunStatus,
)
from finboard_backtest.research_run.runner import research_run_work_total

from .conftest import fixed_report

_SINGLE_TOTAL = research_run_work_total(1)
_TWO_TOTAL = research_run_work_total(2)

#: 固定样本 decision_factory 的 business_date(index=0 → 2024-01-02)。
_DECISION_DATE = "2024-01-02"


def _expected_stage_phases(index: int, date_text: str) -> list[str]:
    """决策执行期 phase 期望序列(issue #308 编码,序号 1-based)。"""

    return [
        f"research_run:{stage}#{index}@{date_text}"
        for stage in (
            "universe",
            "features",
            "signals",
            "targets_before_constraints",
            "constraints",
            "targets_after_constraints",
            "risk_exits",
            "targets_after_risk",
            "capital_feasibility",
            "rebalance_plan",
            "orders",
            "fills",
            "ledger",
        )
    ]


class _ProgressRecorder:
    """记录 (done, total, phase) 回调序列。"""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int | None, str | None]] = []

    async def __call__(
        self, done: int, total: int | None, phase: str | None
    ) -> None:
        self.calls.append((done, total, phase))


async def _run_with_progress(manifest, adapter, reporter) -> None:
    record = await ResearchRunCoordinator(InMemoryResearchRunStore()).execute(
        manifest,
        adapter,
        progress=reporter,
    )
    assert record.status is ResearchRunStatus.COMPLETED, record.error_summary


def _single_decision_adapter(manifest, decision) -> DecisionSequenceAdapter:
    return DecisionSequenceAdapter(
        strategy_kind="ma_cross",
        decisions=(decision,),
        report=fixed_report("ma_cross", decision),
    )


def _two_decision_adapter(manifest, first, second) -> DecisionSequenceAdapter:
    # 第二段决策必须反映前一决策累积持仓(200 股/80k 现金),否则
    # Coordinator 的「持仓必须由成交驱动」校验会失败。
    report = replace(
        fixed_report("ma_cross", second),
        decision_count=2,
        order_count=2,
        fill_count=2,
    )
    return DecisionSequenceAdapter(
        strategy_kind="ma_cross",
        decisions=(first, second),
        report=report,
    )


def _second_decision(decision_factory) -> DecisionBundle:
    return cast(
        DecisionBundle,
        decision_factory(
            index=1,
            positions=(
                ResearchPosition(
                    symbol="510300.SH",
                    position_side=ResearchPositionSide.LONG,
                    quantity=Decimal("200"),
                    average_price=Decimal("100"),
                    market_price=Decimal("100"),
                    market_value=Decimal("20000"),
                    realized_pnl=Decimal("0"),
                    unrealized_pnl=Decimal("0"),
                ),
            ),
            cash=Decimal("80000"),
            market_value=Decimal("20000"),
        ),
    )


@pytest.mark.asyncio
async def test_single_decision_reports_each_stage_once(
    manifest_factory, decision_factory
) -> None:
    manifest = manifest_factory()
    decision = decision_factory()
    adapter = _single_decision_adapter(manifest, decision)
    reporter = _ProgressRecorder()

    await _run_with_progress(manifest, adapter, reporter)

    assert len(reporter.calls) == DECISION_STAGE_COUNT + 2
    phases = [phase for _, _, phase in reporter.calls]
    # 决策执行期 phase 携带决策级上下文(#308:#序号@日期);REPORT 段原样。
    assert phases == [*_expected_stage_phases(1, _DECISION_DATE), *(["research_run:report"] * 2)]


@pytest.mark.asyncio
async def test_single_decision_done_total_counts(
    manifest_factory, decision_factory
) -> None:
    manifest = manifest_factory()
    decision = decision_factory()
    adapter = _single_decision_adapter(manifest, decision)
    reporter = _ProgressRecorder()

    await _run_with_progress(manifest, adapter, reporter)

    for index, (done, total, phase) in enumerate(reporter.calls[:-2]):
        assert done == index + 1
        assert total == _SINGLE_TOTAL
        assert phase is not None
        assert phase.startswith("research_run:")
    assert reporter.calls[-2:] == [
        (_SINGLE_TOTAL - 2, _SINGLE_TOTAL, "research_run:report"),
        (_SINGLE_TOTAL - 1, _SINGLE_TOTAL, "research_run:report"),
    ]


@pytest.mark.asyncio
async def test_two_decisions_keep_planned_total(
    manifest_factory, decision_factory
) -> None:
    manifest = manifest_factory()
    first = decision_factory()
    second = _second_decision(decision_factory)
    adapter = _two_decision_adapter(manifest, first, second)
    reporter = _ProgressRecorder()

    await _run_with_progress(manifest, adapter, reporter)

    assert len(reporter.calls) == _TWO_TOTAL
    first_segment = reporter.calls[: DECISION_STAGE_COUNT]
    second_segment = reporter.calls[
        DECISION_STAGE_COUNT : DECISION_STAGE_COUNT * 2
    ]
    for index, (done, total, _) in enumerate(first_segment):
        assert done == index + 1
        assert total == _TWO_TOTAL
    for index, (done, total, _) in enumerate(second_segment):
        assert done == DECISION_STAGE_COUNT + index + 1
        assert total == _TWO_TOTAL
    # phase 序号随决策递增(#308):第 1 段 #1,第 2 段 #2(日期 2024-01-03)。
    assert [phase for _, _, phase in first_segment] == _expected_stage_phases(
        1, "2024-01-02"
    )
    assert [phase for _, _, phase in second_segment] == _expected_stage_phases(
        2, "2024-01-03"
    )
    done, total, phase = reporter.calls[-1]
    assert (done, total) == (_TWO_TOTAL - 1, _TWO_TOTAL)
    assert phase == "research_run:report"


@pytest.mark.asyncio
async def test_progress_failure_does_not_break_run(
    manifest_factory, decision_factory
) -> None:
    manifest = manifest_factory()
    decision = decision_factory()
    adapter = _single_decision_adapter(manifest, decision)

    async def boomy_progress(done, total, phase) -> None:
        del done, total, phase
        raise RuntimeError("observability channel down")

    record = await ResearchRunCoordinator(InMemoryResearchRunStore()).execute(
        manifest,
        adapter,
        progress=boomy_progress,
    )

    assert record.status is ResearchRunStatus.COMPLETED, record.error_summary
