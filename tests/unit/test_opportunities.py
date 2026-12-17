"""Manual-investor evidence is a bounded study, never a portfolio or an order."""

import hashlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from finboard_api.deps import get_db_session
from finboard_api.routes.opportunities import router
from finboard_app.opportunity_study import OpportunityRequest, _follow, _review, evidence
from finboard_backtest.opportunities import Plan, evaluate, features, independent, summary
from finboard_backtest.opportunity_data import Tape, Vector, _table, _visible
from finboard_data.releases import ReleasedInstrument


def tape(n: int = 40) -> Tape:
    def column(x: float) -> Vector:
        return np.full(n, x, dtype=float)

    return Tape(
        "000001.SZ",
        np.datetime64("2023-03-01") + np.arange(n),
        column(10),
        column(10),
        column(10),
        column(20),
        column(2),
        column(0.05),
        column(1),
        column(11),
        column(9),
        np.ones(n, dtype=bool),
        np.ones(n, dtype=bool),
        column(9.5),
    )


def test_close_confirmation_is_not_intraday_touch_or_immediate_sale() -> None:
    t = tape()
    t.high[1] = 11
    t.high[2] = 10.5
    t.close[4] = t.high[4] = 10.55
    t.opening[5] = 9.95
    result = evaluate(t, np.array([0]), Plan())
    assert result["touch"][0] == 2
    assert result["confirm"][0] == 4
    assert result["exit"][0] == 5
    assert result["shares"][0] == 400
    assert result["net"][0] == pytest.approx((3980 * 0.998 - 5) / (4000 * 1.001 + 5) - 1)
    report = summary(result)
    assert report["close_rate"] == report["touch_rate"] == 1
    assert report["win_rate"] == report["up_rate"] == 0
    assert report["mean_net"] < report["mean_hold"] < 0


def test_round_up_to_cent_and_enforce_calendar() -> None:
    t = tape()
    t.opening[1] = 10.01
    t.high[2] = 10.51
    scored = evaluate(t, np.array([0, 34, 39]), Plan(sessions=5))
    assert scored["target"][0] == 10.52
    assert scored["exit"][0] == 6
    assert scored["touch"][0] == -1
    assert scored["status"].tolist() == ["closed", "pending", "awaiting_open"]
    assert independent(np.array([0, 3, 6, 7, 8, 15]), 5).tolist() == [0, 7, 15]
    assert summary(evaluate(t, np.array([], dtype=int), Plan()))["win_rate"] is None


@pytest.mark.parametrize(
    ("field", "day", "value", "reason"),
    [
        ("opening", 1, 10.31, "entry_gap"),
        ("tradable", 1, False, "entry_unavailable"),
        ("up", 1, 10, "entry_at_limit"),
        ("tradable", 3, False, "incomplete_path"),
        ("factor", 8, 1.2, "incomplete_path"),
        ("down", 11, 10, "exit_unavailable"),
        ("eligible", 1, False, "no_entry"),
    ],
)
def test_retain_unresolved_events(field: str, day: int, value: float, reason: str) -> None:
    t = tape()
    getattr(t, field)[day] = value
    report = summary(evaluate(t, np.array([0]), Plan()))
    assert report["states"] == {reason: 1}
    assert report["win_rate"] is None
    assert report["closed"] == 0


def test_budget_commission_and_stress_are_per_lot() -> None:
    t = tape()
    signals = np.array([0])
    assert evaluate(t, signals, Plan(budget=1005))["status"][0] == "budget_short"
    result = evaluate(t, signals, Plan(budget=1007))
    assert result["shares"][0] == 100
    assert evaluate(t, signals, Plan(budget=1007), pressure=2)["status"][0] == "budget_short"
    assert (
        evaluate(t, signals, Plan(), pressure=2)["net"][0] < evaluate(t, signals, Plan())["net"][0]
    )


def test_point_in_time_and_prediction_boundary() -> None:
    t = tape()
    t.close[22:27] = [9.8, 9.6, 9.4, 9.2, 9.1]
    f = features(t, Plan())
    assert f.mask("C")[26]
    t.close[27:] = 490
    np.testing.assert_array_equal(features(t, Plan()).mask("C")[:27], f.mask("C")[:27])
    t.pe[26] = np.nan
    assert not features(t, Plan()).mask("A")[26]
    t.pe[26] = 26
    assert not features(t, Plan()).mask("C")[26]
    assert features(t, Plan()).mask("A")[26]
    limited = tape(27)
    limited.close[:] = t.close[:27]
    repeated = _review(limited, Plan(), "C", scan=False)
    assert repeated is not None
    assert repeated["blocked_by"] == ["overlap"]
    limited.close[25] = 9.30
    result = _review(limited, Plan(), "C", scan=False)
    assert result is not None
    assert result["matched"]
    assert not result["blocked_by"]
    assert result["examples"][0]["entry"] is None
    assert result["examples"][0]["target"] is None
    assert result["history"]["win_rate"] is None
    assert _review(limited, Plan(budget=100), "C", scan=True) is None


