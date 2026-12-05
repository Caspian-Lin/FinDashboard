from datetime import datetime

import polars as pl
from scripts.audit_full_release_gaps import _statement_gaps, name_gaps


def test_same_day_rename_and_later_disclosure_keep_distinct_visibility() -> None:
    names = pl.DataFrame({
        "ts_code": ["000021.SZ"], "start_date": ["20150105"], "ann_date": ["20150105"],
        "name": ["深科技"], "change_reason": ["更名"],
    })
    receipt = {"url": "https://example.test/source", "sha256": "0" * 64}
    rows = name_gaps(
        {"000021.SZ": ["2015-01-05"], "689009.SH": ["2020-10-29"]},
        names,
        {"sh-689009-listing.pdf": receipt, "sh-689009-lift-u.pdf": receipt},
    )
    rename, listing = rows
    assert rename["status"] == "same_day_announcement_time_unverified"
    assert rename["effective_from"] == "2015-01-05"
    assert rename["available_at"] == "2015-01-06T00:00:00+08:00"
    assert listing["available_at"] == "2020-10-29T00:00:00+08:00"
    assert listing["u_suffix_observation"]["available_at"] == "2021-04-17T00:00:00+08:00"


def test_original_financial_sample_applies_next_day_pit() -> None:
    coverage = {"original_financial_statements": {"datasets": {"income_statements": {"missing_report_periods": {
        "000022.SZ": ["2017-12-31"], "000038.SZ": ["2022-12-31", "2023-03-31"],
    }}}}}
    receipt = {"url": "https://example.test/source", "sha256": "0" * 64}
    rows = _statement_gaps(coverage, {"sz-000022-2017.pdf": receipt, "sz-000038-delisting.html": receipt})
    original, missed_deadline, unresolved = (row["statements"][0] for row in rows)
    visible = datetime.fromisoformat(str(original["available_at"]))
    assert visible > datetime.fromisoformat("2018-03-07T23:59:59+08:00")
    assert visible == datetime.fromisoformat("2018-03-08T00:00:00+08:00")
    assert original["scope"] == "consolidated"
    assert original["version"] == "original"
    assert original["field_units"] == {"basic_eps": "yuan_per_share"}
    assert missed_deadline["status"] == "qualifying_annual_report_missing_at_deadline"
    assert unresolved["status"] == "original_disclosure_unverified"


def test_original_financial_source_preserves_actual_disclosure_and_archive_dates() -> None:
    coverage = {"original_financial_statements": {"datasets": {"balance_sheets": {"missing_report_periods": {
        "600190.SH": ["2024-06-30"],
    }}}}}
    receipt = {"url": "https://example.test/source", "sha256": "0" * 64}
    receipts = {"sh-600190-2024-h1.pdf": receipt}
    archive_only = _statement_gaps(coverage, receipts)[0]["statements"][0]
    assert archive_only["available_at"] == "2024-11-02T00:00:00+08:00"

    receipts["sh-600190-resume.pdf"] = receipt
    confirmed = _statement_gaps(coverage, receipts)[0]["statements"][0]
    assert confirmed["announcement_date"] == "2024-10-31"
    assert confirmed["announcement"]["archive_date"] == "2024-11-01"
    assert confirmed["available_at"] == "2024-11-01T00:00:00+08:00"
