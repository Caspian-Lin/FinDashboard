"""持久化模拟交易应用服务(issue #83)。

链路固定为:

``published no-code strategy + completed ResearchRun → structured targets
→ simulation risk/reservation → simulation order manager → matching
→ fill → simulation position/account/ledger``。

本模块没有 BrokerAdapter 参数, 也不导入实盘交易内核。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, DecimalException
from statistics import median
from typing import cast
from zoneinfo import ZoneInfo

from sqlalchemy import String, distinct, func, select

from finboard_backtest.asset_rules import AssetRule
from finboard_backtest.background_jobs.executors._runtime import release_root
from finboard_backtest.research_code import is_promoted_artifact, promotion_status
from finboard_backtest.research_run.contracts import (
    ResearchFillAction,
    manifest_from_json,
)
from finboard_backtest.research_run.contracts import stable_checksum as research_checksum
from finboard_backtest.research_run.futures_policy import (
    FUTURES_EXECUTION_VERSION,
    FUTURES_INPUT_KEY,
)
from finboard_backtest.strategy_spec import compile_registered_strategy_spec
from finboard_backtest.strategy_spec.contracts import ResearchStrategySpec
from finboard_backtest.strategy_spec.registry import FIXED_ETF_SYMBOLS
from finboard_data.futures_inputs import (
    FuturesExecutionDaily,
    FuturesTradingStatus,
    normalize_futures_symbol,
)
from finboard_data.releases import DatasetReleaseError, ExecutionMetadata, FrozenReleaseProvider
from finboard_persistence.models import (
    ResearchRunModel,
    SimulationAccountModel,
    SimulationDecisionModel,
    SimulationFillModel,
    SimulationLedgerModel,
    SimulationMarketEventModel,
    SimulationOrderModel,
    SimulationPositionModel,
    SimulationSessionModel,
)
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import (
    BarPeriod,
    EtfCategory,
    InstrumentType,
    Market,
    OrderType,
    PositionSide,
    Side,
    TimeInForce,
)
from finboard_simulation.contracts import (
    FUTURES_REPLAY_EVIDENCE_KIND,
    SIMULATION_MODE,
    SimulationAccountStatus,
    SimulationBarEvent,
    SimulationConfig,
    SimulationConflictError,
    SimulationCorporateAction,
    SimulationCorporateActionKind,
    SimulationDecision,
    SimulationIsolationError,
    SimulationMarketEventStatus,
    SimulationMarketPhase,
    SimulationNotFoundError,
    SimulationPositionEffect,
    SimulationProcessResult,
    SimulationPromotionStatus,
    SimulationRiskError,
    SimulationSessionStatus,
    SimulationSourceMode,
    SimulationTarget,
    SimulationTransitionError,
    new_simulation_id,
    stable_checksum,
)
from finboard_simulation.etf_observation import build_etf_observation
from finboard_simulation.matching import (
    MatchAction,
    PendingOrder,
    match_order,
)
from finboard_simulation.repository import SimulationRepository
from finboard_simulation.rules import (
    SimulationAssetRule,
    resolve_simulation_rule,
)

_ACTIVE_ORDER_STATUSES = ("submitted", "acknowledged", "partially_filled")
_TERMINAL_SESSION_STATUSES = (
    SimulationSessionStatus.STOPPED.value,
    SimulationSessionStatus.ARCHIVED.value,
)
_ZERO = Decimal("0")
_MONEY_QUANT = Decimal("0.00000001")
_FEE_CENT = Decimal("0.01")
_PREMIUM_QUANT = Decimal("0.000000000001")
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_FUTURES_REPLAY_STAGES = ("signals", "targets_after_risk", "rebalance_plan")


class SimulationService:
    def __init__(self, repository: SimulationRepository) -> None:
        self.repo = repository

    async def create_account(
        self,
        *,
        name: str,
        initial_cash: Decimal,
        actor: str,
        currency: str = "CNY",
    ) -> SimulationAccountModel:
        if not name.strip() or not actor.strip():
            raise ValueError("模拟账户名称与 actor 不能为空")
        if initial_cash <= 0:
            raise ValueError("模拟初始资金必须为正")
        if currency != "CNY":
            raise ValueError("第一阶段模拟账户仅支持 CNY")
        account = await self.repo.add_account(
            account_id=new_simulation_id("A"),
            name=name.strip(),
            initial_cash=_money(initial_cash),
            currency=currency,
        )
        payload: dict[str, object] = {
            "mode": SIMULATION_MODE,
            "initial_cash": str(account.initial_cash),
            "currency": account.currency,
        }
        await self.repo.append_audit(
            audit_id=new_simulation_id("X"),
            event_key=f"{account.simulation_account_id}:account_created",
            account_id=account.simulation_account_id,
            session_id=None,
            sequence=0,
            actor=actor,
            action="account_created",
            target=account.simulation_account_id,
            payload=payload,
            checksum=stable_checksum(payload),
        )
        return account

    async def create_session(
        self,
        *,
        account_id: str,
        strategy_id: str,
        strategy_version: int,
        validation_run_id: str,
        data_release_id: str,
        source_mode: SimulationSourceMode,
        config: SimulationConfig,
        actor: str,
        reset_of_session_id: str | None = None,
    ) -> SimulationSessionModel:
        account = await self._account(account_id, for_update=True)
        self._require_active_account(account)
        if not actor:
            raise ValueError("actor 不能为空")
        if config.forward_decisions and (
            source_mode is not SimulationSourceMode.READONLY_MARKET or config.schema_version != "v2"
        ):
            raise SimulationIsolationError("前瞻决策要求只读行情 v2 会话")
        existing = await self.repo.list_sessions(
            account_id=account_id,
            statuses=(
                SimulationSessionStatus.CREATED.value,
                SimulationSessionStatus.RUNNING.value,
                SimulationSessionStatus.PAUSED.value,
            ),
            limit=1,
        )
        if existing:
            raise SimulationConflictError("同一模拟账户只能有一个活动会话")

        strategy = await self.repo.get_strategy_version(strategy_id, strategy_version)
        if strategy is None:
            raise SimulationNotFoundError("研究策略版本不存在")
        if strategy.published_at is None or strategy.validation_errors:
            raise SimulationIsolationError("模拟会话只能引用已发布且校验通过的策略版本")

        run = await self.repo.get_research_run(validation_run_id)
        if run is None:
            raise SimulationNotFoundError("机器验证 ResearchRun 不存在")
        if run.status != "completed" or run.result is None:
            raise SimulationIsolationError("模拟会话只能引用已完成的机器验证运行")
        manifest = run.manifest
        if str(manifest.get("strategy_spec_checksum")) != strategy.checksum:
            raise SimulationIsolationError("机器验证使用的策略 checksum 与会话版本不一致")
        manifest_spec = manifest.get("strategy_spec")
        if (
            not isinstance(manifest_spec, dict)
            or str(manifest_spec.get("strategy_id")) != strategy_id
        ):
            raise SimulationIsolationError("机器验证与模拟策略不一致")
        code_artifact_ref = manifest_spec.get("code_artifact")
        if manifest_spec.get("strategy_kind") == "user_code":
            if not isinstance(code_artifact_ref, dict):
                raise SimulationIsolationError("user_code 模拟策略缺少冻结 code_artifact 引用")
            artifact_name = code_artifact_ref.get("name")
            artifact_commit = code_artifact_ref.get("commit")
            if not isinstance(artifact_name, str) or not isinstance(artifact_commit, str):
                raise SimulationIsolationError(
                    "user_code 模拟策略必须冻结 code_artifact.name 与 commit"
                )
            code_artifact = await self.repo.get_code_artifact(
                kind="strategy", name=artifact_name, commit=artifact_commit
            )
            if not is_promoted_artifact(code_artifact):
                state = (
                    "不存在"
                    if code_artifact is None
                    else f"status={code_artifact.status} "
                    f"promotion_status={promotion_status(code_artifact)}"
                )
                raise SimulationIsolationError(
                    "user_code artifact 未通过 screen + #57 OOS 晋级门,"
                    f"禁止进入模拟盘: {artifact_name}@{artifact_commit[:12]}({state})"
                )
        if config.forward_decisions and manifest.get("strategy_version") != strategy_version:
            raise SimulationIsolationError("前瞻准入必须冻结实际发布的策略版本号")
        release_ids = {
            str(item.get("artifact_id"))
            for item in cast(list[dict[str, object]], manifest.get("dataset_releases", []))
        }
        if data_release_id not in release_ids:
            raise SimulationIsolationError("模拟数据发布未包含在机器验证冻结清单中")
        if config.forward_decisions and strategy.strategy_kind == "fixed_etf":
            matching = config.matching
            config = replace(
                config,
                matching=replace(
                    matching,
                    max_open_trading_days=matching.max_open_trading_days or 5,
                    max_prior_turnover_share=matching.max_prior_turnover_share or Decimal("0.01"),
                    minimum_slippage_ticks=(
                        matching.minimum_slippage_ticks
                        if matching.minimum_slippage_ticks is not None
                        else Decimal("0.5")
                    ),
                    defer_sale_proceeds=True,
                ),
            )

        session = await self.repo.add_session(
            session_id=new_simulation_id("S"),
            account_id=account_id,
            source_mode=source_mode.value,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            strategy_checksum=strategy.checksum,
            validation_run_id=validation_run_id,
            data_release_id=data_release_id,
            config=config.as_dict(),
            reset_of_session_id=reset_of_session_id,
        )
        await self._audit(
            session,
            actor=actor,
            action="session_created",
            target=session.simulation_session_id,
            payload={
                "mode": SIMULATION_MODE,
                "source_mode": source_mode.value,
                "strategy_id": strategy_id,
                "strategy_version": strategy_version,
                "validation_run_id": validation_run_id,
                "data_release_id": data_release_id,
                "code_artifact": code_artifact_ref,
                "reset_of_session_id": reset_of_session_id,
            },
        )
        return session

    async def transition_session(
        self,
        session_id: str,
        *,
        target: SimulationSessionStatus,
        actor: str,
    ) -> SimulationSessionModel:
        session = await self._session(session_id, for_update=True)
        account = await self._account(session.simulation_account_id, for_update=True)
        self._require_active_account(account)
        current = SimulationSessionStatus(session.status)
        allowed: dict[SimulationSessionStatus, frozenset[SimulationSessionStatus]] = {
            SimulationSessionStatus.RUNNING: frozenset(
                {
                    SimulationSessionStatus.CREATED,
                    SimulationSessionStatus.PAUSED,
                }
            ),
            SimulationSessionStatus.PAUSED: frozenset({SimulationSessionStatus.RUNNING}),
            SimulationSessionStatus.STOPPED: frozenset(
                {
                    SimulationSessionStatus.CREATED,
                    SimulationSessionStatus.RUNNING,
                    SimulationSessionStatus.PAUSED,
                }
            ),
            SimulationSessionStatus.ARCHIVED: frozenset({SimulationSessionStatus.STOPPED}),
            SimulationSessionStatus.CREATED: frozenset(),
        }
        if current not in allowed[target]:
            raise SimulationTransitionError(f"模拟会话不能从 {current.value} 转为 {target.value}")
        now = datetime.now(UTC)
        session.status = target.value
        session.updated_at = now
        if target is SimulationSessionStatus.RUNNING:
            session.started_at = session.started_at or now
            session.paused_at = None
        elif target is SimulationSessionStatus.PAUSED:
            session.paused_at = now
        elif target is SimulationSessionStatus.STOPPED:
            await self._cancel_all_active(session, account, actor=actor, reason="session_stopped")
            await self._revalue_account(account)
            session.stopped_at = now
        elif target is SimulationSessionStatus.ARCHIVED:
            session.archived_at = now
            account.status = SimulationAccountStatus.ARCHIVED.value
            account.archived_at = now
        await self._audit(
            session,
            actor=actor,
            action=f"session_{target.value}",
            target=session_id,
            payload={"from": current.value, "to": target.value},
        )
        return session

    async def reset_session(
        self,
        session_id: str,
        *,
        actor: str,
        initial_cash: Decimal | None = None,
    ) -> tuple[SimulationAccountModel, SimulationSessionModel]:
        source = await self._session(session_id, for_update=True)
        if source.status not in _TERMINAL_SESSION_STATUSES:
            raise SimulationTransitionError("只有停止或归档会话可以基于新账户重置")
        old_account = await self._account(source.simulation_account_id)
        capital = initial_cash if initial_cash is not None else old_account.initial_cash
        new_account = await self.create_account(
            name=f"{old_account.name} reset",
            initial_cash=capital,
            actor=actor,
            currency=old_account.currency,
        )
        new_session = await self.create_session(
            account_id=new_account.simulation_account_id,
            strategy_id=source.strategy_id,
            strategy_version=source.strategy_version,
            validation_run_id=source.validation_run_id,
            data_release_id=source.data_release_id,
            source_mode=SimulationSourceMode(source.source_mode),
            config=SimulationConfig.from_dict(source.config),
            actor=actor,
            reset_of_session_id=source.simulation_session_id,
        )
        await self._audit(
            source,
            actor=actor,
            action="session_reset_child_created",
            target=new_session.simulation_session_id,
            payload={
                "new_account_id": new_account.simulation_account_id,
                "new_session_id": new_session.simulation_session_id,
            },
        )
        return new_account, new_session

    async def submit_decision(
        self,
        session_id: str,
        decision: SimulationDecision,
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        session = await self._session(session_id, for_update=True)
        if session.status != SimulationSessionStatus.RUNNING.value:
            raise SimulationTransitionError("只有 running 模拟会话可以接收策略决策")
        account = await self._account(session.simulation_account_id, for_update=True)
        self._require_active_account(account)
        if SimulationConfig.from_dict(session.config).forward_decisions:
            raise SimulationIsolationError("前瞻会话只能由服务端生成目标与 trace")
        if decision.source_run_id != session.validation_run_id or decision.forward_evidence:
            raise SimulationIsolationError("决策来源必须等于会话批准的机器验证运行")

        existing = await self.repo.get_decision(session_id, decision.decision_id)
        if existing is not None:
            if existing.checksum != decision.checksum:
                raise SimulationConflictError("相同 decision_id 对应不同目标仓位")
            existing_orders = await self.repo.list_orders(session_id, limit=10000)
            return (
                existing,
                tuple(item for item in existing_orders if item.decision_id == decision.decision_id),
                True,
            )

        traces = {item.signal_trace_id for item in decision.targets}
        found = await self.repo.signal_traces(
            run_id=decision.source_run_id,
            source_decision_id=decision.source_decision_id,
            trace_ids=traces,
        )
        if found != traces:
            raise SimulationIsolationError(
                f"决策引用的信号 trace 不完整: missing={sorted(traces - found)}"
            )
        return await self._persist_decision(session, account, decision)

    async def _persist_decision(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        decision: SimulationDecision,
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        session_id = session.simulation_session_id
        traces = {item.signal_trace_id for item in decision.targets}
        if decision.is_historical_futures_replay and decision.forward_evidence is not None:
            traces.add(str(decision.forward_evidence["signals_trace_id"]))
        payload: dict[str, object] = {
            "decision_id": decision.decision_id,
            "source_run_id": decision.source_run_id,
            "source_decision_id": decision.source_decision_id,
            "targets": [item.as_dict() for item in decision.targets],
            "actor": decision.actor,
            **(
                {"forward_evidence": decision.forward_evidence} if decision.forward_evidence else {}
            ),
        }
        decision_row = await self.repo.add_decision(
            session_id=session_id,
            decision_id=decision.decision_id,
            source_run_id=decision.source_run_id,
            source_decision_id=decision.source_decision_id,
            signal_trace_ids=sorted(traces),
            payload=payload,
            checksum=decision.checksum,
        )
        orders: list[SimulationOrderModel] = []
        if decision.forward_evidence and decision.targets:
            target_keys = {(item.symbol, item.position_side.value) for item in decision.targets}
            for pending_order in await self.repo.list_orders(
                session_id, statuses=_ACTIVE_ORDER_STATUSES, for_update=True, limit=10000
            ):
                if decision.is_historical_futures_replay and (
                    pending_order.symbol, pending_order.position_side
                ) not in target_keys:
                    continue
                await self._close_order(
                    session,
                    account,
                    pending_order,
                    status="cancelled",
                    reason="superseded_by_forward_decision",
                    actor=decision.actor,
                )
        for index, target in enumerate(decision.targets):
            order = await self._target_to_order(
                session=session,
                account=account,
                decision=decision,
                target=target,
                intent_index=index,
            )
            if order is not None:
                orders.append(order)
        for order in orders:
            if order.status == "rejected":
                await self._cancel_incomplete_roll(session, account, order, actor=decision.actor)
        await self._revalue_account(account)
        await self._audit(
            session,
            actor=decision.actor,
            action="strategy_decision",
            target=decision.decision_id,
            payload={
                "source_run_id": decision.source_run_id,
                "source_decision_id": decision.source_decision_id,
                "order_ids": [item.simulation_order_id for item in orders],
            },
        )
        return decision_row, tuple(orders), False

    async def submit_forward_decision(
        self,
        session_id: str,
        *,
        source_run_id: str,
        source_decision_id: str,
        actor: str,
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        session, account, validation = await self._forward_context(
            session_id, source_run_id=source_run_id
        )
        if session.source_mode == SimulationSourceMode.HISTORICAL_REPLAY.value:
            return await self._submit_historical_futures_decision(
                session, account, validation, source_decision_id=source_decision_id, actor=actor
            )
        decision_id = f"forward-{stable_checksum((source_run_id, source_decision_id))[:32]}"
        existing = await self._forward_duplicate(session_id, decision_id)
        if existing is not None:
            return existing
        run = await self.repo.get_research_run(source_run_id)
        if run is None:
            raise SimulationNotFoundError("前瞻来源 ResearchRun 不存在")
        if run.status != "completed" or run.result is None or run.run_id == validation.run_id:
            raise SimulationIsolationError("前瞻来源必须是另一份已完成且有结果的 ResearchRun")
        manifest = run.manifest
        if (
            manifest.get("strategy_spec_checksum") != session.strategy_checksum
            or manifest.get("strategy_version") != session.strategy_version
            or manifest.get("strategy_spec") != validation.manifest.get("strategy_spec")
        ):
            raise SimulationIsolationError("前瞻来源的冻结策略版本与准入策略不一致")
        for field in ("portfolio_config", "risk_config", "fee_config", "execution_config"):
            if manifest.get(field, {}) != validation.manifest.get(field, {}):
                raise SimulationIsolationError(f"前瞻来源改变准入策略的 {field}")
        source_parameters = manifest.get("parameters")
        validation_parameters = validation.manifest.get("parameters")
        if (
            not isinstance(source_parameters, dict)
            or not isinstance(validation_parameters, dict)
            or source_parameters.get("decision_schedule")
            != validation_parameters.get("decision_schedule")
        ):
            raise SimulationIsolationError("前瞻来源改变准入策略的决策日历")
        evidence = await self.repo.decision_evidence(source_run_id, source_decision_id)
        signals = evidence.get("signals")
        targets = evidence.get("targets_after_risk")
        if signals is None or targets is None:
            raise SimulationIsolationError("前瞻来源缺少正式信号 trace 或风控后目标")
        if (
            research_checksum(signals.payload) != signals.checksum
            or research_checksum(targets.payload) != targets.checksum
        ):
            raise SimulationIsolationError("前瞻来源阶段产物校验和不一致")
        day, decision_at = _evidence_time(targets.payload)
        if _evidence_time(signals.payload) != (day, decision_at):
            raise SimulationIsolationError("前瞻信号与目标的冻结时点不一致")
        await self._validate_forward_time(session, validation, day, decision_at)
        weights = _research_weights(targets.payload)
        trace: dict[str, object] = {
            "kind": "completed_research_run",
            "trade_date": day.isoformat(),
            "decision_at": decision_at.isoformat(),
            "strategy_checksum": session.strategy_checksum,
            "signals_checksum": signals.checksum,
            "targets_checksum": targets.checksum,
            "signals_trace_id": signals.trace_id,
            "targets_trace_id": targets.trace_id,
        }
        return await self._create_forward_decision(
            session,
            account,
            day=day,
            decision_at=decision_at,
            weights=weights,
            actor=actor,
            decision_id=decision_id,
            source_run_id=source_run_id,
            source_decision_id=source_decision_id,
            trace_id=signals.trace_id,
            evidence=trace,
        )

    async def _submit_historical_futures_decision(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        validation: ResearchRunModel,
        *,
        source_decision_id: str,
        actor: str,
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        try:
            manifest = manifest_from_json(validation.manifest)
        except (KeyError, ValueError, TypeError, DecimalException) as exc:
            raise SimulationIsolationError("期货准入运行缺少有效的正式冻结清单") from exc
        if (
            manifest.checksum != validation.manifest_checksum
            or manifest.run_id != validation.run_id
            or manifest.strategy_kind != "futures_tsmom"
            or manifest.strategy_spec.strategy_id != session.strategy_id
            or manifest.strategy_version != session.strategy_version
            or manifest.strategy_spec_checksum != session.strategy_checksum
        ):
            raise SimulationIsolationError("期货准入运行冻结清单与会话策略或校验和不一致")
        binding = manifest.parameters.get(FUTURES_INPUT_KEY)
        if (
            not isinstance(binding, dict)
            or binding.get("version") != FUTURES_EXECUTION_VERSION
            or not isinstance(binding.get("release_id"), str)
        ):
            raise SimulationIsolationError("期货准入运行缺少冻结的执行发布")
        contracts = binding.get("contracts")
        if (
            not isinstance(contracts, list)
            or not contracts
            or any(not isinstance(code, str) for code in contracts)
        ):
            raise SimulationIsolationError("期货准入运行缺少冻结的具体月份合约")
        refs = {ref.artifact_id: ref.checksum for ref in manifest.dataset_releases}
        execution_id = str(binding["release_id"])
        if execution_id == session.data_release_id or execution_id not in refs:
            raise SimulationIsolationError("期货回放须区分 bars 主发布和冻结执行发布")

        artifacts = await self.repo.decision_evidence(
            validation.run_id, source_decision_id, stages=_FUTURES_REPLAY_STAGES
        )
        if any(stage not in artifacts for stage in _FUTURES_REPLAY_STAGES):
            raise SimulationIsolationError("期货回放缺少正式信号、风控后目标或调仓计划")
        if any(research_checksum(row.payload) != row.checksum for row in artifacts.values()):
            raise SimulationIsolationError("期货回放阶段产物校验和不一致")
        day, decision_at = _evidence_time(artifacts["rebalance_plan"].payload)
        if any(_evidence_time(row.payload) != (day, decision_at) for row in artifacts.values()):
            raise SimulationIsolationError("期货回放各阶段的冻结决策时点不一致")
        bars_checksum = refs.get(session.data_release_id)
        if bars_checksum is None or bars_checksum != await self.repo.futures_replay_bars_checksum(
            session.data_release_id, day
        ):
            raise SimulationIsolationError("期货回放与准入的未复权日线 bars 主发布不一致")

        signals = artifacts["signals"]
        targets_after_risk = artifacts["targets_after_risk"]
        plan = artifacts["rebalance_plan"]
        evidence: dict[str, object] = {
            "kind": FUTURES_REPLAY_EVIDENCE_KIND,
            "trade_date": day.isoformat(),
            "decision_at": decision_at.isoformat(),
            "strategy_checksum": session.strategy_checksum,
            "manifest_checksum": manifest.checksum,
            "bars_release_id": session.data_release_id,
            "bars_release_checksum": bars_checksum,
            "execution_release_id": execution_id,
            "execution_release_checksum": refs[execution_id],
            "signals_trace_id": signals.trace_id,
            "signals_checksum": signals.checksum,
            "targets_trace_id": targets_after_risk.trace_id,
            "targets_checksum": targets_after_risk.checksum,
            "rebalance_plan_trace_id": plan.trace_id,
            "rebalance_plan_checksum": plan.checksum,
        }
        session_id = session.simulation_session_id
        source_run_id = validation.run_id
        decision_id = f"futures-replay-{stable_checksum((source_run_id, source_decision_id))[:32]}"
        existing = await self._forward_duplicate(session_id, decision_id)
        if existing is not None:
            saved = existing[0].payload.get("forward_evidence")
            if (
                existing[0].source_run_id != source_run_id
                or existing[0].source_decision_id != source_decision_id
                or not isinstance(saved, dict)
                or any(saved.get(key) != value for key, value in evidence.items())
            ):
                raise SimulationConflictError("期货回放决策 ID 对应不同的冻结来源证据")
            return existing

        if str(session.clock.get("last_futures_replay_date", "")) >= day.isoformat():
            raise SimulationConflictError("同一交易日已完成期货回放决策或决策时点倒退")
        if (
            _clock_date(session) != day
            or _clock_at(session) != decision_at
            or decision_at.astimezone(_SHANGHAI).date() != day
            or not await self.repo.has_futures_replay_cutoff(
                session_id, [str(code) for code in contracts], day, decision_at
            )
        ):
            raise SimulationIsolationError("期货回放要求当前交易日到达冻结决策时点且收盘或结算已可见")
        targets = _futures_replay_targets(plan.payload, frozenset(contracts), signals.trace_id)
        price_events: dict[str, object] = {}
        for symbol in sorted({target.symbol for target in targets}):
            reference = await self.repo.futures_replay_reference(
                session_id, symbol, day, decision_at
            )
            if reference is None:
                raise SimulationIsolationError(f"{symbol} 缺少同日已可见的收盘或正式结算")
            price_events[symbol] = {
                "source_event_id": reference.source_event_id,
                "checksum": reference.checksum,
                "phase": reference.payload["phase"],
                "price": str(_futures_replay_price(reference)),
                "available_at": reference.timestamp.isoformat(),
            }
        result = await self._persist_decision(
            session,
            account,
            SimulationDecision(
                decision_id=decision_id,
                source_run_id=source_run_id,
                source_decision_id=source_decision_id,
                targets=targets,
                actor=actor,
                forward_evidence={**evidence, "reference_events": price_events},
            ),
        )
        session.clock = {**session.clock, "last_futures_replay_date": day.isoformat()}
        return result

    async def run_fixed_etf_forward(
        self, session_id: str, *, actor: str, trade_date: date | None = None
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        session, account, validation = await self._forward_context(session_id)
        day = trade_date or _clock_date(session)
        if day is None:
            raise SimulationIsolationError("前瞻会话尚未接收行情")
        decision_id = f"fixed-etf-{day.isoformat()}"
        existing = await self._forward_duplicate(session_id, decision_id)
        if existing is not None:
            return existing
        params = validation.manifest.get("parameters")
        if not isinstance(params, dict) or params.get("decision_schedule") != {"kind": "monthly"}:
            raise SimulationIsolationError("固定双 ETF 前瞻要求准入验证冻结月末决策日历")
        if params.get("execution_price_mode") != "verified_raw":
            raise SimulationIsolationError("固定双 ETF 前瞻需要已完成的原价验证")
        config = SimulationConfig.from_dict(session.config)
        portfolio = validation.manifest.get("portfolio_config")
        if not isinstance(portfolio, dict) or (
            portfolio.get("max_risk_contribution") != 1
            or portfolio.get("max_weight_per_sleeve") != 0.5
        ):
            raise SimulationIsolationError("固定双 ETF 前瞻要求准入验证显式完成等权风险配置")
        try:
            spec = ResearchStrategySpec.model_validate(validation.manifest.get("strategy_spec"))
            plan = compile_registered_strategy_spec(spec)
        except ValueError as exc:
            raise SimulationIsolationError("固定双 ETF 前瞻要求已发布且通过验证的固定模板") from exc
        if spec.strategy_kind != "fixed_etf" or plan.checksum != session.strategy_checksum:
            raise SimulationIsolationError("固定双 ETF 前瞻无法复核冻结的策略规格")
        if config.risk.allow_short or config.risk.max_gross_exposure > Decimal("1"):
            raise SimulationIsolationError("固定双 ETF 前瞻要求仅多头且无杠杆")
        decision_at = _clock_at(session)
        assert decision_at is not None
        await self._validate_forward_time(session, validation, day, decision_at)
        next_day = await self.repo.next_trading_date("SSE", day)
        if next_day is None or next_day.month == day.month:
            raise SimulationIsolationError("尚无月末交易日证据,暂不生成决策")
        weight = Decimal(str(spec.portfolio_policy.max_target_weight))
        weights = {(symbol, PositionSide.LONG): weight for symbol in spec.universe.explicit_symbols}
        evidence: dict[str, object] = {
            "kind": "fixed_etf_month_end_v1",
            "trade_date": day.isoformat(),
            "decision_at": decision_at.isoformat(),
            "next_trading_day": next_day.isoformat(),
            "strategy_version": session.strategy_version,
            "strategy_checksum": session.strategy_checksum,
            "validation_run_id": validation.run_id,
            "allocation_method": spec.portfolio_policy.allocation_method.value,
            "target_weights": {symbol: str(weight) for symbol, _ in weights},
        }
        return await self._create_forward_decision(
            session,
            account,
            day=day,
            decision_at=decision_at,
            weights=weights,
            actor=actor,
            decision_id=decision_id,
            source_run_id=validation.run_id,
            source_decision_id=decision_id,
            trace_id=None,
            evidence=evidence,
        )

    async def _forward_context(
        self, session_id: str, *, source_run_id: str | None = None
    ) -> tuple[SimulationSessionModel, SimulationAccountModel, ResearchRunModel]:
        session = await self._session(session_id, for_update=True)
        if session.status != SimulationSessionStatus.RUNNING.value:
            raise SimulationTransitionError("只有 running 模拟会话可以接收受控研究决策")
        config = SimulationConfig.from_dict(session.config)
        historical = (
            session.source_mode == SimulationSourceMode.HISTORICAL_REPLAY.value
            and config.schema_version == "v2"
            and source_run_id is not None
        )
        if historical:
            if source_run_id != session.validation_run_id:
                raise SimulationIsolationError("历史回放只接受会话绑定的准入 ResearchRun")
        elif (
            session.source_mode != SimulationSourceMode.READONLY_MARKET.value
            or not config.forward_decisions
        ):
            raise SimulationIsolationError("会话未启用前瞻决策")
        account = await self._account(session.simulation_account_id, for_update=True)
        self._require_active_account(account)
        validation = await self.repo.get_research_run(session.validation_run_id)
        if validation is None or validation.status != "completed" or validation.result is None:
            raise SimulationIsolationError("会话缺少已完成的机器验证")
        if historical and (
            validation.strategy_kind != "futures_tsmom" or not validation.result_checksum
        ):
            raise SimulationIsolationError("历史受控回放需要已完成的正式 futures_tsmom 结果")
        return session, account, validation

    async def _forward_duplicate(
        self, session_id: str, decision_id: str
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool] | None:
        row = await self.repo.get_decision(session_id, decision_id)
        if row is None:
            return None
        orders = await self.repo.list_orders(session_id, decision_id=decision_id, limit=10000)
        return row, tuple(orders), True

    async def _validate_forward_time(
        self,
        session: SimulationSessionModel,
        validation: ResearchRunModel,
        day: date,
        decision_at: datetime,
    ) -> None:
        validation_day = await self.repo.latest_decision_date(validation.run_id)
        if validation_day is None or day <= validation_day:
            raise SimulationIsolationError("前瞻交易日必须晚于准入验证中最后一次冻结决策")
        if str(session.clock.get("last_forward_decision_date", "")) >= day.isoformat():
            raise SimulationConflictError("同一交易日已完成前瞻决策或决策时点倒退")
        clock_at = _clock_at(session)
        if _clock_date(session) != day or clock_at is None:
            raise SimulationIsolationError("前瞻决策必须由当前交易日的已处理行情触发")
        if decision_at.astimezone(_SHANGHAI).date() != day:
            raise SimulationIsolationError("决策时间与显式交易日不符")
        # 从当日最后一条行情决定能否生成决策,拒绝在下一交易日回补过去的目标。
        if decision_at < clock_at:
            raise SimulationIsolationError("前瞻冻结决策时点早于当前已知行情")

    async def _create_forward_decision(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        *,
        day: date,
        decision_at: datetime,
        weights: dict[tuple[str, PositionSide], Decimal],
        actor: str,
        decision_id: str,
        source_run_id: str,
        source_decision_id: str,
        trace_id: str | None,
        evidence: dict[str, object],
    ) -> tuple[SimulationDecisionModel, tuple[SimulationOrderModel, ...], bool]:
        # 风控退出可能以目标缺席表达,已有持仓仍应显式归零。
        for position in await self.repo.list_positions(account.simulation_account_id):
            if position.total_quantity > 0:
                weights.setdefault((position.symbol, PositionSide(position.position_side)), _ZERO)
        if not weights:
            raise SimulationIsolationError("前瞻决策没有可审计的目标或持仓")
        config = SimulationConfig.from_dict(session.config)
        targets: list[SimulationTarget] = []
        closes: dict[str, object] = {}
        for (symbol, side), weight in sorted(weights.items()):
            latest = await self.repo.latest_market_event(
                session.simulation_session_id, symbol, phase="close", at_or_before=decision_at
            )
            if latest is None or latest.payload.get("trade_date") != day.isoformat():
                raise SimulationIsolationError(f"{symbol} 缺少同日已可见的原价收盘证据")
            rule = await self._frozen_asset_rule(
                session, symbol, decision_at=decision_at, config=config, trade_date=day
            )
            price = Decimal(str(latest.payload["close"]))
            if latest.market != rule.market.value:
                raise SimulationIsolationError(f"{symbol} 行情市场与冻结标的不一致")
            if rule.is_futures:
                buffer = Decimal("1")
                fixed_fee = _ZERO
            else:
                buffer = Decimal("1") + (
                    config.matching.market_price_buffer_bps / Decimal("10000")
                    + rule.rule.commission_rate
                )
                fixed_fee = rule.rule.commission_min
            quantity = rule.rule.round_to_lot(
                max(_ZERO, account.equity * weight - fixed_fee) / (price * rule.multiplier * buffer)
            )
            targets.append(
                SimulationTarget(
                    symbol=symbol,
                    market=rule.market,
                    instrument_type=rule.instrument_type,
                    asset_rule_key=rule.key,
                    position_side=side,
                    target_quantity=quantity,
                    signal_trace_id=trace_id or "pending_trace",
                    reason=str(evidence["kind"]),
                )
            )
            closes[symbol] = {
                "source_event_id": latest.source_event_id,
                "checksum": latest.checksum,
                "price": str(price),
                "available_at": latest.timestamp.isoformat(),
                **_premium_evidence(latest.payload, price),
            }
        evidence = {**evidence, "close_events": closes}
        if trace_id is None:
            trace_id = f"SIM-T-{stable_checksum(evidence)[:32]}"
            evidence["signals_trace_id"] = trace_id
            targets = [replace(target, signal_trace_id=trace_id) for target in targets]
        # 先准备减仓,随后准备加仓。真实的卖款遵循资金可用规则。
        holdings = {
            (row.symbol, PositionSide(row.position_side)): row.total_quantity
            for row in await self.repo.list_positions(account.simulation_account_id)
        }
        targets.sort(
            key=lambda target: (
                target.target_quantity >= holdings.get((target.symbol, target.position_side), _ZERO)
            )
        )
        decision = SimulationDecision(
            decision_id=decision_id,
            source_run_id=source_run_id,
            source_decision_id=source_decision_id,
            targets=tuple(targets),
            actor=actor,
            forward_evidence=evidence,
        )
        result = await self._persist_decision(session, account, decision)
        session.clock = {**session.clock, "last_forward_decision_date": day.isoformat()}
        return result

    async def _frozen_asset_rule(
        self,
        session: SimulationSessionModel,
        symbol: str,
        *,
        decision_at: datetime,
        config: SimulationConfig,
        trade_date: date | None = None,
    ) -> SimulationAssetRule:
        release = await self.repo.release_instrument(session.data_release_id, symbol)
        if release is None:
            raise SimulationIsolationError(f"{symbol} 缺少会话准入发布的标的证据")
        raw, release_checksum, adjustment = release
        validation = await self.repo.get_research_run(session.validation_run_id)
        if validation is None or not any(
            item.get("artifact_id") == session.data_release_id
            and item.get("checksum") == release_checksum
            for item in cast(
                list[dict[str, object]], validation.manifest.get("dataset_releases", [])
            )
        ):
            raise SimulationIsolationError("标的发布校验和与准入验证不一致")
        if not raw.get("ready") or adjustment != "none":
            raise SimulationIsolationError(f"{symbol} 必须有通过质量检查的未复权发布")
        available = datetime.fromisoformat(str(raw["available_at"]))
        delist_date = raw.get("delist_date")
        if (
            available.tzinfo is None
            or available > decision_at
            or (
                delist_date is not None
                and date.fromisoformat(str(delist_date)) < decision_at.astimezone(_SHANGHAI).date()
            )
        ):
            raise SimulationIsolationError(f"{symbol} 冻结标的证据在决策时点不可用")
        market = Market(str(raw["market"]))
        instrument_type = InstrumentType(str(raw["instrument_type"]))
        if instrument_type is InstrumentType.ETF:
            category = EtfCategory(str(raw["etf_category"]))
            key = {
                EtfCategory.CROSS_BORDER: "cross_border_etf",
                EtfCategory.COMMODITY: "commodity_etf",
                EtfCategory.EQUITY: "equity_etf",
                EtfCategory.INDEX: "equity_etf",
                EtfCategory.BOND: "bond_etf",
                EtfCategory.MONEY_MARKET: "money_market_etf",
            }[category]
        elif instrument_type in (InstrumentType.FUTURES, InstrumentType.CONVERTIBLE):
            key = instrument_type.value
        elif instrument_type is InstrumentType.STOCK:
            key = "a_share_stock"
        else:
            raise SimulationIsolationError(f"{symbol} 冻结资产类型不可撮合")
        metadata = ExecutionMetadata.from_dict(cast(dict[str, object], raw["execution"]))
        if instrument_type is InstrumentType.FUTURES:
            futures_rule, _ = await self._futures_rule(
                session,
                symbol,
                trade_date=trade_date or decision_at.astimezone(_SHANGHAI).date(),
                at=decision_at,
            )
            return futures_rule
        result = resolve_simulation_rule(
            key=key, market=market, instrument_type=instrument_type, symbol=symbol
        )
        if key in {"cross_border_etf", "commodity_etf"} and (
            metadata.lot_size != result.rule.lot_size
            or metadata.price_tick != result.rule.price_tick
            or metadata.settlement_days != 0
            or metadata.stamp_tax_rate != _ZERO
        ):
            raise SimulationIsolationError(f"{symbol} 冻结分类与手数、价位、T+0 或税率证据不一致")
        rule = replace(
            result.rule,
            lot_size=metadata.lot_size,
            price_tick=metadata.price_tick,
            enforce_t_plus_1=metadata.settlement_days > 0,
            stamp_tax_rate=metadata.stamp_tax_rate,
            commission_rate=metadata.commission_rate,
            commission_min=metadata.commission_min,
        )
        if instrument_type is InstrumentType.ETF:
            if config.matching.etf_commission_rate is not None:
                assert config.matching.etf_commission_min is not None
                rule = replace(
                    rule,
                    commission_rate=config.matching.etf_commission_rate,
                    commission_min=config.matching.etf_commission_min,
                )
            exchange_fee_rate = config.matching.etf_exchange_fee_rate
            if exchange_fee_rate is not None and exchange_fee_rate > rule.commission_rate:
                raise SimulationIsolationError(f"{symbol} 配置经手费率超过生效全佣费率")
        return replace(result, rule=rule)

    async def _futures_rule(
        self,
        session: SimulationSessionModel,
        symbol: str,
        *,
        trade_date: date,
        at: datetime,
    ) -> tuple[SimulationAssetRule, FuturesExecutionDaily]:
        run = await self.repo.get_research_run(session.validation_run_id)
        manifest = run.manifest if run is not None else {}
        parameters = manifest.get("parameters")
        binding = parameters.get(FUTURES_INPUT_KEY) if isinstance(parameters, dict) else None
        refs = manifest.get("dataset_releases")
        if (
            not isinstance(binding, dict)
            or binding.get("version") != FUTURES_EXECUTION_VERSION
            or not isinstance(binding.get("contracts"), list)
            or symbol not in binding["contracts"]
            or not isinstance(refs, list)
        ):
            raise SimulationIsolationError(f"{symbol} 缺少已准入的具体合约和期货执行发布")
        ref = next(
            (item for item in refs if item.get("artifact_id") == binding["release_id"]), None
        )
        if ref is None or not ref.get("checksum"):
            raise SimulationIsolationError("期货执行发布缺少准入校验和")
        try:
            provider = await asyncio.to_thread(
                FrozenReleaseProvider,
                release_root=release_root(),
                release_id=ref["artifact_id"],
                expected_checksum=ref["checksum"],
            )
            records = await provider.fetch_futures_execution_daily(symbol, trade_date, trade_date)
        except (DatasetReleaseError, ValueError, OSError) as exc:
            raise SimulationIsolationError(f"{symbol} 无法读取已冻结的期货执行规则: {exc}") from exc
        if len(records) != 1 or records[0].rules_available_at > at:
            raise SimulationIsolationError(f"{symbol} 在 {trade_date} 缺少点时期货规则")
        record = records[0]
        rule = AssetRule(
            instrument_type=InstrumentType.FUTURES,
            lot_size=Decimal("1"),
            enforce_t_plus_1=False,
            stamp_tax_rate=_ZERO,
            commission_rate=record.open_fee_rate,
            commission_min=_ZERO,
            price_limit_pct=None,
            price_tick=record.tick_size,
            allow_short=True,
            description="冻结合约的交易所时段、保证金、分向费用和正式结算。",
        )
        return SimulationAssetRule(
            "futures",
            Market.FUTURE,
            InstrumentType.FUTURES,
            rule,
            multiplier=record.multiplier,
            margin_rate=record.margin_rate,
        ), record

    async def process_bar(
        self,
        session_id: str,
        event: SimulationBarEvent,
    ) -> SimulationProcessResult:
        session = await self._session(session_id, for_update=True)
        if session.status != SimulationSessionStatus.RUNNING.value:
            raise SimulationTransitionError("只有 running 模拟会话可以推进行情")
        account = await self._account(session.simulation_account_id, for_update=True)
        self._require_active_account(account)
        config = SimulationConfig.from_dict(session.config)
        if config.schema_version == "v2" and event.phase is None:
            raise SimulationIsolationError("v2 会话要求包含交易日和可用时点的行情")
        existing = await self.repo.get_market_event(
            session_id, event.source_event_id, for_update=True
        )
        if existing is not None:
            if existing.checksum != event.checksum:
                raise SimulationConflictError("相同 source_event_id 对应不同 Bar")
            if existing.status == SimulationMarketEventStatus.PROCESSED.value:
                duplicate_clock_at = _clock_at(session) or event.market_at
                return SimulationProcessResult(
                    source_event_id=event.source_event_id,
                    duplicate=True,
                    fill_ids=(),
                    rejected_order_ids=(),
                    equity=account.equity,
                    clock_at=duplicate_clock_at,
                )
            existing.status = SimulationMarketEventStatus.PROCESSING.value
            existing.error_summary = None
            market_event = existing
        else:
            market_event = await self.repo.add_market_event(
                simulation_session_id=session_id,
                source_event_id=event.source_event_id,
                checksum=event.checksum,
                status=SimulationMarketEventStatus.PROCESSING.value,
                symbol=event.bar.symbol.code,
                market=event.bar.symbol.market.value,
                timestamp=event.market_at,
                payload=event.as_dict(),
            )

        current_at = _clock_at(session)
        if current_at is not None and event.market_at < current_at:
            raise SimulationConflictError("模拟市场时钟禁止倒退")
        if event.phase is not None:
            current_date = _clock_date(session)
            if current_date is not None and event.business_date < current_date:
                raise SimulationConflictError("模拟交易日禁止倒退")
            if event.bar.symbol.market is Market.A_SHARE:
                dates = await self.repo.trading_dates("SSE", through=event.business_date, limit=1)
                if not dates or dates[0] != event.business_date:
                    raise SimulationIsolationError("行情交易日缺少沪深开市记录")
                if event.bar.timestamp.astimezone(_SHANGHAI).date() != event.business_date:
                    raise SimulationIsolationError("现货行情时间与交易日不符")
                if event.iopv_available_at is not None and (
                    event.iopv_available_at.astimezone(_SHANGHAI).date() != event.business_date
                ):
                    raise SimulationIsolationError("IOPV 必须在该事件交易日发布")
            latest_symbol_event = await self.repo.latest_market_event(
                session_id, event.bar.symbol.code
            )
            if latest_symbol_event is not None and (
                latest_symbol_event.payload.get("trade_date") == event.business_date.isoformat()
            ):
                prior_phase = latest_symbol_event.payload.get("phase")
                if (
                    event.phase is SimulationMarketPhase.OPEN
                    or prior_phase == SimulationMarketPhase.SETTLEMENT
                    or (
                        prior_phase == SimulationMarketPhase.CLOSE
                        and event.phase is not SimulationMarketPhase.SETTLEMENT
                    )
                ):
                    raise SimulationConflictError("行情阶段与同标的当日已处理证据顺序冲突")
        futures_rule = None
        futures_daily = None
        if event.phase is not None and event.bar.symbol.market is Market.FUTURE:
            futures_rule, futures_daily = await self._futures_rule(
                session, event.bar.symbol.code, trade_date=event.business_date, at=event.market_at
            )
            if event.phase is SimulationMarketPhase.SETTLEMENT:
                if event.market_at < futures_daily.available_at or (
                    event.settlement_price != futures_daily.settlement_price
                ):
                    raise SimulationIsolationError("结算事件与已可用的交易所正式结算证据不一致")
            elif (
                not futures_daily.session_open_at
                <= event.bar.timestamp
                <= futures_daily.session_close_at
            ):
                raise SimulationIsolationError("期货事件超出冻结的交易日时段")
            elif event.phase is SimulationMarketPhase.CLOSE and (
                event.bar.timestamp != futures_daily.session_close_at
                or event.market_at < futures_daily.available_at
                or event.bar.close != futures_daily.close
            ):
                raise SimulationIsolationError("期货收盘事件与已可用的冻结日记录不一致")
            elif event.phase is SimulationMarketPhase.OPEN and (
                event.bar.timestamp != futures_daily.session_open_at
            ):
                raise SimulationIsolationError("期货开盘事件与冻结的时段起点不一致")
            if (
                event.tradable
                and event.market_at >= futures_daily.available_at
                and futures_daily.trading_status
                in {FuturesTradingStatus.SUSPENDED, FuturesTradingStatus.NO_TRADE}
            ):
                raise SimulationIsolationError("可交易期货事件与冻结的停市或无交易记录矛盾")
            multipliers = session.clock.get("futures_multipliers", {})
            assert isinstance(multipliers, dict)
            prior = multipliers.get(event.bar.symbol.code)
            if prior is not None and Decimal(str(prior)) != futures_rule.multiplier:
                raise SimulationIsolationError("同一具体合约的乘数发生漂移")
            session.clock = {
                **session.clock,
                "futures_multipliers": {
                    **multipliers,
                    event.bar.symbol.code: str(futures_rule.multiplier),
                },
            }
        previous = await self.repo.latest_market_event(
            session_id,
            event.bar.symbol.code,
            before=event.market_at,
            phase=("close" if event.phase is not None else None),
        )
        previous_close = Decimal(str(previous.payload["close"])) if previous is not None else None
        orders = await self.repo.list_orders(
            session_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            symbol=event.bar.symbol.code,
            limit=10000,
            for_update=True,
        )
        fill_ids: list[str] = []
        rejected: list[str] = []
        cash_observation = event.phase is not None and event.bar.symbol.market is Market.A_SHARE
        tradable_observation = event.phase in {
            SimulationMarketPhase.OPEN,
            SimulationMarketPhase.CONTINUOUS,
        }
        quantity_left = (
            (event.observable_volume or _ZERO) * config.matching.max_participation
            if tradable_observation
            else None
        )
        turnover_left = None
        missing_prior_turnover = False
        if cash_observation and event.phase is SimulationMarketPhase.OPEN:
            share = config.matching.max_prior_turnover_share
            if share is not None and event.tradable:
                dates = await self.repo.trading_dates(
                    "SSE", through=event.business_date - timedelta(days=1), limit=20
                )
                past_amounts = await self.repo.prior_turnovers(
                    session_id, event.bar.symbol.code, dates, before=event.market_at
                )
                missing_prior_turnover = len(past_amounts) != 20
                turnover_left = _ZERO if missing_prior_turnover else median(past_amounts) * share
        for order in orders:
            attempt = 0
            max_days = config.matching.max_open_trading_days if cash_observation else None
            if max_days is not None:
                if event.phase not in {SimulationMarketPhase.OPEN, SimulationMarketPhase.CLOSE}:
                    continue
                origin = order.eligible_after.astimezone(_SHANGHAI).date()
                if event.business_date <= origin:
                    continue
                open_days = await self.repo.trading_dates(
                    "SSE", after=origin, through=event.business_date, limit=max_days + 1
                )
                attempt = len(open_days)
                if attempt > max_days or (
                    attempt == max_days and event.phase is SimulationMarketPhase.CLOSE
                ):
                    await self._close_order(
                        session,
                        account,
                        order,
                        status="cancelled",
                        reason="trading_day_expired",
                        actor=event.actor,
                        market_event=event,
                    )
                    continue
                if event.phase is SimulationMarketPhase.OPEN:
                    if (
                        order.rule_snapshot.get("last_open_attempt")
                        == event.business_date.isoformat()
                    ):
                        continue
                    order.rule_snapshot = {
                        **order.rule_snapshot,
                        "last_open_attempt": event.business_date.isoformat(),
                    }
            asset_rule = futures_rule or SimulationAssetRule.from_dict(order.rule_snapshot)
            if futures_daily is not None and order.position_effect == SimulationPositionEffect.OPEN:
                cutoff = min(
                    futures_daily.last_trade_date,
                    futures_daily.delivery_start_date or futures_daily.last_trade_date,
                )
                if (
                    event.business_date >= cutoff
                    or futures_daily.trading_status is FuturesTradingStatus.CLOSE_ONLY
                ):
                    await self._close_order(
                        session,
                        account,
                        order,
                        status="cancelled",
                        reason="futures_close_only_or_delivery_cutoff",
                        actor=event.actor,
                        market_event=event,
                    )
                    continue
            if (
                config.schema_version == "v2"
                and futures_daily is not None
                and order.position_effect == SimulationPositionEffect.OPEN
                and tradable_observation
                and event.bar.timestamp > order.eligible_after
                and not await self._roll_open_can_match(session, account, order, event)
            ):
                continue
            outcome = match_order(
                order=PendingOrder(
                    order_id=order.simulation_order_id,
                    side=Side(order.side),
                    order_type=OrderType(order.order_type),
                    time_in_force=TimeInForce(order.time_in_force),
                    remaining_quantity=order.quantity - order.filled_quantity,
                    limit_price=order.price,
                    eligible_after=order.eligible_after,
                    full_liquidation=order.rule_snapshot.get("full_liquidation") is True,
                ),
                bar=event.bar,
                previous_close=previous_close,
                asset_rule=asset_rule,
                config=config.matching,
                event=event,
                quantity_cap=quantity_left,
                turnover_cap=turnover_left,
                price_bounds=(
                    (futures_daily.lower_limit, futures_daily.upper_limit)
                    if futures_daily is not None
                    else None
                ),
            )
            if outcome.action is MatchAction.WAIT:
                if tradable_observation:
                    await self._audit(
                        session,
                        actor=event.actor,
                        action="order_waiting",
                        target=order.simulation_order_id,
                        payload={
                            "source_event_id": event.source_event_id,
                            "trade_date": event.business_date.isoformat(),
                            "reason": (
                                "missing_prior_turnover"
                                if missing_prior_turnover
                                else outcome.reason
                            ),
                        },
                    )
                if max_days is not None and attempt == max_days:
                    await self._close_order(
                        session,
                        account,
                        order,
                        status="cancelled",
                        reason="trading_day_expired",
                        actor=event.actor,
                        market_event=event,
                    )
                continue
            if outcome.action in {MatchAction.REJECT, MatchAction.CANCEL}:
                await self._close_order(
                    session,
                    account,
                    order,
                    status=("rejected" if outcome.action is MatchAction.REJECT else "cancelled"),
                    reason=outcome.reason,
                    actor=event.actor,
                    market_event=event,
                )
                if outcome.action is MatchAction.REJECT:
                    rejected.append(order.simulation_order_id)
                continue
            assert outcome.fill_price is not None
            assert outcome.raw_price is not None
            try:
                fill = await self._apply_fill(
                    session=session,
                    account=account,
                    order=order,
                    quantity=outcome.quantity,
                    fill_price=outcome.fill_price,
                    raw_price=outcome.raw_price,
                    event=event,
                    config=config,
                    asset_rule=asset_rule,
                    futures_daily=futures_daily,
                )
            except SimulationRiskError as exc:
                if exc.reason == "fill_cash_shortfall" and order.rule_snapshot.get(
                    "waits_for_sale_cash"
                ):
                    await self._audit(
                        session,
                        actor=event.actor,
                        action="order_waiting",
                        target=order.simulation_order_id,
                        payload={
                            "source_event_id": event.source_event_id,
                            "trade_date": event.business_date.isoformat(),
                            "reason": "awaiting_available_sale_proceeds",
                        },
                    )
                    if max_days is not None and attempt == max_days:
                        await self._close_order(
                            session,
                            account,
                            order,
                            status="cancelled",
                            reason="trading_day_expired",
                            actor=event.actor,
                            market_event=event,
                        )
                    continue
                await self._close_order(
                    session,
                    account,
                    order,
                    status="rejected",
                    reason=exc.reason,
                    actor=event.actor,
                    market_event=event,
                )
                rejected.append(order.simulation_order_id)
                continue
            fill_ids.append(fill.simulation_fill_id)
            if quantity_left is not None:
                quantity_left -= fill.quantity
            if turnover_left is not None:
                turnover_left -= fill.quantity * fill.price * asset_rule.multiplier
            expired = max_days is not None and attempt == max_days
            if (outcome.cancel_remainder or expired) and order.status != "filled":
                await self._close_order(
                    session,
                    account,
                    order,
                    status="cancelled",
                    reason="trading_day_expired" if expired else "ioc_remainder",
                    actor=event.actor,
                    market_event=event,
                )

        await self._mark_to_market_and_settle(session, account, event, futures_rule, config)
        if futures_daily is not None and event.phase is SimulationMarketPhase.SETTLEMENT:
            cutoff = min(
                futures_daily.last_trade_date,
                futures_daily.delivery_start_date or futures_daily.last_trade_date,
            )
            if event.business_date >= cutoff and any(
                row.symbol == event.bar.symbol.code and row.total_quantity > 0
                for row in await self.repo.list_positions(account.simulation_account_id)
            ):
                session.status = SimulationSessionStatus.PAUSED.value
                session.paused_at = datetime.now(UTC)
                await self._audit(
                    session,
                    actor=event.actor,
                    action="futures_delivery_cutoff",
                    target=event.bar.symbol.code,
                    payload={"trade_date": event.business_date.isoformat()},
                )
        session.clock = {
            **session.clock,
            "current_at": event.market_at.isoformat(),
            "trade_date": event.business_date.isoformat(),
            "speed": session.config["clock_speed"],
            "last_source_event_id": event.source_event_id,
        }
        session.updated_at = datetime.now(UTC)
        await self._revalue_account(account)
        market_event.status = SimulationMarketEventStatus.PROCESSED.value
        market_event.processed_at = datetime.now(UTC)
        market_event.error_summary = None
        await self._audit(
            session,
            actor=event.actor,
            action="market_event_processed",
            target=event.source_event_id,
            payload={
                "symbol": event.bar.symbol.code,
                "timestamp": event.market_at.isoformat(),
                "fill_ids": fill_ids,
                "rejected_order_ids": rejected,
                "equity": str(account.equity),
            },
        )
        return SimulationProcessResult(
            source_event_id=event.source_event_id,
            duplicate=False,
            fill_ids=tuple(fill_ids),
            rejected_order_ids=tuple(rejected),
            equity=account.equity,
            clock_at=event.market_at,
        )

    async def process_corporate_action(
        self,
        session_id: str,
        event: SimulationCorporateAction,
    ) -> SimulationProcessResult:
        session = await self._session(session_id, for_update=True)
        if session.status != SimulationSessionStatus.RUNNING.value:
            raise SimulationTransitionError("只有 running 模拟会话可以接收公司行为")
        account = await self._account(session.simulation_account_id, for_update=True)
        self._require_active_account(account)
        config = SimulationConfig.from_dict(session.config)
        if config.schema_version != "v2":
            raise SimulationIsolationError("公司行为要求模拟会话使用 v2 行情")
        event_id = event.event_id()
        body = event.as_dict()
        checksum = stable_checksum(body)
        previous = await self.repo.get_market_event(session_id, event_id, for_update=True)
        if previous is not None and previous.checksum != checksum:
            raise SimulationConflictError("同一公告事件对应不同内容")
        if previous is not None and previous.status == SimulationMarketEventStatus.PROCESSED:
            return SimulationProcessResult(
                event_id, True, (), (), account.equity, _clock_at(session) or event.available_at
            )

        current_at = _clock_at(session)
        current_date = _clock_date(session)
        if (current_at is not None and event.available_at < current_at) or (
            current_date is not None and event.trade_date < current_date
        ):
            raise SimulationConflictError("公司行为不可回填到模拟时钟之前")
        dates = await self.repo.trading_dates("SSE", through=event.trade_date, limit=1)
        if (
            dates != [event.trade_date]
            or event.available_at.astimezone(_SHANGHAI).date() != event.trade_date
        ):
            raise SimulationIsolationError("公司行为须落在明确的沪深开市日")
        rule = await self._frozen_asset_rule(
            session, event.symbol, decision_at=event.available_at, config=config
        )
        if rule.instrument_type is not InstrumentType.ETF:
            raise SimulationIsolationError("此公司行为入口适用已冻结的 ETF 标的")
        position = await self.repo.get_position(
            account.simulation_account_id, event.symbol, PositionSide.LONG.value, for_update=True
        )
        cash_delta = _ZERO
        if event.kind is SimulationCorporateActionKind.CASH_RECORD:
            close = await self.repo.latest_market_event(
                session_id, event.symbol, phase="close", at_or_before=event.available_at
            )
            if close is None or close.payload.get("trade_date") != event.trade_date.isoformat():
                raise SimulationIsolationError("权益登记使用当日收盘处理后的持仓")
            body["entitled_quantity"] = str(
                position.total_quantity if position is not None else _ZERO
            )
            body["close_event_id"] = close.source_event_id
            body["close_checksum"] = close.checksum
        elif event.kind is SimulationCorporateActionKind.CASH_PAYMENT:
            record = await self.repo.get_market_event(
                session_id, event.event_id(SimulationCorporateActionKind.CASH_RECORD)
            )
            if (
                record is None
                or record.status != SimulationMarketEventStatus.PROCESSED
                or record.timestamp >= event.available_at
                or record.payload.get("source") != event.source
            ):
                raise SimulationIsolationError("现金到账缺少已处理的同一公告权益登记")
            assert event.net_cash_per_unit is not None
            quantity = Decimal(str(record.payload["entitled_quantity"]))
            cash_delta = (quantity * event.net_cash_per_unit).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            account.cash += cash_delta
            body["entitled_quantity"] = str(quantity)
            body["record_event_id"] = record.source_event_id
        else:
            await self._split_position(session, account, event, position)

        if previous is None:
            await self.repo.add_market_event(
                simulation_session_id=session_id,
                source_event_id=event_id,
                checksum=checksum,
                status=SimulationMarketEventStatus.PROCESSED.value,
                symbol=event.symbol,
                market=Market.A_SHARE.value,
                timestamp=event.available_at,
                payload=body,
                processed_at=datetime.now(UTC),
            )
        else:
            previous.payload = body
            previous.status = SimulationMarketEventStatus.PROCESSED.value
            previous.error_summary = None
            previous.processed_at = datetime.now(UTC)
        session.clock = {
            **session.clock,
            "current_at": event.available_at.isoformat(),
            "trade_date": event.trade_date.isoformat(),
            "last_source_event_id": event_id,
            "speed": session.config["clock_speed"],
        }
        session.updated_at = datetime.now(UTC)
        await self._revalue_account(account)
        await self._ledger(
            session,
            account,
            event_type=event.kind.value,
            reference_id=event_id,
            occurred_at=event.available_at,
            cash_delta=cash_delta,
            margin_delta=_ZERO,
            realized_pnl=_ZERO,
            commission=_ZERO,
            tax=_ZERO,
            payload=body,
        )
        await self._audit(
            session,
            actor=event.actor,
            action="corporate_action_processed",
            target=event_id,
            payload={**body, "checksum": checksum},
        )
        return SimulationProcessResult(event_id, False, (), (), account.equity, event.available_at)

    async def _split_position(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        event: SimulationCorporateAction,
        position: SimulationPositionModel | None,
    ) -> None:
        latest = await self.repo.latest_market_event(session.simulation_session_id, event.symbol)
        if latest is not None and latest.payload.get("trade_date") == event.trade_date.isoformat():
            raise SimulationIsolationError("拆分需要在生效交易日的首条行情前处理")
        assert event.split_ratio is not None
        if position is not None and position.total_quantity > 0:
            for lot in position.lots:
                shares = Decimal(str(lot["quantity"])) * event.split_ratio
                if shares != shares.to_integral_value():
                    raise SimulationIsolationError("拆分产生零碎份额,缺少现金替代规则")
        for order in await self.repo.list_orders(
            session.simulation_session_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            symbol=event.symbol,
            for_update=True,
            limit=10000,
        ):
            await self._close_order(
                session,
                account,
                order,
                status="cancelled",
                reason="share_split",
                actor=event.actor,
            )
        if position is not None and position.total_quantity > 0:
            position.lots = [
                {**lot, "quantity": str(Decimal(str(lot["quantity"])) * event.split_ratio)}
                for lot in position.lots
            ]
            position.total_quantity *= event.split_ratio
            position.available_quantity = _matured_quantity(position, event.trade_date)
            position.average_price = _money(position.average_price / event.split_ratio)
            position.last_price = _money(position.last_price / event.split_ratio)
            position.updated_at = datetime.now(UTC)

    async def cancel_order(
        self, session_id: str, order_id: str, *, actor: str
    ) -> SimulationOrderModel:
        session = await self._session(session_id, for_update=True)
        if session.status not in {
            SimulationSessionStatus.RUNNING.value,
            SimulationSessionStatus.PAUSED.value,
        }:
            raise SimulationTransitionError("当前会话状态不允许撤销模拟订单")
        account = await self._account(session.simulation_account_id, for_update=True)
        order = await self.repo.get_order(order_id, for_update=True)
        if order is None or order.simulation_session_id != session_id:
            raise SimulationNotFoundError("模拟订单不存在")
        if order.status not in _ACTIVE_ORDER_STATUSES:
            raise SimulationTransitionError("模拟订单已处于终态")
        await self._close_order(
            session,
            account,
            order,
            status="cancelled",
            reason="manual_cancel",
            actor=actor,
        )
        await self._revalue_account(account)
        return order

    async def recover_active_sessions(self) -> tuple[str, ...]:
        """从持久化账本恢复活动模拟会话; 不会访问任何 Broker。"""

        sessions = await self.repo.list_sessions(
            statuses=(
                SimulationSessionStatus.RUNNING.value,
                SimulationSessionStatus.PAUSED.value,
            ),
            limit=10000,
        )
        recovered: list[str] = []
        for listed in sessions:
            session = await self._session(listed.simulation_session_id, for_update=True)
            account = await self._account(session.simulation_account_id, for_update=True)
            active = await self.repo.list_orders(
                session.simulation_session_id,
                statuses=_ACTIVE_ORDER_STATUSES,
                limit=10000,
                for_update=True,
            )
            required_frozen = sum((item.reserved_cash for item in active), _ZERO)
            liquid = account.cash + account.frozen_cash
            if required_frozen > liquid:
                session.status = SimulationSessionStatus.PAUSED.value
                await self._audit(
                    session,
                    actor="system",
                    action="recovery_failed",
                    target=session.simulation_session_id,
                    payload={
                        "reason": "reserved_cash_exceeds_liquid",
                        "required_frozen": str(required_frozen),
                        "liquid": str(liquid),
                    },
                )
                continue
            account.frozen_cash = required_frozen
            account.cash = liquid - required_frozen
            positions = await self.repo.list_positions(
                account.simulation_account_id, for_update=True
            )
            for position in positions:
                reserved = sum(
                    (
                        order.reserved_quantity
                        for order in active
                        if order.symbol == position.symbol
                        and order.position_side == position.position_side
                    ),
                    _ZERO,
                )
                if reserved > position.total_quantity:
                    session.status = SimulationSessionStatus.PAUSED.value
                    await self._audit(
                        session,
                        actor="system",
                        action="recovery_failed",
                        target=position.symbol,
                        payload={
                            "reason": "reserved_position_exceeds_total",
                            "reserved": str(reserved),
                            "total": str(position.total_quantity),
                        },
                    )
                    break
                position.frozen_quantity = reserved
                recovered_date = _clock_date(session) or date.min
                position.available_quantity = max(
                    _ZERO,
                    _matured_quantity(position, recovered_date) - reserved,
                )
            processing = await self.repo.list_market_events(
                session.simulation_session_id,
                statuses=(SimulationMarketEventStatus.PROCESSING.value,),
                limit=10000,
                for_update=True,
            )
            for item in processing:
                item.status = SimulationMarketEventStatus.FAILED.value
                item.error_summary = "process restart interrupted event; retry allowed"
            account.margin_used = sum((item.margin_used for item in positions), _ZERO)
            await self._revalue_account(account)
            session.recovery_count += 1
            await self._audit(
                session,
                actor="system",
                action="restart_recovered",
                target=session.simulation_session_id,
                payload={
                    "active_orders": len(active),
                    "interrupted_events": [item.source_event_id for item in processing],
                    "recovery_count": session.recovery_count,
                },
            )
            recovered.append(session.simulation_session_id)
        return tuple(recovered)

    async def evaluate_session(
        self,
        session_id: str,
        *,
        actor: str,
        minimum_trading_days: int = 2,
    ) -> dict[str, object]:
        session = await self._session(session_id, for_update=True)
        if session.status != SimulationSessionStatus.STOPPED.value:
            raise SimulationTransitionError("只有 stopped 会话可以评估模拟晋级")
        account = await self._account(session.simulation_account_id)
        market_events = SimulationMarketEventModel
        trade_date = func.coalesce(
            market_events.payload["trade_date"].as_string(),
            func.date(market_events.timestamp).cast(String),
        )
        day_stmt = select(func.count(distinct(trade_date))).where(
            SimulationMarketEventModel.simulation_session_id == session_id,
            market_events.status == SimulationMarketEventStatus.PROCESSED.value,
            market_events.payload["open"].as_string().is_not(None),
        )
        trading_days = int((await self.repo.session.execute(day_stmt)).scalar_one())
        failed_events = await self.repo.list_market_events(
            session_id,
            statuses=(SimulationMarketEventStatus.FAILED.value,),
            limit=1,
        )
        ledger = await self.repo.list_ledger(session_id)
        equities = [item.equity_after for item in ledger]
        max_drawdown = _max_drawdown(equities or [account.initial_cash])
        eligible = trading_days >= minimum_trading_days and not failed_events and account.equity > 0
        session.promotion_status = (
            SimulationPromotionStatus.ELIGIBLE.value
            if eligible
            else SimulationPromotionStatus.FAILED.value
        )
        report = await self.build_report(session_id)
        result = {
            **report,
            "minimum_trading_days": minimum_trading_days,
            "trading_days": trading_days,
            "max_drawdown": str(max_drawdown),
            "promotion_status": session.promotion_status,
            "automatic_live_promotion": False,
        }
        await self._audit(
            session,
            actor=actor,
            action="promotion_evaluated",
            target=session_id,
            payload=result,
        )
        return result

    async def build_report(self, session_id: str) -> dict[str, object]:
        session = await self._session(session_id)
        account = await self._account(session.simulation_account_id)
        row_limit = 10000
        fills = await self.repo.list_fills(session_id)
        orders = await self.repo.list_orders(session_id, limit=row_limit)
        ledger = await self.repo.list_ledger(session_id, limit=row_limit)
        run = await self.repo.get_research_run(session.validation_run_id)
        reference_equity = None
        if run is not None and isinstance(run.result, dict):
            reference_equity = run.result.get("final_equity")
        simulation_return = (
            account.equity / account.initial_cash - Decimal("1")
            if account.initial_cash > 0
            else _ZERO
        )
        deviation = (
            account.equity - Decimal(str(reference_equity))
            if reference_equity is not None
            else None
        )
        report: dict[str, object] = {
            "mode": SIMULATION_MODE,
            "session_id": session_id,
            "account_id": account.simulation_account_id,
            "strategy_id": session.strategy_id,
            "strategy_version": session.strategy_version,
            "validation_run_id": session.validation_run_id,
            "data_release_id": session.data_release_id,
            "status": session.status,
            "promotion_status": session.promotion_status,
            "initial_cash": str(account.initial_cash),
            "final_equity": str(account.equity),
            "simulation_return": str(simulation_return),
            "reference_backtest_final_equity": (
                str(reference_equity) if reference_equity is not None else None
            ),
            "equity_deviation": str(deviation) if deviation is not None else None,
            "order_count": len(orders),
            "fill_count": len(fills),
            "commission_paid": str(sum((item.commission for item in fills), _ZERO)),
            "tax_paid": str(sum((item.tax for item in fills), _ZERO)),
            "max_drawdown": str(
                _max_drawdown(
                    [item.equity_after for item in ledger] or [account.initial_cash, account.equity]
                )
            ),
            "simulation_is_not_return_proof": True,
            "automatic_live_promotion": False,
        }
        if run is not None and run.strategy_kind == "fixed_etf" and session.config.get(
            "forward_decisions"
        ) is True:
            report["fixed_etf_observation"] = await build_etf_observation(
                self.repo, ledger=ledger, orders=orders, as_of=_clock_date(session), row_limit=row_limit,
            )
        return report

    async def _target_to_order(
        self,
        *,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        decision: SimulationDecision,
        target: SimulationTarget,
        intent_index: int,
    ) -> SimulationOrderModel | None:
        config = SimulationConfig.from_dict(session.config)
        forward = decision.forward_evidence
        cutoff = datetime.fromisoformat(str(forward["decision_at"])) if forward else None
        if decision.is_historical_futures_replay:
            assert cutoff is not None
            latest = await self.repo.futures_replay_reference(
                session.simulation_session_id,
                target.symbol,
                cutoff.astimezone(_SHANGHAI).date(),
                cutoff,
            )
        else:
            latest = await self.repo.latest_market_event(
                session.simulation_session_id,
                target.symbol,
                phase="close" if forward else None,
                at_or_before=cutoff,
            )
        if latest is None:
            raise SimulationRiskError(
                "missing_market_price",
                f"{target.symbol} 尚无已处理行情, 不能生成模拟订单",
            )
        market_at = cutoff or latest.timestamp
        clock_at = _clock_at(session)
        if config.schema_version == "v2" and clock_at is not None:
            market_at = max(market_at, clock_at)
        if config.schema_version == "v2" or target.asset_rule_key == "commodity_etf":
            asset_rule = await self._frozen_asset_rule(
                session,
                target.symbol,
                decision_at=market_at,
                config=config,
                trade_date=(
                    date.fromisoformat(str(latest.payload["trade_date"]))
                    if latest.payload.get("trade_date") is not None
                    else None
                ),
            )
            if (asset_rule.key, asset_rule.market, asset_rule.instrument_type) != (
                target.asset_rule_key,
                target.market,
                target.instrument_type,
            ):
                raise SimulationIsolationError(f"{target.symbol} 的目标分类与冻结发布不一致")
        else:
            asset_rule = resolve_simulation_rule(
                key=target.asset_rule_key,
                market=target.market,
                instrument_type=target.instrument_type,
                symbol=target.symbol,
            )
        if target.position_side is PositionSide.SHORT and not config.risk.allow_short:
            return await self._rejected_order(
                session=session,
                decision=decision,
                target=target,
                intent_index=intent_index,
                asset_rule=asset_rule,
                reason="short_not_allowed",
                message="模拟风险配置未允许空头",
            )
        reference_price = (
            target.limit_price
            if target.limit_price is not None
            else (
                _futures_replay_price(latest)
                if decision.is_historical_futures_replay
                else Decimal(str(latest.payload["close"]))
            )
        )
        position = await self.repo.get_position(
            account.simulation_account_id,
            target.symbol,
            target.position_side.value,
            for_update=True,
        )
        if (
            config.schema_version == "v2"
            and not asset_rule.is_futures
            and target.limit_price is None
            and position is not None
            and position.last_price > 0
        ):
            reference_price = position.last_price
        current_quantity = position.total_quantity if position is not None else _ZERO
        active = await self.repo.list_orders(
            session.simulation_session_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            symbol=target.symbol,
            limit=10000,
            for_update=True,
        )
        projected = current_quantity
        for pending in active:
            if pending.position_side != target.position_side.value:
                continue
            remaining = pending.quantity - pending.filled_quantity
            if pending.position_effect == SimulationPositionEffect.OPEN.value:
                projected += remaining
            else:
                projected -= remaining
        delta = target.target_quantity - projected
        if delta == 0:
            return None
        effect = SimulationPositionEffect.OPEN if delta > 0 else SimulationPositionEffect.CLOSE
        full_liquidation = (
            config.schema_version == "v2"
            and asset_rule.instrument_type is InstrumentType.ETF
            and effect is SimulationPositionEffect.CLOSE
            and target.target_quantity == 0
            and projected == current_quantity
        )
        quantity = abs(delta) if full_liquidation else asset_rule.rule.round_to_lot(abs(delta))
        if quantity <= 0:
            return await self._rejected_order(
                session=session,
                decision=decision,
                target=target,
                intent_index=intent_index,
                asset_rule=asset_rule,
                reason="invalid_quantity",
                message="目标差额按最小交易单位取整后为 0",
                effect=(
                    effect
                    if config.schema_version == "v2" and asset_rule.is_futures
                    else SimulationPositionEffect.OPEN
                ),
            )
        side = _order_side(target.position_side, effect)
        intent_key = (
            f"{session.simulation_session_id}:{decision.decision_id}:"
            f"{intent_index}:{target.symbol}:{target.position_side.value}"
        )
        waits_for_sale_cash = False
        try:
            reserve_cash, reserve_quantity = await self._risk_and_reserve(
                session=session,
                account=account,
                position=position,
                asset_rule=asset_rule,
                target=target,
                effect=effect,
                quantity=quantity,
                reference_price=reference_price,
            )
            status = "acknowledged"
            reject_reason = None
            reject_message = None
        except SimulationRiskError as exc:
            reserve_cash = _ZERO
            reserve_quantity = _ZERO
            if forward and not asset_rule.is_futures and exc.reason == "insufficient_cash":
                waits_for_sale_cash = any(
                    item.position_effect == SimulationPositionEffect.CLOSE
                    for item in await self.repo.list_orders(
                        session.simulation_session_id,
                        statuses=_ACTIVE_ORDER_STATUSES,
                        decision_id=decision.decision_id,
                        limit=config.risk.max_active_orders,
                    )
                )
            status = "acknowledged" if waits_for_sale_cash else "rejected"
            reject_reason = None if waits_for_sale_cash else exc.reason
            reject_message = None if waits_for_sale_cash else str(exc)

        order = await self.repo.add_order(
            simulation_order_id=new_simulation_id("O"),
            intent_key=intent_key,
            simulation_account_id=account.simulation_account_id,
            simulation_session_id=session.simulation_session_id,
            decision_id=decision.decision_id,
            strategy_id=session.strategy_id,
            signal_trace_id=target.signal_trace_id,
            symbol=target.symbol,
            market=target.market.value,
            instrument_type=target.instrument_type.value,
            asset_rule_key=target.asset_rule_key,
            position_side=target.position_side.value,
            position_effect=effect.value,
            side=side.value,
            order_type=target.order_type.value,
            time_in_force=target.time_in_force.value,
            quantity=quantity,
            price=target.limit_price,
            filled_quantity=_ZERO,
            average_fill_price=None,
            status=status,
            reject_reason=reject_reason,
            reject_message=reject_message,
            rule_snapshot={
                **asset_rule.as_dict(),
                **({"full_liquidation": True} if full_liquidation else {}),
                **({"waits_for_sale_cash": True} if waits_for_sale_cash else {}),
            },
            reserved_cash=reserve_cash,
            reserved_quantity=reserve_quantity,
            submitted_market_at=market_at,
            eligible_after=market_at,
        )
        await self._audit(
            session,
            actor=decision.actor,
            action=("order_submitted" if status == "acknowledged" else "risk_rejected"),
            target=order.simulation_order_id,
            payload={
                "decision_id": decision.decision_id,
                "signal_trace_id": target.signal_trace_id,
                "symbol": target.symbol,
                "position_side": target.position_side.value,
                "position_effect": effect.value,
                "side": side.value,
                "quantity": str(quantity),
                "status": status,
                "reject_reason": reject_reason,
                **({"waits_for_sale_cash": True} if waits_for_sale_cash else {}),
            },
        )
        return order

    async def _risk_and_reserve(
        self,
        *,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        position: SimulationPositionModel | None,
        asset_rule: SimulationAssetRule,
        target: SimulationTarget,
        effect: SimulationPositionEffect,
        quantity: Decimal,
        reference_price: Decimal,
    ) -> tuple[Decimal, Decimal]:
        config = SimulationConfig.from_dict(session.config)
        active_count = await self.repo.count_active_orders(session.simulation_session_id)
        if active_count >= config.risk.max_active_orders:
            raise SimulationRiskError("max_active_orders", "活动模拟订单数量超限")
        if reference_price <= 0:
            raise SimulationRiskError("invalid_price", "模拟风控参考价格必须为正")
        notional = quantity * reference_price * asset_rule.multiplier
        if notional > config.risk.max_order_value:
            raise SimulationRiskError(
                "max_order_value",
                f"模拟订单金额 {notional} 超过 {config.risk.max_order_value}",
            )
        if effect is SimulationPositionEffect.CLOSE:
            available = position.available_quantity if position is not None else _ZERO
            if available < quantity:
                raise SimulationRiskError(
                    "insufficient_position",
                    f"可用模拟持仓 {available} 小于平仓数量 {quantity}",
                )
            assert position is not None
            position.frozen_quantity += quantity
            position.available_quantity -= quantity
            return _ZERO, quantity

        current_notional = (
            position.total_quantity * reference_price * asset_rule.multiplier
            if position is not None
            else _ZERO
        )
        active_total, active_symbol = await self._active_open_notional(
            session.simulation_session_id, symbol=target.symbol
        )
        if current_notional + active_symbol + notional > config.risk.max_symbol_position_value:
            raise SimulationRiskError(
                "max_symbol_position_value",
                "模拟单标的目标金额超过风险上限",
            )
        positions = await self.repo.list_positions(account.simulation_account_id)
        gross = sum(
            (
                item.total_quantity * item.last_price * _position_multiplier(session, item)
                for item in positions
            ),
            _ZERO,
        )
        if config.forward_decisions and not asset_rule.is_futures:
            # 已先准备的现金资产减仓在测算中释放名义敞口。买入仍须按成交时点校验现金。
            cash_marks = {
                (row.symbol, row.position_side): row.last_price
                for row in positions
                if row.instrument_type != InstrumentType.FUTURES.value
            }
            for pending in await self.repo.list_orders(
                session.simulation_session_id,
                statuses=_ACTIVE_ORDER_STATUSES,
                limit=config.risk.max_active_orders,
            ):
                if pending.position_effect == SimulationPositionEffect.CLOSE:
                    mark = cash_marks.get((pending.symbol, pending.position_side), _ZERO)
                    gross -= pending.reserved_quantity * mark
        if gross + active_total + notional > account.equity * config.risk.max_gross_exposure:
            raise SimulationRiskError("max_gross_exposure", "模拟组合总敞口超过风险上限")
        buffer = Decimal("1") + config.matching.market_price_buffer_bps / Decimal("10000")
        commission = max(
            notional * asset_rule.rule.commission_rate,
            asset_rule.rule.commission_min,
        )
        required = (
            notional * asset_rule.margin_rate + commission
            if asset_rule.is_futures
            else notional * buffer + commission
        )
        if asset_rule.is_futures:
            projected_margin = account.margin_used + required - commission
            if projected_margin > account.equity * config.risk.max_margin_usage:
                raise SimulationRiskError("max_margin_usage", "模拟期货保证金占用超过上限")
        buying_cash = _buying_cash(session, account, _clock_date(session))
        if buying_cash < required:
            raise SimulationRiskError(
                "insufficient_cash",
                f"模拟可用现金 {buying_cash} 小于预占 {required}",
            )
        account.cash -= required
        account.frozen_cash += required
        return _money(required), _ZERO

    async def _active_open_notional(
        self, session_id: str, *, symbol: str
    ) -> tuple[Decimal, Decimal]:
        """Count outstanding opens so sequential/concurrent targets cannot
        bypass gross and per-symbol exposure caps before they fill.
        """

        total = _ZERO
        active_for_symbol = _ZERO
        for order in await self.repo.list_orders(
            session_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            limit=10000,
        ):
            if order.position_effect != SimulationPositionEffect.OPEN.value:
                continue
            remaining = order.quantity - order.filled_quantity
            if remaining <= 0:
                continue
            latest = await self.repo.latest_market_event(session_id, order.symbol)
            if order.price is not None:
                pending_price = order.price
            elif latest is not None:
                pending_price = Decimal(str(latest.payload["close"]))
            else:
                raise SimulationRiskError(
                    "missing_market_price",
                    f"{order.symbol} 活动订单缺少可恢复的风险参考价",
                )
            pending_rule = SimulationAssetRule.from_dict(order.rule_snapshot)
            pending_notional = remaining * pending_price * pending_rule.multiplier
            total += pending_notional
            if order.symbol == symbol:
                active_for_symbol += pending_notional
        return total, active_for_symbol

    async def _rejected_order(
        self,
        *,
        session: SimulationSessionModel,
        decision: SimulationDecision,
        target: SimulationTarget,
        intent_index: int,
        asset_rule: SimulationAssetRule,
        reason: str,
        message: str,
        effect: SimulationPositionEffect = SimulationPositionEffect.OPEN,
    ) -> SimulationOrderModel:
        clock_at = _clock_at(session)
        if clock_at is None:
            clock_at = datetime.now(UTC)
        order = await self.repo.add_order(
            simulation_order_id=new_simulation_id("O"),
            intent_key=(
                f"{session.simulation_session_id}:{decision.decision_id}:"
                f"{intent_index}:{target.symbol}:{target.position_side.value}"
            ),
            simulation_account_id=session.simulation_account_id,
            simulation_session_id=session.simulation_session_id,
            decision_id=decision.decision_id,
            strategy_id=session.strategy_id,
            signal_trace_id=target.signal_trace_id,
            symbol=target.symbol,
            market=target.market.value,
            instrument_type=target.instrument_type.value,
            asset_rule_key=target.asset_rule_key,
            position_side=target.position_side.value,
            position_effect=effect.value,
            side=_order_side(target.position_side, effect).value,
            order_type=target.order_type.value,
            time_in_force=target.time_in_force.value,
            quantity=target.target_quantity,
            price=target.limit_price,
            filled_quantity=_ZERO,
            average_fill_price=None,
            status="rejected",
            reject_reason=reason,
            reject_message=message,
            rule_snapshot=asset_rule.as_dict(),
            reserved_cash=_ZERO,
            reserved_quantity=_ZERO,
            submitted_market_at=clock_at,
            eligible_after=clock_at,
        )
        await self._audit(
            session,
            actor=decision.actor,
            action="risk_rejected",
            target=order.simulation_order_id,
            payload={"reason": reason, "message": message},
        )
        return order

    async def _apply_fill(
        self,
        *,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        order: SimulationOrderModel,
        quantity: Decimal,
        fill_price: Decimal,
        raw_price: Decimal,
        event: SimulationBarEvent,
        config: SimulationConfig,
        asset_rule: SimulationAssetRule,
        futures_daily: FuturesExecutionDaily | None,
    ) -> SimulationFillModel:
        filled_at = event.market_at
        source_event_id = event.source_event_id
        trade_date = event.business_date
        before_remaining = order.quantity - order.filled_quantity
        event_key = (
            f"{session.simulation_session_id}:{source_event_id}:"
            f"{order.simulation_order_id}:{order.filled_quantity}"
        )
        existing = await self.repo.get_fill_by_event(event_key)
        if existing is not None:
            return existing
        position = await self.repo.get_position(
            account.simulation_account_id,
            order.symbol,
            order.position_side,
            for_update=True,
        )
        turnover = quantity * fill_price * asset_rule.multiplier
        etf_evidence: dict[str, object] = {}
        if futures_daily is not None:
            commission = _futures_fee(futures_daily, order, position, quantity, fill_price)
        elif config.schema_version == "v2" and asset_rule.instrument_type is InstrumentType.ETF:
            prior_turnover, paid_fees = await self.repo.order_fees(order.simulation_order_id)
            order_turnover = prior_turnover + turnover
            total_fee = max(
                order_turnover * asset_rule.rule.commission_rate,
                asset_rule.rule.commission_min,
            ).quantize(_FEE_CENT, rounding=ROUND_HALF_UP)
            commission = _money(total_fee - paid_fees)
            side = Side(order.side)
            etf_evidence = {
                "source_event_id": source_event_id,
                "trade_date": trade_date.isoformat(),
                "side": side.value,
                "signed_quantity": str(quantity if side is Side.BUY else -quantity),
                **_premium_evidence(event.as_dict(), fill_price),
                "fee_breakdown": _etf_fee_breakdown(
                    order_turnover, total_fee, config.matching.etf_exchange_fee_rate
                ),
            }
        else:
            commission = _money(
                max(turnover * asset_rule.rule.commission_rate, asset_rule.rule.commission_min)
            )
        tax = _money(
            turnover * asset_rule.rule.stamp_tax_rate
            if Side(order.side) is Side.SELL and not asset_rule.is_futures
            else _ZERO
        )
        slippage_cost = _money(abs(fill_price - raw_price) * quantity * asset_rule.multiplier)
        cash_before = account.cash
        margin_before = account.margin_used
        realized = _ZERO
        opening = order.position_effect == SimulationPositionEffect.OPEN.value
        reserve_release = _ZERO
        if opening:
            reserve_release = _reservation_slice(
                order.reserved_cash,
                quantity,
                before_remaining,
            )
            required_before_mutation = (
                _money(turnover * asset_rule.margin_rate) + commission
                if asset_rule.is_futures
                else turnover + commission + tax
            )
            if (
                _buying_cash(session, account, trade_date) + reserve_release
                < required_before_mutation
            ):
                raise SimulationRiskError(
                    "fill_cash_shortfall",
                    (f"成交实际需求 {required_before_mutation} 超过已预占及可用现金"),
                )
        if position is None:
            if not opening:
                raise SimulationRiskError("missing_simulation_position", "平仓缺少模拟持仓")
            position = await self.repo.add_position(
                simulation_account_id=account.simulation_account_id,
                symbol=order.symbol,
                market=order.market,
                instrument_type=order.instrument_type,
                asset_rule_key=order.asset_rule_key,
                position_side=order.position_side,
                total_quantity=_ZERO,
                available_quantity=_ZERO,
                frozen_quantity=_ZERO,
                average_price=_ZERO,
                market_value=_ZERO,
                realized_pnl=_ZERO,
                unrealized_pnl=_ZERO,
                margin_used=_ZERO,
                last_price=fill_price,
                last_settlement_price=_ZERO,
                last_settlement_date=None,
                lots=[],
            )
        if opening:
            account.frozen_cash -= reserve_release
            order.reserved_cash -= reserve_release
            if asset_rule.is_futures:
                margin = _money(turnover * asset_rule.margin_rate)
                needed = margin + commission
                self._consume_released_reservation(account, reserve_release, needed)
                account.margin_used += margin
                position.margin_used += margin
                existing_quantity = position.total_quantity
                existing_settlement = (
                    position.last_settlement_price
                    if position.last_settlement_price > 0
                    else position.average_price
                )
                _increase_position(
                    position,
                    quantity,
                    fill_price,
                    available_on=trade_date,
                    as_of=trade_date,
                    track_lot=futures_daily is not None,
                )
                # A newly opened contract participates in the current bar's
                # settlement. Preserve the previous settlement date and blend
                # the old settlement basis with the new fill price; otherwise
                # the first day's variation margin would be skipped.
                position.last_settlement_price = _money(
                    (existing_settlement * existing_quantity + fill_price * quantity)
                    / position.total_quantity
                )
            else:
                needed = turnover + commission + tax
                self._consume_released_reservation(account, reserve_release, needed)
                available_on = (
                    trade_date + timedelta(days=1)
                    if asset_rule.rule.enforce_t_plus_1
                    else trade_date
                )
                _increase_position(
                    position,
                    quantity,
                    fill_price,
                    available_on=available_on,
                    as_of=trade_date,
                    track_lot=True,
                )
        else:
            reserved_release = min(order.reserved_quantity, quantity)
            order.reserved_quantity -= reserved_release
            position.frozen_quantity = max(_ZERO, position.frozen_quantity - reserved_release)
            if asset_rule.is_futures:
                direction = (
                    Decimal("1")
                    if order.position_side == PositionSide.LONG.value
                    else Decimal("-1")
                )
                settlement = (
                    position.last_settlement_price
                    if position.last_settlement_price > 0
                    else position.average_price
                )
                realized = _money(
                    (fill_price - settlement) * asset_rule.multiplier * quantity * direction
                )
                margin_release = _reservation_slice(
                    position.margin_used,
                    quantity,
                    position.total_quantity,
                )
                account.margin_used -= margin_release
                position.margin_used -= margin_release
                account.cash += margin_release + realized - commission
                _decrease_position(
                    position,
                    quantity,
                    as_of=trade_date,
                    track_lot=futures_daily is not None,
                )
            else:
                realized = _money((fill_price - position.average_price) * quantity)
                proceeds = turnover - commission - tax
                account.cash += proceeds
                if config.matching.defer_sale_proceeds and proceeds > 0:
                    deferred = _deferred_proceeds(session, trade_date)
                    session.clock = {
                        **session.clock,
                        "deferred_sale_date": trade_date.isoformat(),
                        "deferred_sale_proceeds": str(deferred + proceeds),
                    }
                _decrease_position(
                    position,
                    quantity,
                    as_of=trade_date,
                    track_lot=True,
                )
            position.realized_pnl += realized

        position.last_price = fill_price
        if not asset_rule.is_futures:
            # Keep every persisted fill-ledger snapshot internally balanced.
            # Market-event close marking may update this again later in the
            # same transaction, but a fill must not temporarily value an
            # existing cash position at zero.
            position.market_value = _money(position.total_quantity * fill_price)
            position.unrealized_pnl = _money(
                (fill_price - position.average_price) * position.total_quantity
            )
        order.average_fill_price = _weighted_fill_price(
            old_average=order.average_fill_price,
            old_quantity=order.filled_quantity,
            fill_price=fill_price,
            fill_quantity=quantity,
        )
        order.filled_quantity += quantity
        order.status = "filled" if order.filled_quantity >= order.quantity else "partially_filled"
        order.updated_at = datetime.now(UTC)
        if order.status == "filled":
            await self._release_residual_reservation(account, position, order)
        await self._revalue_account(account)
        fill = await self.repo.add_fill(
            simulation_fill_id=new_simulation_id("F"),
            fill_event_key=event_key,
            simulation_order_id=order.simulation_order_id,
            simulation_account_id=account.simulation_account_id,
            simulation_session_id=session.simulation_session_id,
            symbol=order.symbol,
            market=order.market,
            position_side=order.position_side,
            position_effect=order.position_effect,
            side=order.side,
            quantity=quantity,
            price=fill_price,
            commission=commission,
            tax=tax,
            slippage_cost=slippage_cost,
            filled_at=filled_at,
        )
        await self._ledger(
            session,
            account,
            event_type="fill",
            reference_id=fill.simulation_fill_id,
            occurred_at=filled_at,
            cash_delta=account.cash - cash_before,
            margin_delta=account.margin_used - margin_before,
            realized_pnl=realized,
            commission=commission,
            tax=tax,
            payload={
                "order_id": order.simulation_order_id,
                "symbol": order.symbol,
                "position_side": order.position_side,
                "position_effect": order.position_effect,
                "quantity": str(quantity),
                "price": str(fill_price),
                "slippage_cost": str(slippage_cost),
                **etf_evidence,
            },
        )
        await self._audit(
            session,
            actor="simulation-matcher",
            action="order_filled",
            target=fill.simulation_fill_id,
            payload={
                "order_id": order.simulation_order_id,
                "source_event_id": source_event_id,
                "status": order.status,
            },
        )
        return fill

    def _consume_released_reservation(
        self,
        account: SimulationAccountModel,
        released: Decimal,
        needed: Decimal,
    ) -> None:
        account.cash += released
        if account.cash < needed:
            raise SimulationRiskError(
                "fill_cash_shortfall",
                f"成交实际需求 {needed} 超过已预占及可用现金",
            )
        account.cash -= needed

    async def _roll_open_can_match(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        opening: SimulationOrderModel,
        event: SimulationBarEvent,
    ) -> bool:
        closes = [
            order
            for order in await self.repo.list_orders(
                session.simulation_session_id, decision_id=opening.decision_id, limit=None
            )
            if _futures_roll_pair(order, opening)
        ]
        if not closes:
            return True
        incomplete = [
            close
            for close in closes
            if close.status != "filled" or close.filled_quantity < close.quantity
        ]
        for close in incomplete:
            if close.status not in _ACTIVE_ORDER_STATUSES:
                await self._cancel_roll_open(session, account, opening, close, actor=event.actor)
                return False

        reason = "roll_waiting_for_close"
        if not incomplete:
            last_close_at = await self.repo.latest_fill_time(
                [close.simulation_order_id for close in closes]
            )
            if last_close_at is not None and event.bar.timestamp >= last_close_at:
                return True
            reason = "roll_observation_before_close"
        await self._audit(
            session,
            actor=event.actor,
            action="order_waiting",
            target=opening.simulation_order_id,
            payload={
                "reason": reason,
                "close_order_ids": [close.simulation_order_id for close in incomplete or closes],
                "source_event_id": event.source_event_id,
                "trade_date": event.business_date.isoformat(),
            },
        )
        return False

    async def _cancel_incomplete_roll(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        close: SimulationOrderModel,
        *,
        actor: str,
    ) -> None:
        if (
            session.config.get("schema_version") != "v2"
            or close.market != Market.FUTURE
            or close.position_effect != SimulationPositionEffect.CLOSE
        ):
            return
        for order in await self.repo.list_orders(
            session.simulation_session_id,
            decision_id=close.decision_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            limit=None,
            for_update=True,
        ):
            if _futures_roll_pair(close, order):
                await self._cancel_roll_open(session, account, order, close, actor=actor)

    async def _cancel_roll_open(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        opening: SimulationOrderModel,
        close: SimulationOrderModel,
        *,
        actor: str,
    ) -> None:
        await self._close_order(
            session,
            account,
            opening,
            status="cancelled",
            reason="roll_close_incomplete",
            actor=actor,
        )
        await self._audit(
            session,
            actor=actor,
            action="futures_roll_blocked",
            target=opening.simulation_order_id,
            payload={
                "close_order_id": close.simulation_order_id,
                "close_status": close.status,
                "close_quantity": str(close.quantity),
                "close_filled_quantity": str(close.filled_quantity),
            },
        )

    async def _close_order(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        order: SimulationOrderModel,
        *,
        status: str,
        reason: str,
        actor: str,
        market_event: SimulationBarEvent | None = None,
    ) -> None:
        if order.status not in _ACTIVE_ORDER_STATUSES:
            return
        position = await self.repo.get_position(
            account.simulation_account_id,
            order.symbol,
            order.position_side,
            for_update=True,
        )
        await self._release_residual_reservation(account, position, order)
        order.status = status
        if status == "rejected":
            order.reject_reason = reason
            order.reject_message = f"模拟撮合拒绝: {reason}"
        evidence: dict[str, object] = {"reason": reason}
        if session.config.get("forward_decisions") is True:
            day = market_event.business_date if market_event is not None else _clock_date(session)
            if day is not None:
                evidence["trade_date"] = day.isoformat()
            if market_event is not None:
                evidence["source_event_id"] = market_event.source_event_id
            order.rule_snapshot = {**order.rule_snapshot, "termination": evidence}
        order.updated_at = datetime.now(UTC)
        await self._audit(
            session,
            actor=actor,
            action=f"order_{status}",
            target=order.simulation_order_id,
            payload=evidence,
        )
        await self._cancel_incomplete_roll(session, account, order, actor=actor)

    async def _release_residual_reservation(
        self,
        account: SimulationAccountModel,
        position: SimulationPositionModel | None,
        order: SimulationOrderModel,
    ) -> None:
        if order.reserved_cash > 0:
            release = min(order.reserved_cash, account.frozen_cash)
            account.frozen_cash -= release
            account.cash += release
            order.reserved_cash -= release
        if order.reserved_quantity > 0 and position is not None:
            release_qty = min(order.reserved_quantity, position.frozen_quantity)
            position.frozen_quantity -= release_qty
            order.reserved_quantity -= release_qty
            position.available_quantity = min(
                position.total_quantity,
                position.available_quantity + release_qty,
            )

    async def _mark_to_market_and_settle(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        event: SimulationBarEvent,
        futures_rule: SimulationAssetRule | None,
        config: SimulationConfig,
    ) -> None:
        bar = event.bar
        if event.phase in {SimulationMarketPhase.OPEN, SimulationMarketPhase.CONTINUOUS} and (
            not event.tradable
        ):
            return
        mark_price = bar.open if event.phase is SimulationMarketPhase.OPEN else bar.close
        positions = await self.repo.list_positions(account.simulation_account_id, for_update=True)
        for position in positions:
            if position.symbol != bar.symbol.code:
                continue
            asset_rule = None
            if position.instrument_type == InstrumentType.FUTURES.value:
                asset_rule = futures_rule or resolve_simulation_rule(
                    key=position.asset_rule_key,
                    market=Market(position.market),
                    instrument_type=InstrumentType(position.instrument_type),
                    symbol=position.symbol,
                )
            if asset_rule is not None:
                if event.phase in {None, SimulationMarketPhase.SETTLEMENT}:
                    await self._settle_future(
                        session, account, position, event, asset_rule, actor=event.actor
                    )
                else:
                    position.last_price = mark_price
                    basis = position.last_settlement_price or position.average_price
                    direction = Decimal("1") if position.position_side == "long" else Decimal("-1")
                    position.unrealized_pnl = _money(
                        (mark_price - basis)
                        * position.total_quantity
                        * asset_rule.multiplier
                        * direction
                    )
            else:
                position.last_price = mark_price
                position.market_value = _money(position.total_quantity * mark_price)
                position.unrealized_pnl = _money(
                    (mark_price - position.average_price) * position.total_quantity
                )
                position.available_quantity = max(
                    _ZERO,
                    _matured_quantity(position, event.business_date) - position.frozen_quantity,
                )
                position.updated_at = datetime.now(UTC)
        if config.schema_version == "v2" and event.phase is SimulationMarketPhase.CLOSE:
            holding: dict[str, object] = {}
            if config.forward_decisions and bar.symbol.code in FIXED_ETF_SYMBOLS:
                quantity = sum(
                    (row.total_quantity for row in positions if row.symbol == bar.symbol.code),
                    _ZERO,
                )
                holding["position_quantity"] = str(quantity) if quantity else "0"
            await self._revalue_account(account)
            await self._ledger(
                session,
                account,
                event_type="market_close",
                reference_id=event.source_event_id,
                occurred_at=event.market_at,
                cash_delta=_ZERO,
                margin_delta=_ZERO,
                realized_pnl=_ZERO,
                commission=_ZERO,
                tax=_ZERO,
                payload={
                    "symbol": bar.symbol.code,
                    "trade_date": event.business_date.isoformat(),
                    "close": str(bar.close),
                    **_premium_evidence(event.as_dict(), bar.close),
                    **holding,
                },
            )

    async def _settle_future(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        position: SimulationPositionModel,
        event: SimulationBarEvent,
        asset_rule: SimulationAssetRule,
        *,
        actor: str,
    ) -> None:
        trade_date = event.business_date
        price = event.settlement_price or event.bar.close
        if position.last_settlement_date == trade_date:
            position.last_price = price
            return
        cash_before = account.cash
        margin_before = account.margin_used
        direction = (
            Decimal("1") if position.position_side == PositionSide.LONG.value else Decimal("-1")
        )
        settlement = (
            position.last_settlement_price
            if position.last_settlement_price > 0
            else position.average_price
        )
        pnl = _money(
            (price - settlement) * asset_rule.multiplier * position.total_quantity * direction
        )
        account.cash += pnl
        position.realized_pnl += pnl
        required_margin = _money(
            price * asset_rule.multiplier * position.total_quantity * asset_rule.margin_rate
        )
        delta = required_margin - position.margin_used
        if delta > 0:
            if account.cash < delta:
                session.status = SimulationSessionStatus.PAUSED.value
                session.paused_at = datetime.now(UTC)
                await self._audit(
                    session,
                    actor=actor,
                    action="margin_call",
                    target=position.symbol,
                    payload={
                        "required_delta": str(delta),
                        "available_cash": str(account.cash),
                    },
                )
                delta = max(_ZERO, account.cash)
            account.cash -= delta
            account.margin_used += delta
            position.margin_used += delta
        elif delta < 0:
            release = -delta
            account.margin_used -= release
            position.margin_used -= release
            account.cash += release
        position.last_settlement_price = price
        position.last_settlement_date = trade_date
        position.last_price = price
        position.market_value = _ZERO
        position.unrealized_pnl = _ZERO
        position.updated_at = datetime.now(UTC)
        await self._revalue_account(account)
        await self._ledger(
            session,
            account,
            event_type="daily_settlement",
            reference_id=position.symbol,
            occurred_at=event.market_at,
            cash_delta=account.cash - cash_before,
            margin_delta=account.margin_used - margin_before,
            realized_pnl=pnl,
            commission=_ZERO,
            tax=_ZERO,
            payload={
                "symbol": position.symbol,
                "position_side": position.position_side,
                "settlement_price": str(price),
                **({"trade_date": trade_date.isoformat()} if event.phase is not None else {}),
            },
        )

    async def _cancel_all_active(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        *,
        actor: str,
        reason: str,
    ) -> None:
        orders = await self.repo.list_orders(
            session.simulation_session_id,
            statuses=_ACTIVE_ORDER_STATUSES,
            limit=10000,
            for_update=True,
        )
        for order in orders:
            await self._close_order(
                session,
                account,
                order,
                status="cancelled",
                reason=reason,
                actor=actor,
            )

    async def _ledger(
        self,
        session: SimulationSessionModel,
        account: SimulationAccountModel,
        *,
        event_type: str,
        reference_id: str | None,
        occurred_at: datetime,
        cash_delta: Decimal,
        margin_delta: Decimal,
        realized_pnl: Decimal,
        commission: Decimal,
        tax: Decimal,
        payload: dict[str, object],
    ) -> SimulationLedgerModel:
        sequence = await self.repo.next_sequence(session)
        return await self.repo.add_ledger(
            ledger_id=new_simulation_id("L"),
            simulation_account_id=account.simulation_account_id,
            simulation_session_id=session.simulation_session_id,
            sequence=sequence,
            event_type=event_type,
            reference_id=reference_id,
            cash_delta=_money(cash_delta),
            margin_delta=_money(margin_delta),
            realized_pnl=_money(realized_pnl),
            commission=_money(commission),
            tax=_money(tax),
            cash_after=_money(account.cash),
            frozen_cash_after=_money(account.frozen_cash),
            margin_used_after=_money(account.margin_used),
            equity_after=_money(account.equity),
            payload=payload,
            occurred_at=occurred_at,
        )

    async def _audit(
        self,
        session: SimulationSessionModel,
        *,
        actor: str,
        action: str,
        target: str | None,
        payload: dict[str, object],
    ) -> None:
        sequence = await self.repo.next_sequence(session)
        body = {
            "mode": SIMULATION_MODE,
            "session_id": session.simulation_session_id,
            **payload,
        }
        await self.repo.append_audit(
            audit_id=new_simulation_id("X"),
            event_key=(f"{session.simulation_session_id}:{sequence}:{action}:{target or '-'}"),
            account_id=session.simulation_account_id,
            session_id=session.simulation_session_id,
            sequence=sequence,
            actor=actor,
            action=action,
            target=target,
            payload=body,
            checksum=stable_checksum(body),
        )

    async def _revalue_account(self, account: SimulationAccountModel) -> None:
        positions = await self.repo.list_positions(account.simulation_account_id)
        securities = sum(
            (
                item.market_value
                for item in positions
                if item.instrument_type != InstrumentType.FUTURES.value
            ),
            _ZERO,
        )
        account.margin_used = sum((item.margin_used for item in positions), _ZERO)
        futures_pnl = sum(
            (
                item.unrealized_pnl
                for item in positions
                if item.instrument_type == InstrumentType.FUTURES
            ),
            _ZERO,
        )
        account.equity = _money(
            account.cash + account.frozen_cash + account.margin_used + securities + futures_pnl
        )
        account.updated_at = datetime.now(UTC)

    async def _account(
        self, account_id: str, *, for_update: bool = False
    ) -> SimulationAccountModel:
        if not account_id.startswith("SIM-A-"):
            raise SimulationIsolationError("模拟接口只接受 SIM-A- 账户 ID")
        account = await self.repo.get_account(account_id, for_update=for_update)
        if account is None:
            raise SimulationNotFoundError("模拟账户不存在")
        if account.mode != SIMULATION_MODE:
            raise SimulationIsolationError("账户 mode 不是 simulation")
        return account

    async def _session(
        self, session_id: str, *, for_update: bool = False
    ) -> SimulationSessionModel:
        if not session_id.startswith("SIM-S-"):
            raise SimulationIsolationError("模拟接口只接受 SIM-S- 会话 ID")
        session = await self.repo.get_session(session_id, for_update=for_update)
        if session is None:
            raise SimulationNotFoundError("模拟会话不存在")
        if session.mode != SIMULATION_MODE:
            raise SimulationIsolationError("会话 mode 不是 simulation")
        return session

    @staticmethod
    def _require_active_account(account: SimulationAccountModel) -> None:
        if account.status != SimulationAccountStatus.ACTIVE.value:
            raise SimulationTransitionError("模拟账户已归档, 只允许查询")


def _etf_fee_breakdown(
    order_turnover: Decimal, total_fee: Decimal, exchange_fee_rate: Decimal | None
) -> dict[str, object]:
    if exchange_fee_rate is None:
        return {"status": "missing_exchange_fee_rate"}
    exchange_fee = (order_turnover * exchange_fee_rate).quantize(_FEE_CENT, rounding=ROUND_HALF_UP)
    return {
        "status": "configured_estimate",
        "order_turnover_cny": str(order_turnover),
        "exchange_fee_rate": str(exchange_fee_rate),
        "commission_to_date": str(total_fee),
        "exchange_fee_to_date": str(exchange_fee),
        "remaining_commission_to_date": str(total_fee - exchange_fee),
    }


def _premium_evidence(payload: dict[str, object], price: Decimal) -> dict[str, object]:
    iopv = payload.get("iopv")
    if iopv is None:
        return {"iopv_status": "missing"}
    reference = Decimal(str(iopv))
    premium = (price - reference) / reference
    return {
        "iopv_status": "observed",
        "iopv": str(iopv),
        "iopv_available_at": payload["iopv_available_at"],
        "premium_fraction": str(premium.quantize(_PREMIUM_QUANT, rounding=ROUND_HALF_UP)),
    }


def _evidence_time(payload: dict[str, object]) -> tuple[date, datetime]:
    try:
        day = date.fromisoformat(str(payload["business_date"]))
        decision_at = datetime.fromisoformat(str(payload["decision_at"]))
    except (KeyError, ValueError) as exc:
        raise SimulationIsolationError("研究决策工件缺少有效日期和时点") from exc
    if decision_at.tzinfo is None:
        raise SimulationIsolationError("研究决策工件时点必须带时区")
    return day, decision_at


def _research_weights(payload: dict[str, object]) -> dict[tuple[str, PositionSide], Decimal]:
    raw = payload.get("targets")
    if not isinstance(raw, list):
        raise SimulationIsolationError("风控后目标工件的 targets 必须为数组")
    weights: dict[tuple[str, PositionSide], Decimal] = {}
    try:
        for item in raw:
            key = (str(item["symbol"]), PositionSide(item["position_side"]))
            weight = Decimal(str(item["weight"]))
            if key in weights or not weight.is_finite():
                raise ValueError("目标重复或权重非有限")
            if (weight < 0 and key[1] is PositionSide.LONG) or (
                weight > 0 and key[1] is PositionSide.SHORT
            ):
                raise ValueError("持仓方向与目标权重不一致")
            weights[key] = abs(weight)
    except (KeyError, ValueError, TypeError, DecimalException) as exc:
        raise SimulationIsolationError("风控后目标工件缺少有效的标的、方向或权重") from exc
    return weights


def _futures_replay_price(reference: SimulationMarketEventModel) -> Decimal:
    field = (
        "settlement_price"
        if reference.payload["phase"] == SimulationMarketPhase.SETTLEMENT.value
        else "close"
    )
    return Decimal(str(reference.payload[field]))


def _futures_replay_targets(
    payload: dict[str, object], contracts: frozenset[object], trace_id: str
) -> tuple[SimulationTarget, ...]:
    rows = payload.get("instructions")
    if not isinstance(rows, list):
        raise SimulationIsolationError("期货调仓计划缺少正式指令数组")
    targets: list[tuple[bool, SimulationTarget]] = []
    keys: set[tuple[str, PositionSide]] = set()
    try:
        for item in rows:
            symbol = item["symbol"]
            action = ResearchFillAction(item["action"])
            side = (
                PositionSide.LONG
                if action in (ResearchFillAction.OPEN_LONG, ResearchFillAction.CLOSE_LONG)
                else PositionSide.SHORT
            )
            quantity = Decimal(str(item["target_quantity"]))
            if (
                not isinstance(symbol, str)
                or symbol not in contracts
                or (symbol, side) in keys
                or item["lot_size"] != 1
                or not quantity.is_finite()
                or quantity < 0
                or quantity != quantity.to_integral_value()
            ):
                raise ValueError("无效合约、重复方向或非整数手")
            keys.add((symbol, side))
            targets.append(
                (
                    action in (ResearchFillAction.OPEN_LONG, ResearchFillAction.OPEN_SHORT),
                    SimulationTarget(
                        symbol=symbol,
                        market=Market.FUTURE,
                        instrument_type=InstrumentType.FUTURES,
                        asset_rule_key="futures",
                        position_side=side,
                        target_quantity=quantity,
                        signal_trace_id=trace_id,
                        reason=FUTURES_REPLAY_EVIDENCE_KIND,
                    ),
                )
            )
    except (KeyError, ValueError, TypeError, DecimalException) as exc:
        raise SimulationIsolationError("冻结期货调仓指令缺少有效合约、方向或整数目标手数") from exc
    targets.sort(key=lambda entry: entry[0])
    return tuple(target for _, target in targets)


def _order_side(
    position_side: PositionSide,
    effect: SimulationPositionEffect,
) -> Side:
    if position_side is PositionSide.LONG:
        return Side.BUY if effect is SimulationPositionEffect.OPEN else Side.SELL
    return Side.SELL if effect is SimulationPositionEffect.OPEN else Side.BUY


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_QUANT)


def _clock_at(session: SimulationSessionModel) -> datetime | None:
    value = session.clock.get("current_at")
    if value is None:
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _clock_date(session: SimulationSessionModel) -> date | None:
    value = session.clock.get("trade_date")
    return date.fromisoformat(str(value)) if value is not None else None


def _deferred_proceeds(session: SimulationSessionModel, trade_date: date | None) -> Decimal:
    if trade_date is not None and session.clock.get("deferred_sale_date") == trade_date.isoformat():
        return Decimal(str(session.clock["deferred_sale_proceeds"]))
    return _ZERO


def _buying_cash(
    session: SimulationSessionModel, account: SimulationAccountModel, trade_date: date | None
) -> Decimal:
    return account.cash - _deferred_proceeds(session, trade_date)


def _futures_roll_pair(close: SimulationOrderModel, opening: SimulationOrderModel) -> bool:
    return (
        close.market == opening.market == Market.FUTURE
        and close.position_effect == SimulationPositionEffect.CLOSE
        and opening.position_effect == SimulationPositionEffect.OPEN
        and close.symbol != opening.symbol
        and _futures_product(close.symbol) == _futures_product(opening.symbol)
    )


def _futures_product(symbol: str) -> tuple[str, str]:
    contract, exchange = normalize_futures_symbol(symbol).split(".")
    return contract[:-4], exchange


def _futures_fee(
    daily: FuturesExecutionDaily,
    order: SimulationOrderModel,
    position: SimulationPositionModel | None,
    quantity: Decimal,
    price: Decimal,
) -> Decimal:
    notional_per_lot = price * daily.multiplier
    if order.position_effect == SimulationPositionEffect.OPEN.value:
        return _money(quantity * (notional_per_lot * daily.open_fee_rate + daily.open_fee_per_lot))
    if position is None:
        raise SimulationRiskError("missing_simulation_position", "平仓缺少模拟持仓")
    today = sum(
        (
            Decimal(str(row["quantity"]))
            for row in position.lots
            if row.get("available_on") == daily.trade_date.isoformat()
        ),
        _ZERO,
    )
    # 平仓消耗旧仓在先,剩余部分使用平今费率。
    old_close = min(quantity, position.total_quantity - today)
    today_close = quantity - old_close
    return _money(
        old_close * (notional_per_lot * daily.close_fee_rate + daily.close_fee_per_lot)
        + today_close
        * (notional_per_lot * daily.close_today_fee_rate + daily.close_today_fee_per_lot)
    )


def _position_multiplier(
    session: SimulationSessionModel,
    position: SimulationPositionModel,
) -> Decimal:
    if position.instrument_type != InstrumentType.FUTURES.value:
        return Decimal("1")
    multipliers = session.clock.get("futures_multipliers")
    if isinstance(multipliers, dict) and position.symbol in multipliers:
        return Decimal(str(multipliers[position.symbol]))
    rule = resolve_simulation_rule(
        key=position.asset_rule_key,
        market=Market(position.market),
        instrument_type=InstrumentType(position.instrument_type),
        symbol=position.symbol,
    )
    return rule.multiplier


def _reservation_slice(
    reserved: Decimal,
    fill_quantity: Decimal,
    remaining_before: Decimal,
) -> Decimal:
    if reserved <= 0 or remaining_before <= 0:
        return _ZERO
    if fill_quantity >= remaining_before:
        return reserved
    return _money(reserved * fill_quantity / remaining_before)


def _weighted_fill_price(
    *,
    old_average: Decimal | None,
    old_quantity: Decimal,
    fill_price: Decimal,
    fill_quantity: Decimal,
) -> Decimal:
    if old_average is None or old_quantity <= 0:
        return fill_price
    total = old_quantity + fill_quantity
    return _money((old_average * old_quantity + fill_price * fill_quantity) / total)


def _increase_position(
    position: SimulationPositionModel,
    quantity: Decimal,
    price: Decimal,
    *,
    available_on: date,
    as_of: date,
    track_lot: bool,
) -> None:
    old_total = position.total_quantity
    new_total = old_total + quantity
    position.average_price = (
        _money((position.average_price * old_total + price * quantity) / new_total)
        if new_total > 0
        else _ZERO
    )
    position.total_quantity = new_total
    if track_lot:
        position.lots = [
            *position.lots,
            {"quantity": str(quantity), "available_on": available_on.isoformat()},
        ]
        position.available_quantity = max(
            _ZERO,
            _matured_quantity(position, as_of) - position.frozen_quantity,
        )
    else:
        position.available_quantity = max(_ZERO, new_total - position.frozen_quantity)
    position.updated_at = datetime.now(UTC)


def _decrease_position(
    position: SimulationPositionModel,
    quantity: Decimal,
    *,
    as_of: date,
    track_lot: bool,
) -> None:
    if quantity > position.total_quantity:
        raise SimulationRiskError("position_underflow", "成交将导致模拟持仓小于 0")
    if track_lot:
        remaining = quantity
        lots: list[dict[str, object]] = []
        for lot in position.lots:
            lot_quantity = Decimal(str(lot["quantity"]))
            consumed = min(lot_quantity, remaining)
            lot_quantity -= consumed
            remaining -= consumed
            if lot_quantity > 0:
                lots.append(
                    {
                        "quantity": str(lot_quantity),
                        "available_on": str(lot["available_on"]),
                    }
                )
        if remaining > 0:
            raise SimulationRiskError("lot_underflow", "模拟持仓 lot 数量不足")
        position.lots = lots
    position.total_quantity -= quantity
    if position.total_quantity <= 0:
        position.total_quantity = _ZERO
        position.average_price = _ZERO
        position.available_quantity = _ZERO
        position.frozen_quantity = _ZERO
        position.lots = []
    else:
        available_base = (
            _matured_quantity(position, as_of) if track_lot else position.total_quantity
        )
        position.available_quantity = max(_ZERO, available_base - position.frozen_quantity)
    position.updated_at = datetime.now(UTC)


def _matured_quantity(position: SimulationPositionModel, on_date: date) -> Decimal:
    if position.instrument_type == InstrumentType.FUTURES.value:
        return position.total_quantity
    return sum(
        (
            Decimal(str(item["quantity"]))
            for item in position.lots
            if date.fromisoformat(str(item["available_on"])) <= on_date
        ),
        _ZERO,
    )


def _max_drawdown(equities: list[Decimal]) -> Decimal:
    high = _ZERO
    maximum = _ZERO
    for equity in equities:
        high = max(high, equity)
        if high > 0:
            maximum = max(maximum, (high - equity) / high)
    return _money(maximum)


def bar_from_payload(payload: dict[str, object]) -> Bar:
    """API/恢复层把持久化纯 JSON 恢复为强类型 Bar。"""

    return Bar(
        symbol=Symbol(code=str(payload["symbol"]), market=Market(str(payload["market"]))),
        period=BarPeriod(str(payload["period"])),
        timestamp=datetime.fromisoformat(str(payload["timestamp"])),
        open=Decimal(str(payload["open"])),
        high=Decimal(str(payload["high"])),
        low=Decimal(str(payload["low"])),
        close=Decimal(str(payload["close"])),
        volume=Decimal(str(payload["volume"])),
        amount=Decimal(str(payload["amount"])),
    )


__all__ = ["SimulationService", "bar_from_payload"]
