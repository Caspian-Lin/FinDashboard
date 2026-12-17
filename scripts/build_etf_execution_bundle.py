"""冻结双 ETF 的日状态及公司行动证据,供研究数据包导入。"""

from __future__ import annotations

import argparse
import hashlib
import tempfile
from collections.abc import Sequence
from datetime import UTC, date, time
from pathlib import Path
from typing import Annotated, Literal

import polars as pl
import pyarrow.parquet as pq
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from scripts.build_market_execution_bundle import _ACTION_SCHEMA, freeze

from finboard_backtest.research_run.raw_execution import (
    ETF_EXECUTION_EVIDENCE_CONTRACT,
    supports_verified_raw_etf,
)
from finboard_backtest.strategy_spec.registry import FIXED_ETF_SYMBOLS
from finboard_data.release_bundle import export_release_bundle
from finboard_data.releases import (
    EQUITY_EXECUTION_DAILY_FIELDS,
    ReleaseDatasetKind,
    ResearchDatasetRelease,
    verify_dataset_release,
)
from finboard_shared.types import BarPeriod

_Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
_Positive = Annotated[FiniteFloat, Field(gt=0)]
_NonNegative = Annotated[FiniteFloat, Field(ge=0)]
_DAILY_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "source": pl.String,
    "available_at": pl.Datetime("us", "UTC"),
    "trade_date": pl.Date,
    "up_limit": pl.Float64,
    "down_limit": pl.Float64,
    "limit_status": pl.String,
    "suspension_events": pl.List(pl.String),
    "adj_factor": pl.Float64,
    "evidence_url": pl.String,
}


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionEvidence(EvidenceModel):
    symbol: str
    trade_date: date
    available_at: AwareDatetime
    evidence_url: _Reference
    limit_status: Literal["reported", "verified_no_limit", "unverified"]
    up_limit: _Positive | None = None
    down_limit: _Positive | None = None
    suspension_events: list[str]
    adj_factor: _Positive


class FundAction(EvidenceModel):
    symbol: str
    available_at: AwareDatetime
    evidence_url: _Reference
    announcement_date: date
    record_date: date
    ex_date: date
    pay_date: date | None = None
    listing_date: date | None = None
    cash_per_share_pre_tax: _NonNegative = 0
    bonus_per_share: _NonNegative = 0


class EvidenceInput(EvidenceModel):
    schema_version: Literal["etf_execution_evidence_v1"]
    source: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,31}$")]
    calendar_reference: _Reference
    sessions: list[date] = Field(min_length=1)
    action_coverage: dict[str, _Reference]
    daily_constraints: list[SessionEvidence]
    corporate_actions: list[FundAction]


def _valid_halt(event: str) -> bool:
    if event == "S:":
        return True
    if not event.startswith("S:"):
        return False
    starts, sep, ends = event[2:].partition("-")
    if not sep or len(starts) != 5 or len(ends) != 5:
        return False
    try:
        return time(9, 30) <= time.fromisoformat(starts) < time.fromisoformat(ends) <= time(15)
    except ValueError:
        return False


def _bars_days(raw_directory: Path, base: ResearchDatasetRelease, symbol: str) -> set[date]:
    item = base.instrument(symbol)
    if not supports_verified_raw_etf(item):
        raise ValueError(f"etf_raw_classification_invalid: {symbol}")
    table = pq.read_table(raw_directory / item.artifact_path, columns=["timestamp", "volume"])
    return {
        row["timestamp"].date() for row in table.to_pylist()
        if row["volume"] is not None and row["volume"] > 0
    }


