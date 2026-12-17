"""单标的真实 Parquet、决策日锁定、不可混用发布及损坏隔离。"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_api.routes.data_catalog import router
from finboard_backtest.data_catalog.sample_fields import field_label
from finboard_data.datasets import catalog_specs
from finboard_data.releases import ReleaseDatasetKind
from finboard_mcp.audit import AuditRecorder
from finboard_mcp.tools.symbol import _query
from finboard_persistence.dataset_release_repo import ResearchDatasetReleaseRepository
from finboard_persistence.models import ResearchRunArtifactModel, ResearchRunModel
from tests.integration.test_data_catalog_api import _release

pytestmark = pytest.mark.asyncio
_CODE = "000642.SZ"
_DATE = "2024-01-04"
_RUN = "RR-642"


def _columns(kind: str) -> dict[str, Any]:
    days = [date(2024, 1, i) for i in range(2, 6)]
    if kind == "bars":
        return {
            "timestamp": [datetime(2024, 1, day.day, tzinfo=UTC) for day in days],
            "open": [10, 11, 12, 13], "high": [11, 12, 13, 14], "low": [9, 10, 11, 12],
            "close": [10, 11, 12, 13], "volume": [100, 200, 300, 400],
            "amount": [1000, 2200, 3600, 5200],
        }
    if kind == "daily_metrics":
        return {
            "trade_date": days,
            "available_at": [day.isoformat() + "T17:00:00+08:00" for day in days],
            "pe_ttm": [5, 6, 7, 8], "pb": [None, None, 1.0, 2.0],
            "turnover_rate": [None, None, 0.01, 0.02], "not_a_field": [42] * 4,
        }
    return {
        "report_period": [date(2023, 12, 31)] * 2,
        "announcement_date": ["2024-01-03", "2024-01-04"],
        "available_at": ["2024-01-04T00:00:00+08:00", "2024-01-05T00:00:00+08:00"],
        "return_on_equity": [0.05, 0.09],
    }


@pytest_asyncio.fixture
async def client(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(tmp_path))
    repo = ResearchDatasetReleaseRepository(db_session)
    refs = []
    for kind, provider in (
        ("bars", "tushare"), ("daily_metrics", "tushare"),
        ("financial_indicators", "tushare"), ("bars", "other"),
    ):
        release_id = f"DR-{kind}-{provider}"
        file = tmp_path / release_id / "sample.parquet"
        file.parent.mkdir()
        table = pa.table(_columns(kind))
        pq.write_table(table, file)
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        release = _release()
        item = replace(
            release.instruments[0], code=_CODE, name="测试银行",
            artifact_path=file.name, artifact_checksum=digest,
            row_count=table.num_rows, artifact_size=file.stat().st_size,
        )
        release = replace(
            release, release_id=release_id, source=provider, dataset_name=kind, instruments=(item,),
            dataset_kind=ReleaseDatasetKind(kind),
            fields=tuple(col for col in table.column_names if col not in {"available_at", "not_a_field"}),
            release_checksum=hashlib.sha256((release_id + digest).encode()).hexdigest(),
        )
        await repo.publish(release)
        if provider == "tushare" and kind != "financial_indicators":
            refs.append({"artifact_id": release_id, "version": "v1", "checksum": release.release_checksum})
    db_session.add(ResearchRunModel(
        run_id=_RUN, idempotency_key=_RUN, strategy_id="test", strategy_kind="multi_factor",
        status="completed", schema_version="v1", manifest_checksum="0" * 64, requested_by="test",
        manifest={"dataset_releases": refs},
    ))
    await db_session.flush()
    db_session.add(ResearchRunArtifactModel(
        run_id=_RUN, artifact_id="a-642", sequence=1, stage="universe", trace_id="trace-642",
        checksum="1" * 64,
        payload={"business_date": _DATE, "decision_at": _DATE + "T16:00:00+08:00"},
    ))
    await db_session.flush()
    app = FastAPI()
    app.include_router(router)

    async def override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/data/catalog/") as http:
        yield http


async def test_search_review_and_sample(client: AsyncClient) -> None:
    choices = (await client.get("symbols", params={"q": "测试银行"})).json()
    assert [item["symbol"] for item in choices] == [_CODE]
    params = {"symbol": _CODE, "release": "DR-bars-tushare", "date": _DATE}
    response = await client.get("symbol", params={**params, "limit": "2"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["visible_rows"] == 3
    assert [b["close"] for b in data["bars"]] == [11, 12]
    assert data["bars"][-1]["dif"] == pytest.approx(0.221135, abs=1e-6)
    assert data["bars"][-1]["macd"] == pytest.approx(0.328288, abs=1e-6)
    assert data["daily_metrics"][0]["pe_ttm"] == 7
    assert data["financial_indicators"][0]["return_on_equity"] == 0.05
    assert "manifest" not in response.text
    params["date"] = "2024-01-05"
    updated = (await client.get("symbol", params=params)).json()
    assert updated["financial_indicators"][0]["return_on_equity"] == 0.09
    assert updated["bars"][-2] == data["bars"][-1]

    sample = (await client.get("sample", params={
        "release": "DR-daily_metrics-tushare", "as_of": _DATE + "T16:00:00+08:00",
    })).json()
    assert len(sample["rows"]) == 2
    assert sample["rows"][0]["pe_ttm"] == 6
    assert "not_a_field" not in sample["rows"][0]
    assert sample["rows"][0]["pb"] is None
    assert next(f["label"] for f in sample["fields"] if f["key"] == "pe_ttm") == "滚动市盈率"
    assert "as_of=" in sample["url"]


async def test_declared_fields_are_readable_even_without_a_release(client: AsyncClient) -> None:
    assert all(field_label(key) != key for spec in catalog_specs() for key in spec.fields)
    profile = (await client.get("datasets/profiles")).json()
    assert not profile["publishable"]
    assert profile["field_labels"]["list_date"] == "上市日"
    assert set(profile["field_labels"]) == set(profile["fields"])
    assert (await client.get("sample", params={"release": "unpublished"})).status_code == 404


async def test_run_never_fills_latest_or_switches_release(client: AsyncClient) -> None:
    params = {"run": _RUN, "symbol": _CODE, "date": _DATE}
    data = (await client.get("symbol", params=params)).json()
    assert data["bars"][-1]["date"] == _DATE
    assert data["daily_metrics"][0]["trade_date"] == "2024-01-03"
    assert data["financial_indicators"] == []
    assert data["warnings"][0]["kind"] == "financial_indicators"
    assert (await client.get("symbol", params={**params, "release": "DR-bars-other"})).status_code == 409
    assert (await client.get("symbol", params={**params, "date": "2024-01-03"})).status_code == 409
    assert (await client.get("symbol", params={"symbol": _CODE, "run": _RUN})).status_code == 422
    other = (await client.get("symbol", params={"symbol": _CODE, "release": "DR-bars-other"})).json()
    assert list(other["sources"]) == ["bars"]


async def test_corruption_limits_and_missing(client: AsyncClient, tmp_path: Path) -> None:
    params = {"symbol": _CODE, "release": "DR-bars-tushare"}
    assert (await client.get("sample", params={**params, "limit": "11"})).status_code == 422
    assert (await client.get("sample", params={**params, "as_of": "2024-01-04T10:00:00"})).status_code == 422
    assert (await client.get("symbol", params={**params, "limit": "251"})).status_code == 422
    assert (await client.get("symbol", params={**params, "date": "2999-12-31"})).status_code == 422
    assert (await client.get("sample", params={**params, "as_of": "2999-12-31T17:00:00Z"})).status_code == 422
    assert (await client.get("symbol", params={**params, "symbol": "unknown"})).status_code == 404
    empty = (await client.get("symbol", params={**params, "date": "2024-01-01"})).json()
    assert empty["bars"] == []
    (tmp_path / "DR-financial_indicators-tushare" / "sample.parquet").write_bytes(b"tampered")
    partial = (await client.get("symbol", params=params)).json()
    assert partial["warnings"][0]["code"] == "checksum_mismatch"
    assert partial["bars"]
    assert not partial["financial_indicators"]
    (tmp_path / "DR-bars-tushare" / "sample.parquet").write_bytes(b"tampered")
    denied = await client.get("symbol", params=params)
    assert denied.status_code == 409
    assert "checksum_mismatch" in denied.text


async def test_mcp_returns_the_same_projection(client: AsyncClient, db_session: AsyncSession) -> None:
    app = MagicMock()
    app.audit = AuditRecorder()
    app.session_maker.return_value.__aenter__.return_value = db_session
    response = await _query(app, "finboard.symbol.review", {
        "symbol": _CODE, "run": _RUN, "date": date.fromisoformat(_DATE), "release": None, "limit": 20,
    })
    assert response.data["bars"][-1]["date"] == _DATE
    assert response.data["daily_metrics"][0]["trade_date"] == "2024-01-03"
    assert response.data["url"].startswith("/research/symbol?")
    sample = await _query(app, "finboard.dataset.sample", {"release": "DR-bars-tushare", "limit": 1})
    assert len(sample.data["rows"]) == 1
    invalid = await _query(app, "finboard.dataset.sample", {"release": "DR-bars-tushare", "limit": 0})
    assert invalid.error
    assert invalid.error.kind == "invalid_argument"
