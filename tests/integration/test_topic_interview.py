"""External interview, through MCP to PostgreSQL and back (#640)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from finboard_app.research_audit import (
    ResearchAuditEvent,
    ResearchAuditRecorder,
    configure_research_audit_recorder,
    reset_research_audit_recorder,
)
from finboard_app.research_workspace import workspace_write
from finboard_mcp.audit import AuditRecorder
from finboard_mcp.context import McpAppContext
from finboard_mcp.tools.workspace import call
from finboard_persistence import session_factory
from finboard_persistence.models import (
    BackgroundJobModel,
    ResearchAuditEventModel,
    ResearchRunModel,
    ResearchTopicModel,
)

CREATE = {
    "mode": "draft",
    "answers": {"scope": "one", "symbols": ["000001.SZ"]},
    "idempotency_key": "interview-640",
}
OTHER = {
    "signal": "combined",
    "horizon_sessions": 20,
    "success": "touch",
    "target_pct": 5,
    "check": "close",
    "loss_limit_pct": 4,
    "budget_cny": 34567,
}


@pytest.fixture
def mcp(db_session: AsyncSession) -> Iterator[McpAppContext]:
    engine = db_session.bind
    assert isinstance(engine, AsyncEngine)
    sm = session_factory(engine)
    configure_research_audit_recorder(ResearchAuditRecorder(session_maker=sm))
    try:
        yield cast(
            McpAppContext,
            SimpleNamespace(
                audit=AuditRecorder(),
                session_maker=sm,
                settings=SimpleNamespace(research_docs_dir="docs/research"),
                identity=SimpleNamespace(client_id="MC-interview"),
            ),
        )
    finally:
        reset_research_audit_recorder()


async def ok(mcp: McpAppContext, op: str, **args: Any) -> dict[str, Any]:
    result = await call(mcp, op, args)
    assert result.status == "ok", result.error
    assert isinstance(result.data, dict)
    return result.data


async def test_draft_resume_confirm_revise_and_verify_history(
    mcp: McpAppContext, db_session: AsyncSession
) -> None:
    draft = await ok(mcp, "interview_save", **CREATE)
    topic = draft["topic_id"]
    assert draft["goal"] is None
    assert draft["revision"] == 1
    assert draft["status"] == "draft"
    assert draft["next_question"]["key"] == "signal"
    assert draft["links"][0]["url"] == f"/research/topics?topic={topic}"
    resume = await ok(mcp, "interview_preview", topic_id=topic)
    assert resume["answers"] == CREATE["answers"]
    assert (await ok(mcp, "read", topic_id=topic, view="context"))["next_actions"][0]["action"] == (
        "finboard_topic_interview_preview"
    )
    assert "interview" not in (await ok(mcp, "read"))["items"][0]
    filled = await ok(
        mcp, "interview_save", topic_id=topic, mode="draft", expected_revision=1, answers=OTHER
    )
    assert filled["ready"]
    assert filled["revision"] == 2
    retry = await ok(mcp, "interview_save", **CREATE)
    assert retry["result"] == "idempotent_hit"
    assert retry["revision"] == 2
    assert retry["answers"] == filled["answers"]
    assert "34567" not in str(mcp.audit.records)
    saved = await ok(
        mcp,
        "interview_save",
        topic_id=topic,
        mode="confirm",
        expected_revision=2,
        preview_checksum=filled["preview_checksum"],
    )
    assert saved["status"] == "active"
    assert saved["revision"] == 3
    first = saved["goal"]["source"]
    assert first["kind"] == "interview"
    assert first["version"] == "interview-r3"
    detail = await ok(mcp, "read", topic_id=topic)
    assert detail["interview"]["answers"] == filled["answers"]
    assert detail["goal"] == saved["goal"]
    await ok(
        mcp,
        "write",
        operation="append",
        topic_id=topic,
        idempotency_key="plan-1",
        payload={
            "entry_type": "plan",
            "goal_version": first["version"],
            "objective": "核验数据覆盖",
            "action": "核对声明",
            "rationale": "确认历史区间",
            "outcome": "completed",
            "confidence": "low",
            "branch": "main",
            "source_refs": [first],
        },
    )
    delta = {"scope": "main_board", "success": "net_gain", "budget_cny": None}
    plan = await ok(mcp, "interview_preview", topic_id=topic, answers=delta)
    assert plan["revision"] == 3
    assert plan["ready"]
    assert all(field not in plan["answers"] for field in ("symbols", "target_pct", "budget_cny"))
    revised = await ok(
        mcp,
        "interview_save",
        topic_id=topic,
        mode="confirm",
        expected_revision=3,
        answers=delta,
        preview_checksum=plan["preview_checksum"],
    )
    assert revised["revision"] == 4
    assert revised["result"] == "goal_revised"
    assert revised["goal"]["version"] == "interview-r4"
    for source in (first, revised["goal"]["source"]):
        fact = await ok(mcp, "source", **source)
        assert fact["status"] == "matched"
        assert fact["facts"]["evidence_level"] == "client_declared"
        historical = await ok(mcp, "read", topic_id=topic, entry_id=fact["facts"]["entry_id"])
        assert historical["topic"]["goal"]["source"] == source
    mismatch = await ok(mcp, "source", **{**first, "checksum": "1" * 64})
    assert mismatch["status"] == "checksum_mismatch"
    context = await ok(mcp, "read", topic_id=topic, view="context")
    assert context["goal"] == revised["goal"]
    assert not context["dangling_refs"]
    assert context["interview"]["answers"] == plan["answers"]
    assert len(json.dumps(context, ensure_ascii=False).encode()) < 65536
    for model in (BackgroundJobModel, ResearchRunModel):
        assert await db_session.scalar(select(func.count()).select_from(model)) == 0
    events = (
        await db_session.scalars(
            select(ResearchAuditEventModel).where(
                ResearchAuditEventModel.operation == "topic.interview.save"
            )
        )
    ).all()
    assert len(events) == 5
    assert all(event.outcome == "succeeded" for event in events)
    assert {event.entry_id for event in events if event.entry_id} == {
        receipt["entry_id"] for receipt in (draft, filled, saved, revised)
    }
    assert all(
        event.topic_id == topic and "34567" not in str(event.params_summary) for event in events
    )


async def test_interview_rejections_no_overwrite_and_no_false_source(
    mcp: McpAppContext, db_session: AsyncSession
) -> None:
    draft = await ok(mcp, "interview_save", **CREATE)
    topic = draft["topic_id"]
    plan = await ok(mcp, "interview_preview", topic_id=topic, answers=OTHER)
    confirm = {
        "topic_id": topic,
        "mode": "confirm",
        "expected_revision": 1,
        "answers": OTHER,
        "preview_checksum": plan["preview_checksum"],
    }
    for request, kind in (
        ({**CREATE, "answers": {"scope": "watchlist"}}, "conflict"),
        ({**confirm, "answers": {}}, "invalid_argument"),
        ({**confirm, "answers": {"private": "my-private-input"}}, "invalid_argument"),
        ({**confirm, "answers": {**OTHER, "horizon_sessions": 5}}, "conflict"),
        ({**confirm, "expected_revision": 2}, "conflict"),
    ):
        result = await call(mcp, "interview_save", request)
        assert result.error
        assert result.error.kind == kind
    assert "my-private-input" not in str(mcp.audit.records)
    events = (
        await db_session.scalars(
            select(ResearchAuditEventModel).where(
                ResearchAuditEventModel.operation == "topic.interview.save",
                ResearchAuditEventModel.outcome == "rejected",
            )
        )
    ).all()
    assert len(events) == 5
    assert all("my-private-input" not in str(row.error_summary) for row in events)
    assert (await ok(mcp, "read", topic_id=topic))["revision"] == 1
    bogus = {"version": "v1", "criteria": "x", "source": {"kind": "document", "ref_id": "x.md"}}
    with pytest.raises(ValueError, match="访谈"):
        await workspace_write(
            db_session,
            actor="user:api",
            operation="activate",
            topic_id=topic,
            payload={"goal": bogus},
            expected_revision=1,
        )
    await db_session.rollback()
    active = await ok(mcp, "interview_save", **confirm)
    invalid_review = await call(
        mcp,
        "write",
        {
            "operation": "append",
            "topic_id": topic,
            "idempotency_key": "wrong-review",
            "payload": {
                "entry_type": "review",
                "objective": "不能用访谈替代正式文档",
                "action": "核验",
                "rationale": "文档必须独立",
                "goal_version": active["goal"]["version"],
                "document_ref": active["goal"]["source"],
            },
        },
    )
    assert invalid_review.error
    assert invalid_review.error.kind == "invalid_argument"
    assert "document_ref.kind" in invalid_review.error.message
    with pytest.raises(ValueError, match="访谈"):
        await workspace_write(
            db_session,
            actor="user:api",
            operation="create",
            payload={"title": "forge", "question": "x", "goal": active["goal"]},
        )
    await db_session.rollback()
    with pytest.raises(ValueError, match="访谈"):
        await workspace_write(
            db_session,
            actor="user:api",
            operation="update",
            topic_id=topic,
            payload={"title": "x", "question": "x", "goal": bogus},
            expected_revision=2,
        )
    await db_session.rollback()
    await ok(
        mcp,
        "write",
        operation="transition",
        topic_id=topic,
        expected_revision=2,
        payload={"action": "pause"},
    )
    result = await call(mcp, "interview_save", {**confirm, "expected_revision": 3})
    assert result.error
    assert result.error.kind == "conflict"


async def test_readonly_may_preview_but_cannot_create(
    mcp: McpAppContext, db_session: AsyncSession, readonly_mcp: Callable[[], None]
) -> None:
    readonly_mcp()
    preview = await ok(mcp, "interview_preview", answers=CREATE["answers"])
    assert preview["topic_id"] is None
    denied = await call(mcp, "interview_save", CREATE)
    assert denied.status == "denied"
    assert denied.error
    assert denied.error.kind == "permission_denied"
    assert mcp.audit.records[-1].status == "denied"
    assert await db_session.scalar(select(func.count()).select_from(ResearchTopicModel)) == 0


async def test_audit_failure_rolls_back_new_interview(
    mcp: McpAppContext, db_session: AsyncSession
) -> None:
    class FailingRecorder(ResearchAuditRecorder):
        async def record(self, session: AsyncSession, event: ResearchAuditEvent) -> None:
            raise RuntimeError("audit failed")

        async def record_detached(self, event: ResearchAuditEvent) -> None:
            return None

    configure_research_audit_recorder(FailingRecorder())
    result = await call(mcp, "interview_save", CREATE)
    assert result.error is not None
    assert await db_session.scalar(select(func.count()).select_from(ResearchTopicModel)) == 0