def _normalise(
    evidence: EvidenceInput, raw_directory: Path, base: ResearchDatasetRelease,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    symbols = set(FIXED_ETF_SYMBOLS)
    sessions = set(evidence.sessions)
    if sorted(sessions) != evidence.sessions or any(
        not base.start_date <= day <= base.end_date for day in sessions
    ):
        raise ValueError("etf_session_calendar_invalid")
    if set(evidence.action_coverage) != symbols:
        raise ValueError("etf_action_coverage_missing")
    traded = {symbol: _bars_days(raw_directory, base, symbol) for symbol in sorted(symbols)}
    expected = {(symbol, day) for symbol in symbols for day in sessions}
    rows = {(row.symbol, row.trade_date): row for row in evidence.daily_constraints}
    if len(rows) != len(evidence.daily_constraints) or set(rows) != expected:
        raise ValueError("etf_daily_evidence_coverage_mismatch")
    if any(dates - sessions for dates in traded.values()):
        raise ValueError("etf_session_calendar_misses_raw_bars")

    for (symbol, day), row in rows.items():
        if any(not _valid_halt(event) for event in row.suspension_events) or (
            "S:" in row.suspension_events and row.suspension_events != ["S:"]
        ):
            raise ValueError(f"etf_suspension_invalid: {symbol} {day}")
        if (day in traded[symbol]) == ("S:" in row.suspension_events):
            raise ValueError(f"etf_suspension_bar_conflict: {symbol} {day}")
        if row.limit_status == "reported":
            if row.down_limit is None or row.up_limit is None or row.down_limit >= row.up_limit:
                raise ValueError(f"etf_limit_invalid: {symbol} {day}")
        elif row.down_limit is not None or row.up_limit is not None:
            raise ValueError(f"etf_limit_status_conflict: {symbol} {day}")

    actions = []
    seen: set[tuple[str, date, date]] = set()
    for event in evidence.corporate_actions:
        key = (event.symbol, event.record_date, event.ex_date)
        if (
            key in seen or event.symbol not in symbols or event.ex_date not in sessions
            or not event.announcement_date <= event.record_date < event.ex_date
            or (event.cash_per_share_pre_tax > 0 and (event.pay_date is None or event.pay_date < event.ex_date))
            or (event.bonus_per_share > 0 and (event.listing_date is None or event.listing_date < event.ex_date))
            or (event.cash_per_share_pre_tax == 0 and event.bonus_per_share == 0)
        ):
            raise ValueError(f"etf_action_invalid: {event.symbol} {event.ex_date}")
        seen.add(key)
        actions.append({
            **event.model_dump(), "source": evidence.source,
            "action_type": "cash_or_stock_distribution", "evidence_status": "verified",
            "capitalization_per_share": 0, "subscription_start": None,
            "subscription_end": None, "subscription_price": None, "rights_per_share": None,
        })

    action_days = {(symbol, ex_date) for symbol, _, ex_date in seen}
    for symbol in sorted(symbols):
        last_factor = None
        for day in evidence.sessions:
            factor = rows[(symbol, day)].adj_factor
            if last_factor is not None and factor != last_factor and (symbol, day) not in action_days:
                raise ValueError(f"etf_unexplained_adjustment: {symbol} {day}")
            last_factor = factor
    daily = pl.DataFrame(
        [{**row.model_dump(), "source": evidence.source} for row in rows.values()],
        schema=_DAILY_SCHEMA,
    ).sort("symbol", "trade_date")
    events = pl.DataFrame(
        actions, schema={**_ACTION_SCHEMA, "available_at": pl.Datetime("us", "UTC")},
    ).sort("symbol", "ex_date")
    return daily, events


def build_bundle(
    raw_directory: Path, evidence_path: Path, output: Path, *, code_version: str,
) -> Sequence[ResearchDatasetRelease]:
    if output.exists():
        raise FileExistsError(f"目标已经存在: {output}")
    base = verify_dataset_release(raw_directory)
    if (
        base.dataset_kind is not ReleaseDatasetKind.BARS or base.adjustment != "none"
        or base.period is not BarPeriod.D1
    ):
        raise ValueError("etf_unadjusted_daily_release_required")
    encoded = evidence_path.read_bytes()
    evidence = EvidenceInput.model_validate_json(encoded)
    daily, events = _normalise(evidence, raw_directory, base)
    input_checksum = hashlib.sha256(encoded).hexdigest()
    identity = hashlib.sha256(
        f"{ETF_EXECUTION_EVIDENCE_CONTRACT}/{base.release_checksum}/{input_checksum}/{code_version}".encode()
    ).hexdigest()[:20]
    report: dict[str, object] = {
        "evidence_contract": ETF_EXECUTION_EVIDENCE_CONTRACT,
        "raw_release_id": base.release_id,
        "raw_release_checksum": base.release_checksum,
        "input_sha256": input_checksum,
        "calendar_reference": evidence.calendar_reference,
        "session_count": len(evidence.sessions),
        "action_coverage": evidence.action_coverage,
        "unverified_limit_sessions": daily.filter(pl.col("limit_status") == "unverified").height,
    }
    published_at = max(
        base.published_at,
        *(row.available_at.astimezone(UTC) for row in evidence.daily_constraints),
        *(row.available_at.astimezone(UTC) for row in evidence.corporate_actions),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".etf-evidence-") as temporary:
        root = Path(temporary)
        daily_release = freeze(
            root, base, ReleaseDatasetKind.EQUITY_EXECUTION_DAILY,
            daily.select("symbol", "source", "available_at", *EQUITY_EXECUTION_DAILY_FIELDS, "evidence_url"),
            release_id=f"DR-etf-state-{identity}",
            known_limitations=("日线开盘价为撮合估计,集合竞价成交量没有核验。",),
            report=report, source=evidence.source, verified_scope=FIXED_ETF_SYMBOLS,
            code_version=code_version, published_at=published_at,
        )
        event_release = freeze(
            root, base, ReleaseDatasetKind.CORPORATE_ACTIONS, events,
            release_id=f"DR-etf-actions-{identity}",
            known_limitations=("事件完整性由提供者对指定期间明确声明,复权因子变动已交叉核对。",),
            report=report, source=evidence.source, verified_scope=FIXED_ETF_SYMBOLS,
            code_version=code_version, published_at=published_at,
        )
        releases = (daily_release, event_release)
        export_release_bundle(output, root, releases, [])
    return releases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-release", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--code-version", required=True)
    args = parser.parse_args()
    try:
        releases = build_bundle(args.raw_release, args.input, args.output, code_version=args.code_version)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    for release in releases:
        print(release.release_id, release.release_checksum)


if __name__ == "__main__":
    main()
