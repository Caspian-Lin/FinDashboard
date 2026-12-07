"""从交易日历和逐合约包到正式期货研究、结算和复现。"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from finboard_api.simulation_schemas import SimulationBarIn
from finboard_backtest.research_run.contracts import (
    FrozenArtifactRef,
    JsonValue,
    ResearchFillAction,
    ResearchRunManifest,
    ResearchRunStage,
    ResearchRunStatus,
    stable_checksum,
    to_json_value,
)
from finboard_backtest.research_run.futures_engine import FuturesResearchAdapter
from finboard_backtest.research_run.futures_policy import bind_futures_release
from finboard_backtest.research_run.runner import ResearchRunCoordinator
from finboard_backtest.research_run.store import InMemoryResearchRunStore
from finboard_backtest.strategy_spec import build_strategy_template
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.futures_replay import futures_replay_events
from finboard_data.release_bundle import unpack_release_bundle
from finboard_data.releases import FrozenReleaseProvider
from tests.futures_bundle_fixtures import (
    DAILY_SOURCE,
    END,
    INTRADAY_SOURCE,
    SAMPLE_DAY,
    START,
    read_jsonl,
    write_futures_fixture,
    write_jsonl,
)


def _extend_fixture(root: Path) -> tuple[Path, Path, Path, list[date]]:
    contracts, daily, calendar, _ = write_futures_fixture(root)
    start = date(2025, 1, 6)
    dates = [start + timedelta(days=index) for index in range(131)]
    trading = [day for day in dates if day.weekday() < 5]
    trade_set = set(trading)

    templates = {str(item["symbol"]): item for item in reversed(read_jsonl(daily))}
    entries = (
        ("IF2507.CFFEX", "IF2504.CFFEX", trading[80], 300, 1, 30),
        ("IF2507.CFFEX", "IF2507.CFFEX", date(2025, 7, 18), 350, 1, 30),
        ("AU2508.SHFE", "AU2508.SHFE", date(2025, 8, 15), 520, -1, 50),
    )
    metadata = []
    rows = []
    for template, code, expiry, initial, move, multiplier in entries:
        night = code.startswith("AU")
        metadata.append(
            {
                "symbol": code,
                "name": code,
                "list_date": "2024-09-02",
                "last_trade_date": expiry,
                "delivery_start_date": expiry,
                "available_at": "2024-08-30T16:00:00+08:00",
            }
        )
        previous = start - timedelta(days=3)
        for index, day in enumerate(trading):
            if day > expiry:
                break
            settled = initial + move * (index + 1)
            opened = settled - move * 2
            rows.append(
                {
                    **templates[template],
                    "symbol": code,
                    "trade_date": day,
                    "last_trade_date": expiry,
                    "delivery_start_date": expiry,
                    "session_open_at": (
                        f"{previous}T21:00:00+08:00" if night else f"{day}T09:30:00+08:00"
                    ),
                    "session_close_at": f"{day}T15:00:00+08:00",
                    "available_at": f"{day}T15:50:00+08:00",
                    "rules_available_at": (
                        f"{previous}T20:30:00+08:00" if night else f"{day}T08:00:00+08:00"
                    ),
                    "open": opened,
                    "close": settled + move,
                    "high": settled + 3,
                    "low": settled - 3,
                    "previous_settlement_price": settled - move,
                    "settlement_price": settled,
                    "amount": 1000 * multiplier * settled,
                    "volume": 1000,
                    "multiplier": multiplier,
                    "upper_limit": settled + 15,
                    "lower_limit": settled - 15,
                    "close_fee_per_lot": "2",
                }
            )
            previous = day
    write_jsonl(contracts, metadata)
    write_jsonl(daily, rows)
    write_jsonl(
        calendar,
        [
            {
                "exchange": exchange,
                "cal_date": day,
                "is_open": day in trade_set,
                "source": "fixture_cal",
            }
            for exchange in ("CFFEX", "SHFE")
            for day in dates
        ],
    )
    return contracts, daily, calendar, trading


@pytest.mark.asyncio
async def test_paired_release_drives_long_short_roll_and_replays(tmp_path: Path) -> None:
    contracts, daily, calendar, days = _extend_fixture(tmp_path)
    archive = tmp_path / "sample.zip"
    bundle = build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix="formal-futures-test",
        source=DAILY_SOURCE,
        start=days[0],
        end=days[-1],
    )
    root = tmp_path / "releases"
    root.mkdir()
    unpack_release_bundle(archive, root)
    bars, execution = bundle.releases

    def factory(release_id: str) -> FrozenReleaseProvider:
        return FrozenReleaseProvider(release_root=root, release_id=release_id)

    refs = tuple(
        FrozenArtifactRef(
            r.release_id,
            r.version,
            r.release_checksum,
            ("futures",),
        )
        for r in (bars, execution)
    )
    spec = build_strategy_template(
        "futures_tsmom",
        strategy_id="fixture-tsmom",
        dataset_release_ids=tuple(r.artifact_id for r in refs),
    )
    spec = spec.model_copy(
        update={
            "feature_graph": spec.feature_graph.model_copy(
                update={
                    "nodes": tuple(
                        node.model_copy(update={"window": 5}) if node.window else node
                        for node in spec.feature_graph.nodes
                    ),
                }
            ),
        }
    )
    params: dict[str, object] = {
        "decision_schedule": {"kind": "daily"},
        "research_window": {
            "warmup_start": days[0].isoformat(),
            "decision_start": days[65].isoformat(),
            "decision_end": days[-2].isoformat(),
            "valuation_end": days[-1].isoformat(),
        },
    }
    params["futures_execution"] = bind_futures_release(spec, bundle.releases, bars, params)
    manifest = ResearchRunManifest(
        "RR-fixture-futures",
        "fixture-futures",
        spec,
        stable_checksum(spec.canonical_payload()),
        refs,
        strategy_version=1,
        parameters=cast("dict[str, JsonValue]", to_json_value(params)),
        requested_by="test",
        code_version="fixture",
        initial_capital=Decimal("500000"),
    )
    adapter = FuturesResearchAdapter(factory)
    decisions = [item async for item in adapter.decisions(manifest)]
    first = decisions[0]
    assert {fill.action for fill in first.fills} == {
        ResearchFillAction.OPEN_LONG,
        ResearchFillAction.OPEN_SHORT,
    }
    assert all(fill.trading_date == days[66] for fill in first.fills)
    assert any(fill.filled_at.date() == days[65] for fill in first.fills)
    assert all(fill.filled_at > first.decision_at for fill in first.fills)
    mark = {item.symbol: item.market_price for item in first.positions}
    expected = sum(
        (mark[fill.symbol] - fill.price)
        * fill.quantity
        * (fill.contract_multiplier or 0)
        * (1 if fill.action is ResearchFillAction.OPEN_LONG else -1)
        - fill.commission
        for fill in first.fills
    )
    assert first.ledger.equity == Decimal("500000") + expected
    assert first.ledger.equity == first.ledger.cash
    assert first.ledger.margin_used > 0
    roll = next(
        d for d in decisions if any(f.action is ResearchFillAction.CLOSE_LONG for f in d.fills)
    )
    assert [(item.action, item.symbol) for item in roll.fills] == [
        (ResearchFillAction.CLOSE_LONG, "IF2504.CFFEX"),
        (ResearchFillAction.OPEN_LONG, "IF2507.CFFEX"),
    ]

    store = InMemoryResearchRunStore()
    coordinator = ResearchRunCoordinator(store)
    result = await coordinator.execute(manifest, FuturesResearchAdapter(factory))
    assert result.status is ResearchRunStatus.COMPLETED, result.error_summary
    assert result.result is not None
    assert result.result.equity_curve[-1].trade_date == days[-1]
    assert result.result.fill_count >= 4
    assert any(
        item.stage is ResearchRunStage.FILLS for item in await store.list_artifacts(manifest.run_id)
    )
    replay = await coordinator.replay(
        source_run_id=manifest.run_id,
        new_run_id="RR-fixture-futures-replay",
        idempotency_key="fixture-futures-replay",
        requested_by="test",
        adapter=FuturesResearchAdapter(factory),
    )
    assert replay.status is ResearchRunStatus.COMPLETED, replay.error_summary
    assert replay.result_checksum == result.result_checksum

    mismatch = replace(manifest, parameters={**manifest.parameters, "futures_execution": {}})
    with pytest.raises(ValueError, match="冻结绑定不一致"):
        adapter.validate_manifest(mismatch)


@pytest.mark.asyncio
async def test_futures_replay_uses_only_minute_capacity_and_official_settlement(
    tmp_path: Path,
) -> None:
    contracts, daily, calendar, intraday = write_futures_fixture(tmp_path)
    archive = tmp_path / "replay.zip"
    build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix="fixture-replay",
        source=DAILY_SOURCE,
        start=START,
        end=END,
        intraday_file=intraday,
        intraday_source=INTRADAY_SOURCE,
    )
    root = tmp_path / "releases"
    root.mkdir()
    unpack_release_bundle(archive, root)
    rows, dropped = await futures_replay_events(
        FrozenReleaseProvider(release_root=root, release_id="fixture-replay-execution"),
        FrozenReleaseProvider(release_root=root, release_id="fixture-replay-intraday"),
        ["IF2507.CFFEX", "AU2508.SHFE"],
        SAMPLE_DAY,
        SAMPLE_DAY,
    )
    assert dropped == 2
    events = [SimulationBarIn.model_validate(value).to_domain() for value in rows]
    assert [str(event.phase) for event in events] == [
        "continuous",
        "close",
        "close",
        "settlement",
        "settlement",
    ]
    first = events[0]
    assert first.business_date == SAMPLE_DAY
    assert first.bar.timestamp.date() < SAMPLE_DAY
    assert first.observable_volume == Decimal("1")
    assert first.bar.open == first.bar.close
    assert all(event.settlement_price == event.bar.close for event in events[-2:])
