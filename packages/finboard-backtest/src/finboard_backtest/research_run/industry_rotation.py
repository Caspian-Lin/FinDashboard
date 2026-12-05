"""Frozen A-share industry trend, quarterly EPS and exposure comparison."""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from itertools import groupby
from math import ceil, isfinite
from statistics import fmean, median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finboard_backtest.research_run.config_overrides import merge_risk_exit_policy
from finboard_backtest.research_run.contracts import (
    FeatureValue,
    NormalizedSignal,
    UniverseCandidate,
)
from finboard_backtest.research_run.raw_execution import VerifiedExecutionMarket, raw_open_policy
from finboard_backtest.strategy_spec.contracts import (
    AllocationMethod,
    ExecutionTiming,
    ResearchStrategySpec,
    RiskExitType,
)
from finboard_data.index_returns import DAILY_CLOSE_TOTAL_RETURN
from finboard_data.quarterly_eps import quarterly_eps_acceleration
from finboard_data.releases import (
    FrozenReleaseProvider,
    ReleaseCapabilityError,
    ReleaseDatasetKind,
    ResearchDatasetRelease,
)
from finboard_shared.models import Symbol
from finboard_shared.types import InstrumentType, Market

WIDE_BENCHMARK = "H00300.CSI"
SMALL_CAP_BENCHMARK = "H00852.CSI"
STOCK_SLOTS = 12
SLOT_WEIGHT = 0.075
INDUSTRY_LIMIT = 0.25
WIDE_LOOKBACK = 200
SECTOR_LOOKBACK = 61
ROTATION_DECISION_TIME = time(10, tzinfo=UTC)
_COVERAGE = 0.85
_MIN_MEDIAN_AMOUNT = 30_000_000
_REQUIRED_RELEASES = {
    ReleaseDatasetKind.DAILY_METRICS: {"circulating_market_cap"},
    ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS: {"taxonomy", "level1_code", "effective_from", "effective_to"},
    ReleaseDatasetKind.INCOME_STATEMENTS: {
        "report_period", "announcement_date", "report_type", "update_flag", "basic_eps",
    },
}


class IndustryRotationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: Literal["industry_trend_v1"]
    variant: Literal["A", "B", "C"]
    taxonomy: Literal["SW2014", "SW2021"]
    industry_benchmarks: dict[str, str] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_benchmarks(self) -> IndustryRotationSpec:
        codes = self.industry_benchmarks.values()
        if (
            any(not industry.strip() or not code.strip() for industry, code in self.industry_benchmarks.items())
            or len(set(codes)) != len(codes)
            or {WIDE_BENCHMARK, SMALL_CAP_BENCHMARK}.intersection(codes)
        ):
            raise ValueError("industry_rotation_benchmark_codes_invalid")
        return self


def industry_rotation(parameters: Mapping[str, object]) -> IndustryRotationSpec | None:
    if "industry_rotation" not in parameters:
        return None
    return IndustryRotationSpec.model_validate(parameters["industry_rotation"])


def validate_rotation_strategy(
    spec: ResearchStrategySpec, parameters: Mapping[str, object], *,
    portfolio_overrides: Mapping[str, object], risk_overrides: Mapping[str, object],
) -> None:
    if raw_open_policy(parameters) is None or spec.execution_model.timing is not ExecutionTiming.NEXT_OPEN:
        raise ValueError("industry_rotation_requires_raw_open_retry")
    policy, universe = spec.portfolio_policy, spec.universe
    if (
        spec.strategy_kind != "multi_factor"
        or policy.allocation_method is not AllocationMethod.EQUAL_WEIGHT
        or policy.max_positions != STOCK_SLOTS
        or policy.target_gross_exposure != 0.9
        or universe.ranking is not None
        or not universe.exclude_st or not universe.exclude_delisted
        or "rank_buffer" in portfolio_overrides
    ):
        raise ValueError("industry_rotation_incompatible_strategy_spec")
    if any(
        rule.enabled and rule.rule_type is RiskExitType.PORTFOLIO_DRAWDOWN_DERISK
        for rule in merge_risk_exit_policy(spec.risk_exit_policy, risk_overrides).rules
    ):
        raise ValueError("industry_rotation_requires_drawdown_derisk_disabled")


