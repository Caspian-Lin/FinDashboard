"""逐项复核 Full v14 的时点证据。生成独立覆盖报告。"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

import polars as pl

if TYPE_CHECKING:
    from pathlib import Path

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_NEXT_DAY = timedelta(days=1)
_CNINFO = "https://static.cninfo.com.cn/finalpage"
_DOCUMENTS = {
    "sz-000038-delisting.html": (
        "https://www.szse.cn/disclosure/notice/company/t20230711_601697.html",
        "0a560e5417482d094fb606c775fc9338611182b0af96432302ce66d2e891adfc",
    ),
    "sz-000021-short-name.pdf": (
        f"{_CNINFO}/2015-01-05/1200511143.PDF", "8ecabad193604365d00580aa237d9deaab99637609aa1343d1f6f84c57bbd2dc",
    ),
    "sh-689009-listing.pdf": (
        "https://imgweboss.ninebot.com/segway-website/system/202010/28/6532377842d9ba1de8987d679732b436.pdf",
        "810c982ef3eb71d7978d58e4e0c6cdecef75aaaef2eb5f278a5bf6a7c3857cca",
    ),
    "sh-689009-lift-u.pdf": (
        f"{_CNINFO}/2021-04-16/1209707194.PDF", "c57a4a1f6c7c637b421f7484d9bf9ff240f92aec5561a0b96eeeac0c2fa904eb",
    ),
    "sz-300731-listing.pdf": (
        f"{_CNINFO}/2017-12-07/1204197635.PDF", "65cb9ba0425b036a0b16c7292946095dc1936cd26d7f941cb956c9f0bafa74f2",
    ),
    "sh-600733-reform.pdf": (
        f"{_CNINFO}/2018-09-26/1205465503.PDF", "1f6e590145a3cff5b9496343889eb06118208659d6bfa8fd8d8a2e2e6caa1cb6",
    ),
    "sh-600190-2024-h1.pdf": (
        f"{_CNINFO}/2024-11-01/1221588529.PDF", "735713e67dc78efc25ea2226d7204054a52d0b3f46cf8d253df5fb7d6dee6065",
    ),
    "sz-000022-2017.pdf": (
        f"{_CNINFO}/2018-03-07/1204455645.PDF", "2224578aa2ab96eb7a68c7a7f404ee94a20f8e7f7a7ac55587346d1092275da2",
    ),
}
# 公告中的当期合并列。字段样本用于交叉核验, 整张缺失报表仍需提取。
_REPORT_FIELDS = {
    ("000022.SZ", "2017-12-31", "balance_sheets"): (
        "sz-000022-2017.pdf", "2018-03-07", [75], {"total_assets": "7975470563.32"},
    ),
    ("000022.SZ", "2017-12-31", "income_statements"): (
        "sz-000022-2017.pdf", "2018-03-07", [77], {
            "n_income_attr_p": "504495064.39", "revenue": "2456218834.63", "basic_eps": "0.782",
        },
    ),
    ("000022.SZ", "2017-12-31", "cashflow_statements"): (
        "sz-000022-2017.pdf", "2018-03-07", [79], {"n_cashflow_act": "1162281754.31"},
    ),
    ("600190.SH", "2024-06-30", "balance_sheets"): (
        "sh-600190-2024-h1.pdf", "2024-11-01", [44, 45], {"total_assets": "15793983691.64"},
    ),
}


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8-sig")))


def _published_next_day(announced: str) -> datetime:
    return datetime.combine(date.fromisoformat(announced) + _NEXT_DAY, time.min, _SHANGHAI)


def _document_receipts(directory: Path) -> dict[str, dict[str, str]]:
    receipts = {}
    for filename, (url, expected) in _DOCUMENTS.items():
        path = directory / filename
        if not path.is_file():
            continue
        if _sha256(path) != expected:
            raise ValueError(f"announcement_sha256_mismatch:{filename}")
        receipts[filename] = {"url": url, "sha256": expected}
    return receipts


def name_gaps(
    dates: dict[str, list[str]], source: pl.DataFrame, receipts: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    by_day: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in source.filter(pl.col("ann_date") == pl.col("start_date")).iter_rows(named=True):
        by_day[row["ts_code"], row["start_date"]].append({
            "name": row["name"], "announcement_date": date.fromisoformat(row["ann_date"]).isoformat(),
            "change_reason": row["change_reason"],
        })
    listing = receipts.get("sh-689009-listing.pdf")
    lift_u = receipts.get("sh-689009-lift-u.pdf")
    rename = receipts.get("sz-000021-short-name.pdf")
    rows = []
    for symbol, days in sorted(dates.items()):
        for day in sorted(set(days)):
            candidates = by_day.get((symbol, day.replace("-", "")), [])
            item: dict[str, Any] = {"symbol": symbol, "trade_date": day, "status": "historical_name_evidence_missing"}
            if candidates:
                item.update(
                    source="tushare_namechange", status="same_day_announcement_time_unverified",
                    effective_from=day, available_at=_published_next_day(day).isoformat(), candidates=candidates,
                )
            if symbol == "000021.SZ" and day == "2015-01-05" and rename:
                item["announcement"] = {**rename, "page": 2, "announcement_id": "2015-001"}
            if symbol == "689009.SH" and "2020-10-29" <= day < "2021-04-19" and listing:
                item.update(
                    source="issuer_listing_notice", status="base_short_name_verified",
                    name="九号公司", effective_from="2020-10-29", review_end_exclusive="2021-04-19",
                    available_at=_published_next_day("2020-10-28").isoformat(),
                    listing={**listing, "page": 20},
                )
                if lift_u:
                    item["u_suffix_observation"] = {
                        **lift_u, "page": 1, "announcement_id": "2021-027", "name": "九号公司-UWD",
                        "available_at": _published_next_day("2021-04-16").isoformat(),
                        "removal_date": "2021-04-19", "replacement_name": "九号公司-WD",
                    }
            rows.append(item)
    return rows


def _execution_gaps(coverage: dict[str, Any], receipts: dict[str, dict[str, str]]) -> dict[str, object]:
    halts = []
    for symbol, details in sorted(coverage["bars_gaps_by_symbol"].items()):
        for day in details["trading_on_source_full_halt"]:
            item: dict[str, object] = {"symbol": symbol, "trade_date": day, "status": "conflicting_halt_blocks_execution"}
            if symbol == "300731.SZ" and day == "2017-12-08" and "sz-300731-listing.pdf" in receipts:
                item.update(
                    status="listing_confirmed_session_evidence_missing",
                    listing=receipts["sz-300731-listing.pdf"] | {"page": 2, "published": "2017-12-07"},
                )
            halts.append(item)
    actions = []
    for unresolved in coverage["unresolved_corporate_action_details"]:
        status = "missing_entitlement_evidence_blocks_execution" if unresolved["crosses_research_check_threshold"] else "below_check_threshold_no_action_inferred"
        entry = {**unresolved, "status": status}
        if unresolved["symbol"] == "600733.SH" and unresolved["date"] == "2018-09-27" and "sh-600733-reform.pdf" in receipts:
            entry.update(
                reform={**receipts["sh-600733-reform.pdf"], "pages": [1, 2, 3], "announcement_id": "2018-107"},
                consideration_record_date="2018-02-01", consideration_shares_per_old_share="0.5",
                capitalisation_shares_per_eligible_share="2.5", capitalisation_listing_date="2018-09-20",
                reason="两种权益的适用基数与入账时点不同。股份对价需要到账证据及持仓资格回放。",
            )
        actions.append(entry)
    return {"suspension_conflicts": halts, "unmatched_factor_changes": actions}


def _statement_gaps(coverage: dict[str, Any], receipts: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    periods: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for dataset, details in sorted(coverage["original_financial_statements"]["datasets"].items()):
        for symbol, missing in sorted(details["missing_report_periods"].items()):
            for period in sorted(set(missing)):
                review: dict[str, object] = {"dataset": dataset, "status": "original_disclosure_unverified"}
                fields = _REPORT_FIELDS.get((symbol, period, dataset))
                if fields and fields[0] in receipts:
                    filename, published, pages, values = fields
                    review.update(
                        status="original_report_fields_verified", fields=values,
                        announcement_date=published, available_at=_published_next_day(published).isoformat(),
                        scope="consolidated", currency="CNY", unit="yuan", version="original",
                        announcement={**receipts[filename], "pages": pages},
                    )
                    if "basic_eps" in values:
                        review["field_units"] = {"basic_eps": "yuan_per_share"}
                elif symbol == "000038.SZ" and period == "2022-12-31" and "sz-000038-delisting.html" in receipts:
                    review.update(
                        status="qualifying_annual_report_missing_at_deadline", deadline="2023-04-30",
                        announcement=receipts["sz-000038-delisting.html"] | {
                            "decision_id": "深证上〔2023〕489号",  # noqa: RUF001 - 保留官方编号。
                            "publication_date": "2023-07-12",
                        },
                    )
                periods[symbol, period].append(review)
    return [
        {"symbol": symbol, "report_period": period, "statements": statements}
        for (symbol, period), statements in sorted(periods.items())
    ]


def build_report(root: Path, names: Path, documents: Path) -> dict[str, object]:
    manifest_path = root / "manifest.json"
    manifest = _json(manifest_path)
    coverage_path = root / "coverage.json"
    coverage_hash = _sha256(coverage_path)
    if coverage_hash != manifest["sha256"]["coverage.json"]:
        raise ValueError("coverage_sha256_mismatch")
    coverage = _json(coverage_path)
    parts = sorted(names.glob("*.parquet"))
    if not parts:
        raise ValueError("namechange_source_missing")
    receipts = _document_receipts(documents)
    source = pl.read_parquet(parts)
    return {
        "format": "finboard-full-history-gap-audit-v1",
        "scope": {"start": coverage["start"], "end": coverage["end"]},
        "inputs": {
            "manifest_sha256": _sha256(manifest_path), "coverage_sha256": coverage_hash,
            "release_archives": {key: digest for key, digest in manifest["sha256"].items() if key.startswith("import/")},
            "namechange_sha256": {part.name: _sha256(part) for part in parts},
            "official_documents": receipts,
        },
        "historical_names": name_gaps(coverage["historical_names_missing_dates"], source, receipts),
        "execution": _execution_gaps(coverage, receipts),
        "financial_statements": _statement_gaps(coverage, receipts),
    }


def main() -> None:
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-pack", required=True, type=Path)
    parser.add_argument("--namechange", required=True, type=Path)
    parser.add_argument("--announcements", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    report = build_report(args.full_pack, args.namechange, args.announcements)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with args.out.open("x", encoding="utf-8", newline="\n") as output:
        output.write(payload)
    names = cast(list[dict[str, str]], report["historical_names"])
    print(json.dumps({
        "sha256": _sha256(args.out), "name_statuses": Counter(item["status"] for item in names),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
