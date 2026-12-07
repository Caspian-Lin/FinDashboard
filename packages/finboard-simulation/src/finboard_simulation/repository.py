"""模拟域 SQLAlchemy 仓储。

本仓储只访问 ``simulation_*`` 表以及只读的研究策略/运行表。它不导入或访问
实盘 ``AccountModel``、``OrderModel``、``FillModel``、``PositionModel``。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_data.releases import DatasetQualityStatus, ReleaseDatasetKind
from finboard_persistence.models import (
    ResearchCodeArtifactModel,
    ResearchDatasetReleaseModel,
    ResearchRunArtifactModel,
    ResearchRunModel,
    ResearchStrategySpecModel,
    SimulationAccountModel,
    SimulationAuditModel,
    SimulationDecisionModel,
    SimulationFillModel,
    SimulationLedgerModel,
    SimulationMarketEventModel,
    SimulationOrderModel,
    SimulationPositionModel,
    SimulationSessionModel,
    TradeCalModel,
)
from finboard_shared.types import BarPeriod, Market


class SimulationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def checkpoint(self) -> None:
        await self.session.commit()

    async def add_account(
        self,
        *,
        account_id: str,
        name: str,
        initial_cash: Decimal,
        currency: str,
    ) -> SimulationAccountModel:
        row = SimulationAccountModel(
            simulation_account_id=account_id,
            name=name,
            mode="simulation",
            status="active",
            currency=currency,
            initial_cash=initial_cash,
            cash=initial_cash,
            frozen_cash=Decimal("0"),
            margin_used=Decimal("0"),
            equity=initial_cash,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_account(
        self, account_id: str, *, for_update: bool = False
    ) -> SimulationAccountModel | None:
        stmt = select(SimulationAccountModel).where(
            SimulationAccountModel.simulation_account_id == account_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_accounts(self, *, limit: int = 100) -> list[SimulationAccountModel]:
        stmt = (
            select(SimulationAccountModel)
            .order_by(SimulationAccountModel.created_at.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def add_session(
        self,
        *,
        session_id: str,
        account_id: str,
        source_mode: str,
        strategy_id: str,
        strategy_version: int,
        strategy_checksum: str,
        validation_run_id: str,
        data_release_id: str,
        config: dict[str, object],
        reset_of_session_id: str | None = None,
    ) -> SimulationSessionModel:
        row = SimulationSessionModel(
            simulation_session_id=session_id,
            simulation_account_id=account_id,
            mode="simulation",
            source_mode=source_mode,
            status="created",
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            strategy_checksum=strategy_checksum,
            validation_run_id=validation_run_id,
            data_release_id=data_release_id,
            config=config,
            clock={
                "current_at": None,
                "speed": config["clock_speed"],
                "trade_date": None,
            },
            promotion_status="not_evaluated",
            reset_of_session_id=reset_of_session_id,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_session(
        self, session_id: str, *, for_update: bool = False
    ) -> SimulationSessionModel | None:
        stmt = select(SimulationSessionModel).where(
            SimulationSessionModel.simulation_session_id == session_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_sessions(
        self,
        *,
        account_id: str | None = None,
        statuses: Iterable[str] | None = None,
        limit: int = 100,
    ) -> list[SimulationSessionModel]:
        stmt = select(SimulationSessionModel)
        if account_id is not None:
            stmt = stmt.where(SimulationSessionModel.simulation_account_id == account_id)
        if statuses is not None:
            stmt = stmt.where(SimulationSessionModel.status.in_(tuple(statuses)))
        stmt = stmt.order_by(SimulationSessionModel.created_at.desc()).limit(limit)
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_strategy_version(
        self, strategy_id: str, version: int
    ) -> ResearchStrategySpecModel | None:
        stmt = select(ResearchStrategySpecModel).where(
            ResearchStrategySpecModel.strategy_id == strategy_id,
            ResearchStrategySpecModel.version == version,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_research_run(self, run_id: str) -> ResearchRunModel | None:
        stmt = select(ResearchRunModel).where(ResearchRunModel.run_id == run_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_code_artifact(
        self, *, kind: str, name: str, commit: str
    ) -> ResearchCodeArtifactModel | None:
        """读取精确的 active+passed user_code 引用,用于模拟入口晋级门。"""
        stmt = (
            select(ResearchCodeArtifactModel)
            .where(
                ResearchCodeArtifactModel.kind == kind,
                ResearchCodeArtifactModel.name == name,
                ResearchCodeArtifactModel.commit == commit,
                ResearchCodeArtifactModel.status == "active",
                ResearchCodeArtifactModel.promotion_status == "passed",
            )
            .order_by(ResearchCodeArtifactModel.created_at.desc())
        )
        return (await self.session.execute(stmt)).scalars().first()

    async def signal_traces(
        self,
        *,
        run_id: str,
        source_decision_id: str,
        trace_ids: Iterable[str],
    ) -> set[str]:
        expected = tuple(trace_ids)
        if not expected:
            return set()
        stmt = select(ResearchRunArtifactModel.trace_id).where(
            ResearchRunArtifactModel.run_id == run_id,
            ResearchRunArtifactModel.decision_id == source_decision_id,
            ResearchRunArtifactModel.stage == "signals",
            ResearchRunArtifactModel.trace_id.in_(expected),
        )
        return set((await self.session.execute(stmt)).scalars().all())

    async def decision_evidence(
        self,
        run_id: str,
        decision_id: str,
        *,
        stages: tuple[str, ...] = ("signals", "targets_after_risk"),
    ) -> dict[str, ResearchRunArtifactModel]:
        stmt = select(ResearchRunArtifactModel).where(
            ResearchRunArtifactModel.run_id == run_id,
            ResearchRunArtifactModel.decision_id == decision_id,
            ResearchRunArtifactModel.stage.in_(stages),
        )
        rows = (await self.session.execute(stmt)).scalars()
        return {row.stage: row for row in rows}

    async def latest_decision_date(self, run_id: str) -> date | None:
        artifact = ResearchRunArtifactModel
        stmt = select(func.max(artifact.payload["business_date"].as_string())).where(
            artifact.run_id == run_id, artifact.stage == "targets_after_risk"
        )
        result = (await self.session.execute(stmt)).scalar_one_or_none()
        return date.fromisoformat(result) if result is not None else None

    async def next_trading_date(self, exchange: str, after: date) -> date | None:
        stmt = select(func.min(TradeCalModel.cal_date)).where(
            TradeCalModel.exchange == exchange,
            TradeCalModel.cal_date > after,
            TradeCalModel.is_open.is_(True),
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def futures_replay_bars_checksum(self, release_id: str, day: date) -> str | None:
        release = ResearchDatasetReleaseModel
        stmt = select(release.release_checksum).where(
            release.release_id == release_id,
            release.manifest["dataset_kind"].as_string() == ReleaseDatasetKind.BARS.value,
            release.period == BarPeriod.D1.value,
            release.adjustment == "none",
            release.start_date <= day,
            release.end_date >= day,
            release.quality_status.in_(
                (DatasetQualityStatus.PASSED.value, DatasetQualityStatus.WARNINGS.value)
            ),
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def release_instrument(
        self, release_id: str, symbol: str
    ) -> tuple[dict[str, object], str, str] | None:
        release = ResearchDatasetReleaseModel
        instrument = func.json_array_elements(release.manifest["instruments"]).column_valued(
            "instrument", joins_implicitly=True
        )
        stmt = select(instrument, release.release_checksum, release.adjustment).where(
            release.release_id == release_id, instrument.op("->>")("code") == symbol
        )
        row = (await self.session.execute(stmt)).one_or_none()
        return (row[0], row[1], row[2]) if row is not None else None

    async def calendar_dates(self, exchange: str, start: date, end: date) -> dict[date, bool]:
        stmt = (
            select(TradeCalModel.cal_date, TradeCalModel.is_open)
            .where(TradeCalModel.exchange == exchange, TradeCalModel.cal_date.between(start, end))
            .order_by(TradeCalModel.cal_date)
        )
        return dict((await self.session.execute(stmt)).tuples().all())

    async def trading_dates(
        self, exchange: str, *, after: date | None = None, through: date, limit: int
    ) -> list[date]:
        stmt = select(TradeCalModel.cal_date).where(
            TradeCalModel.exchange == exchange,
            TradeCalModel.cal_date <= through,
            TradeCalModel.is_open.is_(True),
        )
        if after is not None:
            stmt = stmt.where(TradeCalModel.cal_date > after)
        stmt = stmt.order_by(TradeCalModel.cal_date.desc()).limit(limit)
        return list((await self.session.execute(stmt)).scalars())

    async def prior_turnovers(
        self, session_id: str, symbol: str, dates: list[date], *, before: datetime
    ) -> list[Decimal]:
        events = SimulationMarketEventModel
        stmt = (
            select(
                events.payload["trade_date"].as_string(),
                events.payload["amount"].as_string(),
            )
            .where(
                events.simulation_session_id == session_id,
                events.symbol == symbol,
                events.status == "processed",
                events.timestamp < before,
                events.payload["phase"].as_string() == "close",
                events.payload["period"].as_string() == "1d",
                events.payload["trade_date"].as_string().in_([item.isoformat() for item in dates]),
            )
            .order_by(events.timestamp, events.id)
        )
        amounts = {
            str(day): str(amount) for day, amount in (await self.session.execute(stmt)).all()
        }
        return [Decimal(amounts[day.isoformat()]) for day in dates if day.isoformat() in amounts]

    async def order_fees(self, order_id: str) -> tuple[Decimal, Decimal]:
        fill = SimulationFillModel
        stmt = select(
            func.coalesce(func.sum(fill.quantity * fill.price), 0),
            func.coalesce(func.sum(fill.commission), 0),
        ).where(fill.simulation_order_id == order_id)
        turnover, fees = (await self.session.execute(stmt)).one()
        return Decimal(turnover), Decimal(fees)

    async def add_decision(
        self,
        *,
        session_id: str,
        decision_id: str,
        source_run_id: str,
        source_decision_id: str,
        signal_trace_ids: list[str],
        payload: dict[str, object],
        checksum: str,
    ) -> SimulationDecisionModel:
        row = SimulationDecisionModel(
            simulation_session_id=session_id,
            decision_id=decision_id,
            source_run_id=source_run_id,
            source_decision_id=source_decision_id,
            source_signal_trace_ids=signal_trace_ids,
            payload=payload,
            checksum=checksum,
            status="accepted",
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_decision(
        self, session_id: str, decision_id: str
    ) -> SimulationDecisionModel | None:
        stmt = select(SimulationDecisionModel).where(
            SimulationDecisionModel.simulation_session_id == session_id,
            SimulationDecisionModel.decision_id == decision_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_decisions(
        self, session_id: str, *, limit: int = 1000, newest_first: bool = False
    ) -> list[SimulationDecisionModel]:
        date = SimulationDecisionModel.created_at
        row_id = SimulationDecisionModel.id
        ordering = (date.desc(), row_id.desc()) if newest_first else (date, row_id)
        stmt = (
            select(SimulationDecisionModel)
            .where(SimulationDecisionModel.simulation_session_id == session_id)
            .order_by(*ordering)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def add_order(self, **values: object) -> SimulationOrderModel:
        row = SimulationOrderModel(**values)
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_order(
        self, order_id: str, *, for_update: bool = False
    ) -> SimulationOrderModel | None:
        stmt = select(SimulationOrderModel).where(
            SimulationOrderModel.simulation_order_id == order_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_orders(
        self,
        session_id: str,
        *,
        statuses: Iterable[str] | None = None,
        symbol: str | None = None,
        decision_id: str | None = None,
        limit: int | None = 1000,
        for_update: bool = False,
    ) -> list[SimulationOrderModel]:
        stmt = select(SimulationOrderModel).where(
            SimulationOrderModel.simulation_session_id == session_id
        )
        if statuses is not None:
            stmt = stmt.where(SimulationOrderModel.status.in_(tuple(statuses)))
        if symbol is not None:
            stmt = stmt.where(SimulationOrderModel.symbol == symbol)
        if decision_id is not None:
            stmt = stmt.where(SimulationOrderModel.decision_id == decision_id)
        stmt = stmt.order_by(SimulationOrderModel.created_at, SimulationOrderModel.id).limit(limit)
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self.session.execute(stmt)).scalars().all())

    async def count_active_orders(self, session_id: str) -> int:
        stmt = (
            select(func.count())
            .select_from(SimulationOrderModel)
            .where(
                SimulationOrderModel.simulation_session_id == session_id,
                SimulationOrderModel.status.in_(("submitted", "acknowledged", "partially_filled")),
            )
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def add_fill(self, **values: object) -> SimulationFillModel:
        row = SimulationFillModel(**values)
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_fill_by_event(self, fill_event_key: str) -> SimulationFillModel | None:
        stmt = select(SimulationFillModel).where(
            SimulationFillModel.fill_event_key == fill_event_key
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def latest_fill_time(self, order_ids: Iterable[str]) -> datetime | None:
        statement = select(func.max(SimulationFillModel.filled_at)).where(
            SimulationFillModel.simulation_order_id.in_(tuple(order_ids))
        )
        return (await self.session.execute(statement)).scalar_one()

    async def list_fills(self, session_id: str, *, limit: int = 5000) -> list[SimulationFillModel]:
        stmt = (
            select(SimulationFillModel)
            .where(SimulationFillModel.simulation_session_id == session_id)
            .order_by(SimulationFillModel.filled_at, SimulationFillModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_position(
        self,
        account_id: str,
        symbol: str,
        position_side: str,
        *,
        for_update: bool = False,
    ) -> SimulationPositionModel | None:
        stmt = select(SimulationPositionModel).where(
            SimulationPositionModel.simulation_account_id == account_id,
            SimulationPositionModel.symbol == symbol,
            SimulationPositionModel.position_side == position_side,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def add_position(self, **values: object) -> SimulationPositionModel:
        row = SimulationPositionModel(**values)
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_positions(
        self, account_id: str, *, for_update: bool = False
    ) -> list[SimulationPositionModel]:
        stmt = (
            select(SimulationPositionModel)
            .where(SimulationPositionModel.simulation_account_id == account_id)
            .order_by(
                SimulationPositionModel.symbol,
                SimulationPositionModel.position_side,
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self.session.execute(stmt)).scalars().all())

    async def add_ledger(self, **values: object) -> SimulationLedgerModel:
        row = SimulationLedgerModel(**values)
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_ledger(
        self, session_id: str, *, limit: int = 10000
    ) -> list[SimulationLedgerModel]:
        stmt = (
            select(SimulationLedgerModel)
            .where(SimulationLedgerModel.simulation_session_id == session_id)
            .order_by(SimulationLedgerModel.sequence)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_market_event(
        self, session_id: str, source_event_id: str, *, for_update: bool = False
    ) -> SimulationMarketEventModel | None:
        stmt = select(SimulationMarketEventModel).where(
            SimulationMarketEventModel.simulation_session_id == session_id,
            SimulationMarketEventModel.source_event_id == source_event_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def add_market_event(self, **values: object) -> SimulationMarketEventModel:
        row = SimulationMarketEventModel(**values)
        self.session.add(row)
        await self.session.flush()
        return row

    async def latest_market_event(
        self,
        session_id: str,
        symbol: str,
        *,
        before: datetime | None = None,
        at_or_before: datetime | None = None,
        phase: str | None = None,
    ) -> SimulationMarketEventModel | None:
        stmt = select(SimulationMarketEventModel).where(
            SimulationMarketEventModel.simulation_session_id == session_id,
            SimulationMarketEventModel.symbol == symbol,
            SimulationMarketEventModel.status == "processed",
            SimulationMarketEventModel.payload["open"].as_string().is_not(None),
        )
        if before is not None:
            stmt = stmt.where(SimulationMarketEventModel.timestamp < before)
        if at_or_before is not None:
            stmt = stmt.where(SimulationMarketEventModel.timestamp <= at_or_before)
        if phase is not None:
            stmt = stmt.where(SimulationMarketEventModel.payload["phase"].as_string() == phase)
        stmt = stmt.order_by(
            SimulationMarketEventModel.timestamp.desc(),
            SimulationMarketEventModel.id.desc(),
        ).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def has_futures_replay_cutoff(
        self, session_id: str, contracts: list[str], day: date, cutoff: datetime
    ) -> bool:
        events = SimulationMarketEventModel
        stmt = select(events.id).where(
            events.simulation_session_id == session_id,
            events.status == "processed",
            events.market == Market.FUTURE.value,
            events.symbol.in_(contracts),
            events.timestamp == cutoff,
            events.payload["trade_date"].as_string() == day.isoformat(),
            events.payload["phase"].as_string().in_(("close", "settlement")),
        ).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def futures_replay_reference(
        self, session_id: str, symbol: str, day: date, cutoff: datetime
    ) -> SimulationMarketEventModel | None:
        events = SimulationMarketEventModel
        phase = events.payload["phase"].as_string()
        stmt = (
            select(events)
            .where(
                events.simulation_session_id == session_id,
                events.status == "processed",
                events.market == Market.FUTURE.value,
                events.symbol == symbol,
                events.timestamp <= cutoff,
                events.payload["trade_date"].as_string() == day.isoformat(),
                phase.in_(("close", "settlement")),
            )
            .order_by((phase == "close").desc(), events.timestamp.desc(), events.id.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_market_events(
        self,
        session_id: str,
        *,
        statuses: Iterable[str] | None = None,
        limit: int = 10000,
        for_update: bool = False,
    ) -> list[SimulationMarketEventModel]:
        stmt = select(SimulationMarketEventModel).where(
            SimulationMarketEventModel.simulation_session_id == session_id
        )
        if statuses is not None:
            stmt = stmt.where(SimulationMarketEventModel.status.in_(tuple(statuses)))
        stmt = stmt.order_by(
            SimulationMarketEventModel.timestamp,
            SimulationMarketEventModel.id,
        ).limit(limit)
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self.session.execute(stmt)).scalars().all())

    async def append_audit(
        self,
        *,
        audit_id: str,
        event_key: str,
        account_id: str,
        session_id: str | None,
        sequence: int,
        actor: str,
        action: str,
        target: str | None,
        payload: dict[str, object],
        checksum: str,
    ) -> SimulationAuditModel:
        row = SimulationAuditModel(
            audit_id=audit_id,
            event_key=event_key,
            simulation_account_id=account_id,
            simulation_session_id=session_id,
            sequence=sequence,
            actor=actor,
            action=action,
            target=target,
            payload=payload,
            checksum=checksum,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_audit(
        self, session_id: str, *, limit: int = 10000
    ) -> list[SimulationAuditModel]:
        stmt = (
            select(SimulationAuditModel)
            .where(SimulationAuditModel.simulation_session_id == session_id)
            .order_by(SimulationAuditModel.sequence, SimulationAuditModel.id)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def next_sequence(self, session: SimulationSessionModel) -> int:
        session.last_sequence += 1
        session.updated_at = datetime.now(UTC)
        await self.session.flush()
        return session.last_sequence


__all__ = ["SimulationRepository"]
