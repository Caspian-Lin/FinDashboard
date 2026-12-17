"""合成行情通过定向登记、证据包、正式研究入队和原价撮合。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.build_etf_execution_bundle import build_bundle
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finboard_backtest.research_run.contracts import manifest_from_json
from finboard_backtest.research_run.raw_execution import RAW_OPEN_POLICY_VERSION
from finboard_backtest.strategy_spec.registry import (
    FIXED_ETF_SYMBOLS,
    build_strategy_template,
    compile_registered_strategy_spec,
)
from finboard_data.cache import ParquetCache, make_symbol
from finboard_data.release_bundle import unpack_release_bundle
from finboard_data.releases import DatasetReleaseSpec, ResearchDatasetRelease
from finboard_mcp.tools.data_write import etf_sync
from finboard_mcp.tools.runs import queue_run
from finboard_persistence import (
    EtfMetadataRepository,
    ResearchDatasetReleaseRepository,
    ResearchDatasetReleaseService,
    ResearchStrategySpecRepository,
    TradeCalRepository,
)
from finboard_persistence.models import InstrumentModel, ResearchRunArtifactModel, ResearchRunModel
from finboard_shared.models import Bar
from finboard_shared.types import BarPeriod
from tests.integration.test_index_benchmark_chain import _build_worker
from tests.integration.test_report_export_mcp_e2e import _make_app

pytestmark = pytest.mark.asyncio
_START = date(2024, 1, 2)
_END = date(2024, 4, 4)
_HALT = date(2024, 2, 1)
_RECORD = date(2024, 2, 9)
_EX = date(2024, 2, 12)
_PAY = date(2024, 2, 13)
_SOURCE = "synthetic_637"
_RAW_ID = "fixture-etf-raw-637"


async def _publish_bars(
    session: AsyncSession, tmp_path: Path, sessions: list[date],
) -> ResearchDatasetRelease:
    cache = ParquetCache(tmp_path / "cache")
    for leg, code in enumerate(FIXED_ETF_SYMBOLS):
        symbol = make_symbol(code)
        bars = []
        for index, day in enumerate(sessions):
            price = (
                Decimal("1.5") * (leg + 1)
                + Decimal(index * leg + index % 4) / Decimal("1000")
                - (Decimal("0.01") if leg and day >= _EX else Decimal())
            )
            bars.append(Bar(
                symbol=symbol, period=BarPeriod.D1,
                timestamp=datetime.combine(day, datetime.min.time(), UTC),
                open=price, close=price, high=price, low=price,
                volume=Decimal("100000000"), amount=price * Decimal("100000000"),
                source=_SOURCE,
            ))
        await cache.write(symbol, BarPeriod.D1, "none", bars)
    await TradeCalRepository(session).upsert_trading_days(
        set(sessions), source=_SOURCE, exchanges=("SSE",),
    )
    return await ResearchDatasetReleaseService(
        session, cache_dir=tmp_path / "cache", release_root=tmp_path / "releases",
    ).publish(
        DatasetReleaseSpec(
            release_id=_RAW_ID, dataset_name="fixture_etf_raw", source=_SOURCE, version="v1",
            start_date=_START, end_date=_END, code_version="test", adjustment="none",
            required_capabilities=("etf:cross_border", "etf:commodity"),
        ),
        list(FIXED_ETF_SYMBOLS),
    )


def _evidence(sessions: list[date]) -> dict[str, Any]:
    nasdaq, gold = FIXED_ETF_SYMBOLS
    return {
        "schema_version": "etf_execution_evidence_v1",
        "source": _SOURCE, "calendar_reference": "synthetic calendar for #637",
        "sessions": [day.isoformat() for day in sessions],
        "action_coverage": dict.fromkeys(FIXED_ETF_SYMBOLS, "synthetic action register"),
        "daily_constraints": [
            {
                "symbol": symbol, "trade_date": day.isoformat(),
                "available_at": f"{day.isoformat()}T17:00:00+08:00",
                "evidence_url": "synthetic exchange notice",
                "limit_status": "reported", "up_limit": 4, "down_limit": 1,
                "suspension_events": ["S:09:30-10:30"] if (symbol, day) == (nasdaq, _HALT) else [],
                "adj_factor": 1.01 if symbol == gold and day >= _EX else 1,
            }
            for symbol in FIXED_ETF_SYMBOLS for day in sessions
        ],
        "corporate_actions": [{
            "symbol": gold, "available_at": f"{_PAY.isoformat()}T17:00:00+08:00",
            "evidence_url": "synthetic distribution notice",
            "announcement_date": "2024-02-07", "record_date": _RECORD.isoformat(),
            "ex_date": _EX.isoformat(), "pay_date": _PAY.isoformat(),
            "cash_per_share_pre_tax": 0.01,
            "listing_date": _PAY.isoformat(), "bonus_per_share": 0.01,
        }],
    }


async def test_fixed_etf_research_uses_frozen_raw_prices_and_approved_evidence(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = db_session.bind
    assert isinstance(engine, AsyncEngine)
    app = _make_app(engine)
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(tmp_path / "releases"))
    symbols = list(FIXED_ETF_SYMBOLS)
    preview = await etf_sync(app, catalog_symbols=symbols)
    assert preview.data is not None, preview.error
    assert all(item["needs_registration"] for item in preview.data["items"])
    assert list(await db_session.scalars(select(InstrumentModel).where(InstrumentModel.code.in_(symbols)))) == []
    registered = await etf_sync(app, catalog_symbols=symbols, dry_run=False)
    assert registered.data is not None, registered.error
    repeated = await etf_sync(app, catalog_symbols=symbols, dry_run=False)
    assert repeated.data is not None, repeated.error
    assert not any(item["needs_registration"] for item in repeated.data["items"])
    store = EtfMetadataRepository(db_session)
    nasdaq = await store.get(symbols[0])
    gold = await store.get(symbols[1])
    assert nasdaq is not None
    assert nasdaq.execution_profile == "cross_border_etf"
    assert gold is not None
    assert gold.execution_profile == "commodity_etf"

    sessions = [
        day for offset in range((_END - _START).days + 1)
        if (day := _START + timedelta(days=offset)).weekday() < 5
    ]
    raw = await _publish_bars(db_session, tmp_path, sessions)
    assert raw.source == _SOURCE
    assert raw.adjustment == "none"
    evidence_path = tmp_path / "evidence.json"
    output = tmp_path / "evidence.zip"
    raw_directory = tmp_path / "releases" / raw.release_id
    data = _evidence(sessions)
    valid_rows = data["corporate_actions"]
    data["corporate_actions"] = []
    evidence_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="etf_unexplained_adjustment"):
        build_bundle(raw_directory, evidence_path, output, code_version="test")
    data["corporate_actions"] = valid_rows
    evidence_path.write_text(json.dumps(data), encoding="utf-8")
    daily, actions = build_bundle(raw_directory, evidence_path, output, code_version="test")
    assert daily.row_count == 2 * len(sessions)
    assert actions.instrument(symbols[0]).row_count == 0
    assert actions.instrument(symbols[1]).row_count == 1
    bundle = unpack_release_bundle(output, tmp_path / "releases")
    assert {release.release_checksum for release in bundle.releases} == {
        daily.release_checksum, actions.release_checksum,
    }
    for release in (daily, actions):
        await ResearchDatasetReleaseRepository(db_session).publish(release)

    spec = build_strategy_template("fixed_etf", strategy_id="fixed-etf-test", dataset_release_ids=(_RAW_ID,))
    compiled = compile_registered_strategy_spec(spec)
    strategy_repo = ResearchStrategySpecRepository(db_session)
    await strategy_repo.create_draft(
        strategy_id=spec.strategy_id, schema_version=spec.schema_version, name=spec.name,
        strategy_kind=spec.strategy_kind, checksum=compiled.checksum, payload=spec.canonical_payload(),
    )
    await strategy_repo.publish(spec.strategy_id, 1, expected_version=1)
    await db_session.commit()

    source = {
        "idempotency_key": "fixed-etf-verified-raw-637",
        "strategy_id": spec.strategy_id, "strategy_version": 1,
        "dataset_release_ids": [_RAW_ID], "code_version": "fixture-etf-637",
        "initial_capital": "500000", "requested_by": "fixed-etf-test",
        "parameters": {
            "decision_schedule": {"kind": "monthly"},
            "execution_price_mode": "verified_raw",
            "raw_open_policy": {"version": RAW_OPEN_POLICY_VERSION},
            "execution_release_ids": {
                "raw_bars": _RAW_ID, "daily_constraints": daily.release_id,
                "corporate_actions": actions.release_id,
            },
        },
    }
    blocked = await queue_run(app, payload=source)
    assert blocked.error is not None
    assert "0.35" in blocked.error.message
    queued = await queue_run(app, payload={
        **source, "portfolio_config": {"max_risk_contribution": 1.0, "max_weight_per_sleeve": 0.5},
    })
    assert queued.data is not None, queued.error
    run_id = queued.data["run_id"]
    worker = _build_worker(engine, tmp_path)
    await worker._fill_concurrency()
    for _ in range(400):
        if not worker._inflight:
            break
        await asyncio.sleep(0.02)
    assert not worker._inflight
    row = (await db_session.scalars(select(ResearchRunModel).where(ResearchRunModel.run_id == run_id))).one()
    assert row.status == "completed", (row.error_code, row.error_summary)
    manifest = manifest_from_json(row.manifest)
    assert manifest.parameters["raw_execution_inputs"] == {
        "raw_bars": {"release_id": raw.release_id, "checksum": raw.release_checksum},
        "daily_constraints": {"release_id": daily.release_id, "checksum": daily.release_checksum},
        "corporate_actions": {"release_id": actions.release_id, "checksum": actions.release_checksum},
    }
    artifacts = list(await db_session.scalars(
        select(ResearchRunArtifactModel).where(ResearchRunArtifactModel.run_id == run_id)
    ))
    targets = [artifact for artifact in artifacts if artifact.stage == "targets_after_risk"]
    assert len(targets) == 3
    for artifact in targets:
        weights = cast(list[dict[str, Any]], artifact.payload["targets"])
        assert {target["symbol"]: target["weight"] for target in weights} == dict.fromkeys(symbols, 0.5)
    orders = [
        order for artifact in artifacts if artifact.stage == "orders"
        for order in cast(list[dict[str, Any]], artifact.payload["orders"])
    ]
    assert any("execution_suspended" in (order["reject_reason"] or "") for order in orders)
    fills = [
        fill for artifact in artifacts if artifact.stage == "fills"
        for fill in cast(list[dict[str, Any]], artifact.payload["fills"])
    ]
    assert {fill["symbol"] for fill in fills} == set(symbols)
    nasdaq_fill_days = {
        datetime.fromisoformat(fill["filled_at"]).date()
        for fill in fills if fill["symbol"] == symbols[0]
    }
    assert _HALT not in nasdaq_fill_days
    assert _HALT + timedelta(days=1) in nasdaq_fill_days
    for fill in fills:
        assert Decimal(fill["tax"]) == 0
        assert Decimal(fill["quantity"]) % 100 == 0
        assert Decimal(fill["price"]) % Decimal("0.001") == 0
        assert Decimal(fill["commission"]) >= 5
    assert row.result is not None
    curve = cast(list[dict[str, Any]], row.result["equity_curve"])
    pay = next(item for item in curve if item["trade_date"] == _PAY.isoformat())
    events = pay["corporate_action_events"]
    assert any("gross_cash_paid=" in event for event in events)
    assert any("shares_listed=" in event for event in events)