def rotation_release_inputs(
    policy: IndustryRotationSpec, primary: ResearchDatasetRelease,
    releases: Sequence[ResearchDatasetRelease],
) -> dict[ReleaseDatasetKind, ResearchDatasetRelease]:
    for code in (WIDE_BENCHMARK, SMALL_CAP_BENCHMARK, *policy.industry_benchmarks.values()):
        try:
            instrument = primary.instrument(code)
        except ReleaseCapabilityError as exc:
            raise ValueError(f"industry_rotation_benchmark_unbound: {code}") from exc
        if instrument.index_return_basis != DAILY_CLOSE_TOTAL_RETURN or instrument.market is not Market.A_SHARE:
            raise ValueError(f"industry_rotation_requires_total_return_index: {code}")
    result = {}
    for kind, columns in _REQUIRED_RELEASES.items():
        matched = [release for release in releases if release.dataset_kind is kind]
        if len(matched) != 1 or not columns <= set(matched[0].fields):
            raise ValueError(f"industry_rotation_requires_release: {kind.value}")
        result[kind] = matched[0]
    return result


async def require_rotation_benchmark_history(
    policy: IndustryRotationSpec, provider: FrozenReleaseProvider,
    calendar: Sequence[date], decisions: Sequence[date], *, valuation_start: date | None,
) -> None:
    offsets = [bisect_left(calendar, day) for day in decisions]
    if not offsets or offsets[0] < WIDE_LOOKBACK - 1:
        raise ValueError("industry_rotation_preheat_missing")
    closing_cutoff = datetime.combine(calendar[-1], ROTATION_DECISION_TIME)
    valuation_offset = bisect_left(calendar, valuation_start) if valuation_start is not None else 0
    start = min(valuation_offset, offsets[0] - WIDE_LOOKBACK + 1)
    broad_days = set(calendar[start:])
    sector_days = {day for offset in offsets for day in calendar[offset - SECTOR_LOOKBACK + 1:offset + 1]}
    for required, codes in (
        (broad_days, (WIDE_BENCHMARK, SMALL_CAP_BENCHMARK)),
        (sector_days, tuple(policy.industry_benchmarks.values())),
    ):
        for code in codes:
            points = await provider.fetch_point_in_time_prices(
                Symbol(code=code, market=Market.A_SHARE), provider.release.period, min(required), max(required),
                decision_at=closing_cutoff, adjust=provider.release.adjustment,
            )
            valid_days = {point.timestamp.date() for point in points
                          if isfinite(float(point.close)) and point.close > 0}
            if missing := required - valid_days:
                raise ValueError(f"industry_rotation_benchmark_gap: {code} {min(missing)}")


@dataclass(frozen=True, slots=True)
class IndustryRotationDecision:
    candidates: tuple[UniverseCandidate, ...]
    features: tuple[FeatureValue, ...]
    signals: tuple[NormalizedSignal, ...]
    industry_by_symbol: dict[str, str]
    position_scores: dict[str, float]
    gross_target: float


def _percentiles(values: Mapping[str, float]) -> dict[str, float]:
    result = {}
    before = 0
    for _, group in groupby(sorted(values, key=values.__getitem__), key=values.__getitem__):
        symbols = tuple(group)
        rank = (before + (len(symbols) + 1) / 2) / len(values)
        result.update(dict.fromkeys(symbols, rank))
        before += len(symbols)
    return result


def pick_industry_rotation(
    variant: Literal["A", "B", "C"], industries: Mapping[str, str],
    price_strength: Mapping[str, float], eps: Mapping[str, float],
    industry_strength: Mapping[str, float], *, weak_market: bool,
) -> tuple[dict[str, float], dict[str, float], float]:
    groups: dict[str, list[str]] = defaultdict(list)
    for symbol in price_strength.keys() & eps.keys():
        groups[industries[symbol]].append(symbol)
    strongest = set(sorted(
        industry_strength, key=lambda industry: (-industry_strength[industry], industry),
    )[:ceil(len(industry_strength) / 3)])
    scores = {}
    for industry in sorted(strongest):
        prices = _percentiles({code: price_strength[code] for code in groups.get(industry, ())})
        earnings = _percentiles({code: eps[code] for code in prices})
        scores.update({
            code: price_rank if variant == "A" else (price_rank + earnings[code]) / 2
            for code, price_rank in prices.items()
        })
    selected = {}
    group_slots: dict[str, int] = defaultdict(int)
    for code in sorted(scores, key=lambda code: (-scores[code], code)):
        group = industries[code]
        if (group_slots[group] + 1) * SLOT_WEIGHT > INDUSTRY_LIMIT:
            continue
        selected[code] = scores[code]
        group_slots[group] += 1
        if len(selected) == STOCK_SLOTS:
            break
    gross = len(selected) * SLOT_WEIGHT
    if variant == "C" and weak_market:
        gross *= 0.4 / 0.9
    return scores, selected, gross