def test_follow_checks_every_field_and_never_rewrites_the_signal() -> None:
    before = tape(21)
    later = tape(40)
    actual = _follow(before, later, Plan())
    assert actual["status"] == "closed"
    assert actual["entry"] == 10
    assert actual["target"] == 10.5
    assert actual["net"] < 0
    with pytest.raises(ValueError, match="opportunity_no_new_sessions"):
        _follow(before, before, Plan())
    later.pb[7] = 1.9
    with pytest.raises(ValueError, match="opportunity_history_drift"):
        _follow(before, later, Plan())


def test_observations_do_not_use_reports_after_1700() -> None:
    table = pa.table(
        {
            "trade_date": [date(2023, 4, 3), date(2023, 4, 4), date(2023, 4, 6)],
            "available_at": ["2023-04-03T17:00:00+08:00", "2023-04-04T17:00:01+08:00", None],
        }
    )
    assert _visible(table, string=True).tolist() == [True, False, False]


@pytest.mark.parametrize(
    "body",
    [
        {"symbols": ["000001.SZ"]},
        {"mode": "study", "symbols": ["../secret"]},
        {"mode": "study", "symbols": ["000001.SZ"] * 21},
        {"mode": "scan", "offset": 80},
        {"mode": "scan", "releases": ["../d", "a", "b"]},
        {"mode": "scan", "sessions": 30},
        {"mode": "scan", "budget": 0},
        {"mode": "study", "symbols": []},
        {"mode": "scan", "run": True},
        {"mode": "evidence", "target": 1},
        {"mode": "scan", "target": 31},
    ],
)
def test_reject_invalid_queries(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        OpportunityRequest.model_validate(body)


def test_corrupt_or_future_bar_cannot_be_loaded(tmp_path: Path) -> None:
    file = tmp_path / "bars.parquet"
    pq.write_table(
        pa.table({"timestamp": [date(2023, 4, 3)], "available_at": ["2023-04-03T17:01:00+08:00"]}),
        file,
    )
    item = cast(
        ReleasedInstrument,
        SimpleNamespace(
            artifact_path=file.name,
            row_count=1,
            artifact_checksum=hashlib.sha256(file.read_bytes()).hexdigest(),
        ),
    )
    with pytest.raises(ValueError, match="opportunity_bar_unavailable"):
        _table(tmp_path, item, ["timestamp"])
    file.write_bytes(b"modified")
    with pytest.raises(ValueError, match="opportunity_checksum_mismatch"):
        _table(tmp_path, item, ["timestamp"])


async def test_rejected_request_excludes_budget_and_stocks_from_audit() -> None:
    from unittest.mock import MagicMock

    from finboard_mcp.audit import AuditRecorder
    from finboard_mcp.context import McpAppContext
    from finboard_mcp.tools.opportunities import call

    audit = AuditRecorder()
    app = cast(McpAppContext, SimpleNamespace(audit=audit, session_maker=MagicMock()))
    await call(app, {"mode": "study", "symbols": ["000001.SZ"], "budget": 98765, "target": 31})
    assert len(audit.records) == 1
    assert "symbols" not in audit.records[0].arguments_summary
    assert "budget" not in audit.records[0].arguments_summary


def test_stock_evidence_api_is_read_only_and_reports_selection_bias() -> None:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = object
    with TestClient(app) as client:
        result = client.post("/api/research/opportunities", json={})
        assert result.status_code == 200
        assert result.json() == evidence()
        assert client.post("/api/research/opportunities", json={"mode": "trade"}).status_code == 422
    data = result.json()
    assert not data["verified"]
    assert data["selected"] == "C"
    report = data["holdout"]["C"]
    assert report["closed"] == 4259
    assert report["win_rate"] == pytest.approx(2563 / 4259)
    assert report["up_rate"] < 0.5 < report["touch_rate"]
    assert data["audit"]["one_at_a_time"]["mean_net"] < 0
    assert data["audit"]["date_weighted"]["win_rate"] < 0.5
    assert set(data["capacity"]["validation"]) == {"D", "E"}
