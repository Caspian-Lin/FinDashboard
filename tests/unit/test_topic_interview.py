"""Investor language, conditional questions, bounded deterministic review."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.research_interview import preview_interview
from finboard_app.research_topic_lifecycle import TopicInvalidInputError

BASE: dict[str, Any] = {
    "scope": "main_board",
    "signal": "combined",
    "horizon_sessions": 20,
    "success": "net_gain",
    "check": "weekly",
    "loss_limit_pct": 4,
}

PULLBACK: dict[str, Any] = {
    **BASE,
    "signal": "pullback",
    "success": "close_confirmed",
    "target_pct": 5,
    "check": "close",
    "budget_cny": 500000,
}


@pytest.mark.parametrize("event", ["touch", "close_confirmed", "exit_net_gain"])
async def test_only_explicit_pullback_can_request_matching_evidence(event: str) -> None:
    session = AsyncMock(spec=AsyncSession)
    plan = await preview_interview(session, answers={**PULLBACK, "success": event})
    assert plan["opportunity_fit"] == "check_evidence"
    assert "五日跌幅至少 8%" in plan["question"]
    assert "第 2 日到末日" in str(plan["assumptions"])
    assert "下一开盘" in str(plan["assumptions"])
    assert "待核对" in plan["review"]["机会检验"]
    partial = await preview_interview(
        session, answers={"scope": "main_board", "signal": "pullback"}
    )
    assert "5、10、20" in partial["next_question"]["prompt"]
    assert partial["opportunity_fit"] == "incomplete"


@pytest.mark.parametrize(
    "patch",
    [
        {"scope": "a_shares"},
        {"signal": "combined"},
        {"signal": "quality"},
        {"horizon_sessions": 21},
        {"target_pct": 31},
        {"target_pct": 5.5},
        {"budget_cny": None},
        {"budget_cny": 500001},
        {"check": "weekly"},
        {"success": "close_above"},
        {"success": "net_gain", "target_pct": None},
    ],
)
async def test_keep_user_intent_outside_opportunity_scope(patch: dict[str, Any]) -> None:
    plan = await preview_interview(AsyncMock(spec=AsyncSession), answers={**PULLBACK, **patch})
    assert plan["ready"]
    assert plan["opportunity_fit"] == "separate_test"
    for key, value in patch.items():
        assert plan["answers"].get(key) == value


async def test_preview_only_asks_missing_questions_and_never_writes() -> None:
    session = AsyncMock(spec=AsyncSession)
    start = await preview_interview(session)
    assert start["next_question"]["key"] == "scope"
    assert start["next_question"]["choices"]["one"] == "一只股票"
    assert start["ready"] is False
    assert "symbols" not in start["missing"]
    one = await preview_interview(session, answers={**BASE, "scope": "one", "success": "touch"})
    assert one["missing"] == ["symbols", "target_pct"]
    assert one["next_question"]["key"] == "symbols"
    args = {**BASE, "scope": "one", "symbols": [" 000001.sz "], "success": "touch", "target_pct": 5}
    plan = await preview_interview(session, answers=args)
    assert plan["ready"]
    assert not plan["next_question"]
    assert plan["answers"]["symbols"] == ["000001.SZ"]
    assert "触及" in plan["question"]
    assert "+5%" in plan["question"]
    assert "无法证明" in str(plan["assumptions"])
    assert "事后" in str(plan["assumptions"])
    assert any(link["url"] == "/research/symbol?symbol=000001.SZ" for link in plan["links"])
    assert (
        plan["preview_checksum"]
        == (await preview_interview(session, answers=plan["answers"]))["preview_checksum"]
    )
    assert len(json.dumps(plan, ensure_ascii=False).encode()) < 8192
    net = await preview_interview(session, answers=BASE)
    assert net["ready"]
    assert "扣费后盈利" in net["criteria"]
    assert "触及" not in net["criteria"]
    assert net["preview_checksum"] != plan["preview_checksum"]
    assert session.mock_calls == []


async def test_target_can_precede_definition_of_success() -> None:
    session = AsyncMock(spec=AsyncSession)
    answers = {"scope": "one", "symbols": ["000001.SZ"], "horizon_sessions": 20, "target_pct": 5}
    preview = await preview_interview(session, answers=answers)
    assert not preview["ready"]
    assert preview["next_question"]["key"] == "success"
    assert "5%" in preview["next_question"]["prompt"]
    assert "+5%" in preview["review"]["达标口径"]
    assert "success" not in preview["answers"]
    follow = await preview_interview(session, answers={**preview["answers"], "success": "touch"})
    assert "触及" in follow["question"]
    assert "+5%" in follow["question"]
    assert follow["next_question"]["key"] == "signal"
    assert session.mock_calls == []


async def test_investor_can_skip_risk_threshold_and_separate_target_from_success_rate() -> None:
    plan = await preview_interview(
        AsyncMock(spec=AsyncSession),
        answers={
            **BASE,
            "horizon_sessions": 1,
            "success": "close_above",
            "target_pct": 5,
            "min_success_pct": 70,
            "loss_limit_pct": "observe",
        },
    )
    assert plan["ready"]
    assert "至少 70%" in plan["criteria"]
    assert "+5%" in plan["question"]
    assert "触发次数" not in plan["criteria"]
    assert "账面盈利" in str(plan["assumptions"])


@pytest.mark.parametrize(
    "invalid",
    [
        {"symbols": ["000001.SZ"]},
        {"scope": "one", "symbols": ["000001.SZ", "600000.SH"]},
        {"scope": "watchlist", "symbols": ["000001.SZ", "000001.sz"]},
        {"scope": "watchlist", "symbols": [f"{i:06d}.SZ" for i in range(21)]},
        {"scope": "one", "symbols": ["000001.SZ&run=private"]},
        {"horizon_sessions": True},
        {"horizon_sessions": 251},
        {"budget_cny": -10},
        {"target_pct": 5},
        {"loss_limit_pct": 0},
        {"loss_limit_pct": 100},
        {"min_success_pct": 101},
        {"success": "touch", "target_pct": float("inf")},
        {"raw_chat": "private"},
        {"actor": "user:api"},
        {"goal": {"source": {"kind": "document"}}},
    ],
)
async def test_reject_unknown_unsafe_or_invalid_answers(invalid: dict[str, Any]) -> None:
    with pytest.raises(TopicInvalidInputError) as caught:
        await preview_interview(AsyncMock(spec=AsyncSession), answers={**BASE, **invalid})
    assert "private" not in str(caught.value)