async def load_industry_rotation(
    policy: IndustryRotationSpec, *,
    candidates: tuple[UniverseCandidate, ...], signalable: frozenset[str],
    primary: FrozenReleaseProvider, others: Sequence[FrozenReleaseProvider],
    execution_market: VerifiedExecutionMarket, calendar: Sequence[date],
    decision_at: datetime,
) -> IndustryRotationDecision:
    day = decision_at.date()
    offset = bisect_left(calendar, day)
    if offset < WIDE_LOOKBACK - 1 or offset == len(calendar) or calendar[offset] != day:
        raise ValueError(f"industry_rotation_preheat_missing: {day}")
    start = calendar[offset - 60]
    sources = rotation_release_inputs(policy, primary.release, [provider.release for provider in others])
    providers = {provider.release.release_id: provider for provider in others}
    metrics, industry, income = (
        providers[sources[kind].release_id] for kind in (
            ReleaseDatasetKind.DAILY_METRICS, ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS,
            ReleaseDatasetKind.INCOME_STATEMENTS,
        )
    )
    members = {provider.release.release_id: {item.code for item in provider.release.instruments if item.ready}
               for provider in (metrics, industry, income)}
    instruments = {
        item.code: item for item in primary.release.instruments
        if item.instrument_type is InstrumentType.STOCK and item.market is Market.A_SHARE
        and item.code.endswith((".SH", ".SZ"))
        and item.list_date is not None and item.list_date <= day
        and (item.delist_date is None or day < item.delist_date)
    }
    semaphore = asyncio.Semaphore(12)

    async def cap(code: str) -> tuple[str, float | None]:
        async with semaphore:
            if code not in members[metrics.release.release_id]:
                return code, None
            records = await metrics.fetch_daily_metrics(
                Symbol(code=code, market=Market.A_SHARE), start=day, end=day, decision_at=decision_at,
            )
            values = {row.circulating_market_cap for row in records}
            if len(values) != 1 or (value := next(iter(values))) is None or value <= 0:
                return code, None
            return code, float(value)

    float_caps = {code: value for code, value in await asyncio.gather(*(cap(code) for code in instruments))
                  if value is not None and isfinite(value)}
    cap_ranks = _percentiles(float_caps)
    reasons = {
        row.symbol: "industry_rotation_decision_price_missing" for row in candidates
        if row.included and row.symbol not in signalable
    }
    sectors = {}
    amounts = {}
    earnings = {}
    stock_returns = {}
    market_eligible = []
    for code in sorted(signalable):
        item = instruments.get(code)
        if item is None or item.list_date is None or item.list_date > calendar[offset - 119]:
            reasons[code] = "industry_rotation_listing_history"
        elif code not in cap_ranks:
            reasons[code] = "industry_rotation_float_cap_missing"
        elif not 0.2 <= cap_ranks[code] <= 0.7:
            reasons[code] = "industry_rotation_float_cap_percentile"
        else:
            market_eligible.append(code)

    stress_lookback = calendar[offset - 19:offset + 1]
    return_days = calendar[offset - SECTOR_LOOKBACK + 1:offset + 1]

    async def observations(code: str) -> None:
        async with semaphore:
            symbol = Symbol(code=code, market=Market.A_SHARE)
            bars = await primary.fetch_bars_columns(
                symbol, primary.release.period, stress_lookback[0], day,
                decision_at=decision_at, adjust=primary.release.adjustment,
            )
            if bars["date"].to_pylist() != list(stress_lookback):
                reasons[code] = "industry_rotation_amount_history_missing"
                return
            amount = median(float(value) * 1_000 for value in bars["amount"].to_pylist())
            amounts[code] = amount
            if not isfinite(amount) or amount < _MIN_MEDIAN_AMOUNT:
                reasons[code] = "industry_rotation_median_amount_below_minimum"
                return
            if code not in members[industry.release.release_id]:
                reasons[code] = "industry_rotation_membership_missing"
                return
            assignments = {
                row.level1_code for row in await industry.fetch_industry_memberships(
                    symbol, business_date=day, decision_at=decision_at,
                ) if row.taxonomy == policy.taxonomy
            }
            if len(assignments) != 1:
                reasons[code] = ("industry_rotation_membership_ambiguous" if assignments
                                 else "industry_rotation_membership_missing")
                return
            sector = next(iter(assignments))
            if sector not in policy.industry_benchmarks:
                raise ValueError(f"industry_rotation_benchmark_unbound: {sector}")
            sectors[code] = sector
            if code not in members[income.release.release_id]:
                reasons[code] = "quarterly_eps_release_missing_symbol"
                return
            reports = await income.fetch_income_statements(symbol, decision_at=decision_at)
            try:
                changes = await asyncio.to_thread(execution_market.share_change_dates, code, day)
                value = quarterly_eps_acceleration(reports, decision_at=decision_at, share_change_dates=changes)
                if value.value is None:
                    reasons[code] = value.reason or "quarterly_eps_missing"
                    return
                earnings[code] = float(value.value)
                stock_returns[code] = await asyncio.to_thread(execution_market.total_return, code, return_days)
            except ValueError as exc:
                reasons[code] = str(exc).split(":", 1)[0]

    await asyncio.gather(*(observations(code) for code in market_eligible))
    if not sectors or len(earnings) / len(sectors) < _COVERAGE:
        coverage: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for code, sector in sectors.items():
            coverage[sector][0] += 1
            coverage[sector][1] += code in earnings
        raise ValueError(f"industry_rotation_eps_coverage_below_minimum: {day} {dict(sorted(coverage.items()))}")

    async def benchmark(code: str, required: Sequence[date]) -> tuple[float, ...]:
        points = await primary.fetch_point_in_time_prices(
            Symbol(code=code, market=Market.A_SHARE), primary.release.period, required[0], day,
            decision_at=decision_at, adjust=primary.release.adjustment,
        )
        if [point.timestamp.date() for point in points] != list(required):
            raise ValueError(f"industry_rotation_benchmark_gap: {code} {day}")
        values = tuple(float(point.close) for point in points)
        if any(value <= 0 or not isfinite(value) for value in values):
            raise ValueError(f"industry_rotation_benchmark_invalid_close: {code} {day}")
        return values

    full_days = calendar[offset - WIDE_LOOKBACK + 1:offset + 1]
    wide = await benchmark(WIDE_BENCHMARK, full_days)
    wide_return = wide[-1] / wide[-SECTOR_LOOKBACK] - 1
    relative_industries = {}
    for sector in sorted(set(sectors.values())):
        group = await benchmark(policy.industry_benchmarks[sector], return_days)
        relative_industries[sector] = group[-1] / group[0] - 1 - wide_return
    relative_stocks = {
        code: value - (relative_industries[sectors[code]] + wide_return)
        for code, value in stock_returns.items()
    }
    scores, winners, gross = pick_industry_rotation(
        policy.variant, sectors, relative_stocks, earnings, relative_industries,
        weak_market=wide[-1] < fmean(wide),
    )
    if not winners:
        raise ValueError(f"industry_rotation_no_ranked_symbols: {start} {day}")
    candidates = tuple(replace(
        row, included=row.included and row.symbol not in reasons,
        reasons=(*row.reasons, *([reasons[row.symbol]] if row.symbol in reasons else []),
                 *([f"{policy.taxonomy}={sectors[row.symbol]}"] if row.symbol in sectors else [])),
    ) for row in candidates)
    features = tuple(
        FeatureValue(code, name, value, artifact_ids, decision_at)
        for name, values, artifact_ids in (
            ("circulating_market_cap_percentile", cap_ranks, (metrics.release.release_id,)),
            ("median_turnover_20d", amounts, (primary.release.release_id,)),
            ("quarterly_eps_acceleration", earnings, (income.release.release_id,)),
            ("relative_stock_return_60d", relative_stocks, (primary.release.release_id, industry.release.release_id)),
            ("industry_relative_score", scores,
             (primary.release.release_id, industry.release.release_id, income.release.release_id)),
        )
        for code, value in sorted(values.items()) if isfinite(value)
    )
    signals = tuple(
        NormalizedSignal(code, score, "buy", "industry_trend_v1", rationale=f"{policy.taxonomy} {sectors[code]}")
        for code, score in winners.items()
    )
    return IndustryRotationDecision(candidates, features, signals, sectors, winners, gross)
