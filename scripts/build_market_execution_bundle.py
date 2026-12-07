"""从已缓存的原始资料冻结日频执行约束和公司行动,并扩展本机 Full 包。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zipfile import ZIP_STORED, ZipFile

import polars as pl
import pyarrow.parquet as pq

from finboard_data.release_bundle import export_release_bundle, unpack_release_bundle
from finboard_data.releases import (
    CORPORATE_ACTION_FIELDS,
    EQUITY_EXECUTION_DAILY_FIELDS,
    DatasetQualityStatus,
    ReleaseDatasetKind,
    ReleasedInstrument,
    ResearchDatasetRelease,
    _build_capabilities,
    _release_checksum,
    _sha256_file,
    _write_manifest,
    verify_dataset_release,
)
from finboard_shared.types import InstrumentType

_KEY = ["symbol", "trade_date"]
_NUMBER_FIELDS = (
    "cash_per_share_pre_tax",
    "bonus_per_share",
    "capitalization_per_share",
    "subscription_price",
    "rights_per_share",
)
_DATE_FIELDS = (
    "announcement_date",
    "record_date",
    "ex_date",
    "pay_date",
    "listing_date",
    "subscription_start",
    "subscription_end",
)
_ACTION_SCHEMA = {
    "symbol": pl.String,
    "source": pl.String,
    **dict.fromkeys(("action_type", "evidence_status", "evidence_url"), pl.String),
    **dict.fromkeys(_DATE_FIELDS, pl.Date),
    **dict.fromkeys(_NUMBER_FIELDS, pl.Float64),
}


def _cached(cache: Path, endpoint: str, dates: list[date], symbols: list[str]) -> pl.LazyFrame:
    paths = [cache / endpoint / f"{day:%Y%m%d}.parquet" for day in dates]
    return (
        pl.scan_parquet(paths)
        .filter(pl.col("ts_code").is_in(symbols))
        .rename({"ts_code": "symbol"})
    )


def _day(expr: str) -> pl.Expr:
    return pl.col(expr).str.strptime(pl.Date, "%Y%m%d", strict=False)


def daily_constraints(cache: Path, dates: list[date], symbols: list[str]) -> pl.DataFrame:
    raw = _cached(cache, "daily", dates, symbols).select(*_KEY, "high", "low")
    limits = _cached(cache, "stk_limit", dates, symbols).select(*_KEY, "up_limit", "down_limit")
    factors = _cached(cache, "adj_factor", dates, symbols).select(*_KEY, "adj_factor")
    suspensions = (
        _cached(cache, "suspend_d", dates, symbols)
        .group_by(_KEY)
        .agg(
            pl.concat_str("suspend_type", pl.col("suspend_timing").fill_null(""), separator=":")
            .unique()
            .sort()
            .alias("suspension_events")
        )
    )
    valid_limit = (
        pl.col("up_limit").is_finite()
        & pl.col("down_limit").is_finite()
        & (pl.col("up_limit") >= pl.col("down_limit"))
        & (pl.col("down_limit") > 0)
    )
    status = (
        pl.when(~valid_limit.fill_null(False))
        .then(pl.lit("missing_or_invalid"))
        .when((pl.col("up_limit") >= 9999) | (pl.col("down_limit") <= 0.01))
        .then(pl.lit("possible_no_limit_sentinel"))
        .when(
            (pl.col("high") > pl.col("up_limit") + 0.00001)
            | (pl.col("low") < pl.col("down_limit") - 0.00001)
        )
        .then(pl.lit("outside_reported_limits"))
        .otherwise(pl.lit("reported"))
    )
    return (
        raw.join(suspensions, on=_KEY, how="full", coalesce=True, validate="1:1")
        .join(limits, on=_KEY, how="left", validate="1:1")
        .join(factors, on=_KEY, how="left", validate="1:1")
        .with_columns(status.alias("limit_status"), _day("trade_date").alias("trade_date"))
        .with_columns(
            pl.when(pl.col("limit_status") == "reported")
            .then(pl.col("up_limit"))
            .alias("up_limit"),
            pl.when(pl.col("limit_status") == "reported")
            .then(pl.col("down_limit"))
            .alias("down_limit"),
            pl.when(pl.col("adj_factor").is_finite() & (pl.col("adj_factor") > 0))
            .then(pl.col("adj_factor"))
            .alias("adj_factor"),
            pl.col("trade_date")
            .cast(pl.Datetime("us", "UTC"))
            .dt.offset_by("9h")
            .alias("available_at"),
            pl.lit("tushare").alias("source"),
        )
        .select("symbol", "source", "available_at", *EQUITY_EXECUTION_DAILY_FIELDS)
        .sort(_KEY)
        .collect()
    )


def rights_rows(east_path: Path, sina_path: Path, check: dict[str, Any]) -> list[dict[str, Any]]:
    east = json.loads(east_path.read_bytes())
    sina = json.loads(sina_path.read_bytes())
    evidence = {
        (case["symbol"], case["factor_change_date"]): case["official_exchange_source"]
        for case in check["cases"]
        if case.get("official_exchange_source")
    }
    evidence["600919.SH", "2020-12-17"] = (
        "https://www.sse.com.cn/assortment/stock/list/info/company/index.shtml?COMPANY_CODE=600919"
    )
    evidence["002142.SZ", "2021-12-02"] = (
        "https://static.cninfo.com.cn/finalpage/2022-04-08/1212837560.PDF#page=80"
    )
    results = []
    for item in east:
        ticker = item["ticker"]
        code = f"{ticker}.{'SH' if ticker.startswith('6') else 'SZ'}"
        candidates = sina[ticker]
        if not isinstance(candidates, list):
            continue
        ratio = re.fullmatch(r"10配([0-9.]+)", item["ratio"] or "")
        if not ratio:
            continue
        rights = Decimal(ratio.group(1))
        for row in candidates:
            if (
                row["股权登记日"] != item["record_date"]
                or row["配股价格"] != item["price"]
                or row["配股上市日"] != item["listing_date"]
                or row["缴款终止日"] != item["subscription_end"]
                or row["配股方案"] is None
                or Decimal(str(row["配股方案"])) != rights
            ):
                continue
            dates = {
                "announcement_date": row["公告日期"],
                "record_date": item["record_date"],
                "ex_date": row["除权日"],
                "listing_date": item["listing_date"],
                "subscription_start": item["subscription_start"],
                "subscription_end": item["subscription_end"],
            }
            if not all(dates.values()):
                continue
            parsed = {key: date.fromisoformat(value[:10]) for key, value in dates.items()}
            if not (
                parsed["announcement_date"]
                <= parsed["record_date"]
                < parsed["subscription_start"]
                <= parsed["subscription_end"]
                < parsed["ex_date"]
                <= parsed["listing_date"]
            ):
                continue
            url = evidence.get((code, parsed["ex_date"].isoformat()))
            results.append(
                dict(
                    symbol=code,
                    source="akshare_sina+akshare_eastmoney",
                    action_type="rights_offering",
                    rights_per_share=float(rights / 10),
                    subscription_price=item["price"],
                    evidence_status="exchange_or_disclosure_cross_checked"
                    if url
                    else "two_sources_matched",
                    evidence_url=url,
                    **parsed,
                )
            )
    return results


def corporate_actions(
    cache: Path,
    dates: list[date],
    start: date,
    end: date,
    symbols: list[str],
    supplements: list[dict[str, Any]],
) -> pl.DataFrame:
    source = (
        _cached(cache, "dividend", dates, symbols)
        .filter(
            (pl.col("div_proc") == "实施")
            & pl.any_horizontal(
                pl.col(field).fill_null(0) > 0 for field in ("cash_div_tax", "stk_div")
            )
        )
        .select(
            "symbol",
            pl.lit("tushare").alias("source"),
            pl.lit("cash_or_stock_distribution").alias("action_type"),
            _day("imp_ann_date").alias("announcement_date"),
            _day("record_date"),
            _day("ex_date"),
            _day("pay_date"),
            _day("div_listdate").alias("listing_date"),
            pl.col("cash_div_tax").alias("cash_per_share_pre_tax"),
            pl.col("stk_bo_rate").alias("bonus_per_share"),
            pl.col("stk_co_rate").alias("capitalization_per_share"),
            pl.lit("implemented_source").alias("evidence_status"),
        )
        .filter(
            (pl.col("ex_date") <= end)
            & (pl.max_horizontal("ex_date", "pay_date", "listing_date") >= start)
        )
        .collect()
    )
    frames = [
        source.select(
            pl.col(name) if name in source.columns else pl.lit(None, dtype).alias(name)
            for name, dtype in _ACTION_SCHEMA.items()
        ),
        pl.DataFrame(supplements, schema=_ACTION_SCHEMA),
    ]
    return (
        pl.concat(frames)
        .filter(pl.col("symbol").is_in(symbols))
        .unique()
        .with_columns(
            pl.max_horizontal(*_DATE_FIELDS)
            .cast(pl.Datetime("us", "UTC"))
            .dt.offset_by("9h")
            .alias("available_at")
        )
        .select("symbol", "source", "available_at", *CORPORATE_ACTION_FIELDS)
        .sort("symbol", "ex_date", "announcement_date", "action_type")
    )


def freeze(
    root: Path,
    base: ResearchDatasetRelease,
    kind: ReleaseDatasetKind,
    frame: pl.DataFrame,
    *,
    code_version: str,
    known_limitations: tuple[str, ...],
    report: dict[str, object],
    release_id: str | None = None,
    verified_scope: tuple[str, ...] = (),
    source: str | None = None,
    published_at: datetime | None = None,
) -> ResearchDatasetRelease:
    version = release_id or f"full-{base.end_date:%Y%m%d}-v2"
    release_id = release_id or f"desktop-full-{kind.value}-{base.end_date:%Y%m%d}-v2"
    final = root / release_id
    if final.is_dir():
        return verify_dataset_release(final)
    instruments = {item.code: item for item in base.instruments}
    released: list[ReleasedInstrument] = []
    daily = kind is ReleaseDatasetKind.EQUITY_EXECUTION_DAILY
    event_day = "trade_date" if daily else "ex_date"
    fields = EQUITY_EXECUTION_DAILY_FIELDS if daily else CORPORATE_ACTION_FIELDS
    with tempfile.TemporaryDirectory(dir=root, prefix=".execution-") as temporary:
        target = Path(temporary) / release_id
        (target / kind.value).mkdir(parents=True)
        groups = (
            [(code, frame.filter(pl.col("symbol") == code)) for code in verified_scope]
            if verified_scope
            else [(group["symbol"][0], group) for group in frame.partition_by("symbol", maintain_order=True)]
        )
        for code, group in groups:
            instrument = instruments[code]
            path = target / kind.value / f"{code}.parquet"
            group.write_parquet(path, compression="zstd")
            observed = group[event_day].drop_nulls()
            first_day, last_day = observed.min(), observed.max()
            sources = tuple(sorted(set(group["source"]))) or ((source,) if source else ())
            warnings = []
            if daily:
                issues = group.filter(
                    (pl.col("limit_status") != "reported") | pl.col("adj_factor").is_null()
                ).height
                if issues:
                    warnings.append(f"rows_with_unresolved_evidence:{issues}")
            elif not verified_scope:
                warnings.append("event_coverage_not_established")
            released.append(
                replace(
                    instrument,
                    artifact_path=path.relative_to(target).as_posix(),
                    artifact_checksum=_sha256_file(path),
                    artifact_size=path.stat().st_size,
                    row_count=group.height,
                    start_date=first_day if not verified_scope and isinstance(first_day, date) else base.start_date,
                    end_date=last_day if not verified_scope and isinstance(last_day, date) else base.end_date,
                    expected_sessions=group.height if daily else 0,
                    missing_sessions=0,
                    suspended_sessions=0,
                    anomaly_count=0,
                    duplicate_count=0,
                    pre_list_bars=0,
                    post_delist_bars=0,
                    coverage_pct=Decimal("1") if daily or verified_scope else Decimal("0"),
                    ready=True,
                    issues=tuple(warnings),
                    sources=sources,
                )
            )
        release = replace(
            base,
            release_id=release_id,
            storage_uri=release_id,
            dataset_name=kind.value,
            version=version,
            source=source or ("tushare" if daily else "mixed"),
            fields=fields,
            dataset_kind=kind,
            code_version=code_version,
            published_at=published_at or datetime.now(UTC),
            instruments=tuple(released),
            capabilities=tuple(_build_capabilities(released, ())),
            quality_status=DatasetQualityStatus.WARNINGS,
            quality_report=report,
            availability_rules=(
                ("available_at", "整行保守的冻结证据可见时间; 不用于预知事件结果"),
            ),
            known_limitations=known_limitations,
            release_checksum="",
        )
        release = replace(release, release_checksum=_release_checksum(release))
        _write_manifest(target, release)
        verify_dataset_release(target)
        target.rename(final)
    return release


def extend_full(args: argparse.Namespace, supplement: Path, extras: dict[str, Path]) -> str:
    pending = args.output.with_suffix(".pending")
    with (
        ZipFile(args.base) as base,
        ZipFile(pending, "w", compression=ZIP_STORED, allowZip64=True) as out,
    ):
        index = json.loads(base.read("manifest.json"))
        for name in index["sha256"]:
            with base.open(name) as source, out.open(name, "w", force_zip64=True) as target:
                shutil.copyfileobj(source, target, 1024**2)
        files = {f"import/{supplement.name}": supplement, **extras}
        for member, path in files.items():
            out.write(path, member)
            index["sha256"][member] = _sha256_file(path)
        index.update(
            format="FinDashboard-market-full-daily-v2",
            created_at_utc=datetime.now(UTC).isoformat(),
            execution_import=f"import/{supplement.name}",
            execution_coverage="execution-coverage.json",
        )
        out.writestr(
            "README.txt",
            (
                "FinDashboard 日频 Full v2(本机研究)\n\n"
                "Alpha.4 导入 import/ 下沿用旧名的 Full 基础 ZIP,包含前复权、未复权和指标。\n"
                "支持 equity_execution_daily 与 corporate_actions 的开发版另导入 execution-inputs ZIP。\n"
                "新数据是日频参考和公司行动事件证据。日频价格无法确认逐笔成交或还原盘口。\n"
                "execution-coverage.json 记录覆盖、资料缺口及 BaoStock 拉取状态。\n"
            ),
        )
        out.writestr("manifest.json", json.dumps(index, ensure_ascii=False, indent=2) + "\n")
    with ZipFile(pending) as out:
        for member, digest in index["sha256"].items():
            with out.open(member) as actual:
                hasher = hashlib.sha256()
                while block := actual.read(1024**2):
                    hasher.update(block)
                if hasher.hexdigest() != digest:
                    raise ValueError(f"Full 文件校验失败 {member}")
    digest = _sha256_file(pending)
    pending.replace(args.output)
    args.output.with_suffix(".sha256").write_text(
        f"{digest}  {args.output.name}\n", encoding="ascii"
    )
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("base", "cache", "raw-release", "inputs", "output"):
        parser.add_argument(f"--{argument}", type=Path, required=True)
    parser.add_argument("--code-version", required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("目标 Full 已存在,请使用新版本路径")
    print("校验原始发布", flush=True)
    base = verify_dataset_release(args.raw_release)
    symbols = [
        item.code for item in base.instruments if item.instrument_type is InstrumentType.STOCK
    ]
    inputs = args.inputs
    east, sina = inputs / "akshare_rights_eastmoney.json", inputs / "akshare_rights_sina.json"
    check_path = inputs / "corporate-action-source-check.json"
    check = json.loads(check_path.read_bytes())
    with ZipFile(args.base) as archive:
        previous_coverage = json.loads(archive.read("coverage.json"))
    dates = sorted(date.fromisoformat(day) for day in previous_coverage["by_date"])
    if not dates or (dates[0], dates[-1]) != (base.start_date, base.end_date):
        raise ValueError("原始日线日期缓存缺失")

    normalized_rights = rights_rows(east, sina, check)
    manual = json.loads((inputs / "official_actions.json").read_bytes())
    for row in manual:
        for field in _DATE_FIELDS:
            if row.get(field):
                row[field] = date.fromisoformat(row[field])
    print("计算公司行动与覆盖", flush=True)
    action_dates = sorted(
        previous
        for path in (args.cache / "dividend").glob("*.parquet")
        if (previous := date.fromisoformat(path.stem)) <= base.end_date
    )
    events = corporate_actions(
        args.cache,
        action_dates,
        base.start_date,
        base.end_date,
        symbols,
        [*normalized_rights, *manual],
    )
    action_keys = set(events.select("symbol", "ex_date").drop_nulls().iter_rows())
    unresolved = [
        {"symbol": case["symbol"], "ex_date": case["factor_change_date"]}
        for case in check["cases"]
        if (case["symbol"], date.fromisoformat(case["factor_change_date"])) not in action_keys
    ]
    occurrences = Counter(events["action_type"])
    del normalized_rights
    print("整理每日限价与停复牌", flush=True)
    constraints = daily_constraints(args.cache, dates, symbols)
    baostock = json.loads((inputs / "baostock_status.json").read_bytes())
    baostock_files = {}
    baostock_rows = 0
    for symbol in symbols:
        path = inputs / "baostock_daily" / f"{symbol}.parquet"
        if not path.is_file():
            continue
        with pq.ParquetFile(path) as parquet:
            metadata = parquet.schema_arrow.metadata or {}
            if metadata.get(b"source") != b"baostock" or metadata.get(b"adjustment") != b"none":
                raise ValueError(f"BaoStock 源数据口径校验失败 {symbol}")
            if parquet.metadata.num_rows:
                baostock_files[f"execution/baostock_daily/{path.name}"] = path
                baostock_rows += parquet.metadata.num_rows
    if baostock_files:
        baostock.update(
            frozen_symbols=len(baostock_files),
            rows=baostock_rows,
            state="downloaded" if len(baostock_files) == len(symbols) else "partial_coverage",
        )
    report: dict[str, object] = {
        "raw_release": base.release_id,
        "raw_release_checksum": base.release_checksum,
        "start": base.start_date.isoformat(),
        "end": base.end_date.isoformat(),
        "constraints_rows": constraints.height,
        "constraint_symbols": constraints["symbol"].n_unique(),
        "limit_status": dict(Counter(constraints["limit_status"])),
        "source_reported_suspension_rows": constraints["suspension_events"].is_not_null().sum(),
        "actions_by_kind": dict(occurrences),
        "action_symbols": events["symbol"].n_unique(),
        "rights_eastmoney_query_count": len(json.loads(east.read_bytes())),
        "actions_missing_record_date": events["record_date"].null_count(),
        "actions_missing_announcement": events["announcement_date"].null_count(),
        "unresolved_action_evidence": unresolved,
        "baostock": baostock,
    }
    root = inputs / "frozen"
    root.mkdir(exist_ok=True)
    print("冻结发布及生成导入包", flush=True)
    daily = freeze(
        root,
        base,
        ReleaseDatasetKind.EQUITY_EXECUTION_DAILY,
        constraints,
        report=report,
        code_version=args.code_version,
        known_limitations=("未确认的限价数值保持空值。",),
    )
    del constraints
    actions = freeze(
        root,
        base,
        ReleaseDatasetKind.CORPORATE_ACTIONS,
        events,
        report=report,
        code_version=args.code_version,
        known_limitations=(
            "公司行动仅记录已取得的资料。账本须由引擎按登记日持仓及认购规则计算。",
            "日期缺口和因子变化差集参见覆盖报告。",
        ),
    )
    pack = args.output.with_name(
        f"FinDashboard-market-execution-inputs-{base.end_date:%Y%m%d}-v2.zip"
    )
    if not pack.exists():
        export_release_bundle(pack, root, [daily, actions], [])
    with tempfile.TemporaryDirectory(dir=inputs) as temporary:
        verified = unpack_release_bundle(pack, Path(temporary))
        if {item.release_checksum for item in verified.releases} != {
            daily.release_checksum,
            actions.release_checksum,
        }:
            raise ValueError("导入包的冻结发布身份不匹配")
    report["execution_releases"] = {
        release.release_id: release.release_checksum for release in (daily, actions)
    }
    coverage = args.output.with_suffix(".coverage.json")
    coverage.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    digest = extend_full(
        args,
        pack,
        {
            "execution-coverage.json": coverage,
            "execution/corporate_actions/akshare_eastmoney_rights.json": east,
            "execution/corporate_actions/akshare_sina_rights.json": sina,
            "execution/corporate_actions/official_actions.json": inputs / "official_actions.json",
            "execution/corporate_actions/source_check.json": check_path,
        **baostock_files,
        },
    )
    print(args.output.name, digest, flush=True)


if __name__ == "__main__":
    main()
