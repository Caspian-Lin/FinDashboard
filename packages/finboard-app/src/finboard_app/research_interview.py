"""Versioned topic interview for external harnesses. No transcripts or execution."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.research_topic_lifecycle import (
    IdempotencyConflictError,
    IllegalTransitionError,
    TopicInvalidInputError,
    TopicWriteConflictError,
    _revision_conflict,
    allowed_transitions,
)
from finboard_persistence.models import ResearchTopicEntryModel, ResearchTopicModel
from finboard_persistence.research_topic_repo import ResearchTopicRepository, checksum

SCHEMA = "investor_interview_v1"
Symbol = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")]


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    scope: Literal["one", "watchlist", "main_board", "a_shares"] | None = None
    symbols: list[Symbol] | None = Field(default=None, min_length=1, max_length=20)
    signal: Literal["trend", "value", "quality", "combined", "pullback"] | None = None
    horizon_sessions: int | None = Field(default=None, ge=1, le=250)
    success: (
        Literal["net_gain", "touch", "close_above", "close_confirmed", "exit_net_gain"] | None
    ) = None
    target_pct: float | None = Field(default=None, gt=0, le=100)
    check: Literal["close", "intraday", "weekly"] | None = None
    loss_limit_pct: Annotated[float, Field(gt=0, lt=100)] | Literal["observe"] | None = None
    min_success_pct: float | None = Field(default=None, gt=0, le=100)
    budget_cny: int | None = Field(default=None, ge=1, le=100_000_000)


_SCOPE = {
    "one": "一只股票",
    "watchlist": "我的自选股",
    "main_board": "沪深主板",
    "a_shares": "全部 A 股",
}
_SIGNAL = {
    "trend": "价格与成交量趋势",
    "value": "估值相对较低",
    "quality": "盈利质量较好",
    "combined": "综合趋势、估值与盈利质量",
    "pullback": "主板五日跌幅至少 8%,结合市盈率、市净率、换手率与低波动筛选",
}
_SUCCESS = {
    "net_gain": "持有到期扣费后盈利",
    "touch": "期间最高价触及目标",
    "close_above": "到期收盘达到目标",
    "close_confirmed": "观察期内至少一次收盘达到目标",
    "exit_net_gain": "收盘达标或到期后在下一开盘试算退出,扣费后盈利",
}
_TARGET_EVENTS = ("touch", "close_above", "close_confirmed", "exit_net_gain")
_CHECK = {"close": "每天收盘后", "intraday": "交易时段", "weekly": "每周末"}
_QUESTIONS: dict[str, tuple[str, dict[str, str]]] = {
    "scope": ("你想看哪只股票、自己的自选股,还是从一批股票里找机会?", _SCOPE),
    "symbols": ("请告诉我股票代码和所在市场。自选股最多列 20 只。", {}),
    "signal": ("你更想研究什么情况下会涨?也可以综合几个条件。", _SIGNAL),
    "horizon_sessions": ("买入后想观察多少个交易日?可以选 5 天、20 天或 1 到 250 天。", {}),
    "success": ("怎样才算这次判断对了?", _SUCCESS),
    "target_pct": ("希望相对买入价上涨百分之几?例如上涨 5% 就填 5。", {}),
    "check": ("你通常什么时候方便看行情,决定是否手动买卖?", _CHECK),
    "loss_limit_pct": (
        "如果亏损达到百分之几,你会重新评估? 也可以先只看历史上最差的情况。",
        {"observe": "先看风险,暂不设提醒线"},
    ),
}


def _answers(previous: dict[str, Any], patch: dict[str, Any]) -> Answers:
    merged = {**previous, **patch}
    # Changing the question must never silently reuse an unrelated answer.
    if "scope" in patch and patch["scope"] != previous.get("scope") and "symbols" not in patch:
        merged.pop("symbols", None)
    if "success" in patch and patch["success"] not in _TARGET_EVENTS and "target_pct" not in patch:
        merged.pop("target_pct", None)
    if isinstance(merged.get("symbols"), list):
        merged["symbols"] = [
            s.strip().upper() if isinstance(s, str) else s for s in merged["symbols"]
        ]
    try:
        answers = Answers.model_validate(merged)
    except ValidationError as exc:
        fields = sorted(
            {
                str(err["loc"][0]) if err["loc"][0] in Answers.model_fields else "未知字段"
                for err in exc.errors(include_input=False)
            }
        )
        raise TopicInvalidInputError(
            f"请核对访谈答案 {', '.join(fields)}。仅接受约定选项、范围及带市场的六位股票代码"
        ) from None
    if answers.symbols:
        if answers.scope not in {"one", "watchlist"}:
            raise TopicInvalidInputError("指定股票时 scope 须为 one 或 watchlist")
        if answers.scope == "one" and len(answers.symbols) != 1:
            raise TopicInvalidInputError("研究一只股票时须只选一个代码")
        if len(set(answers.symbols)) != len(answers.symbols):
            raise TopicInvalidInputError("自选股代码不能重复")
    if answers.target_pct is not None and answers.success == "net_gain":
        raise TopicInvalidInputError("触价、收盘达标或按目标退出问题才需要 target_pct")
    return answers


def _links(topic_id: str | None, symbols: list[str]) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    if topic_id:
        links.append(
            {"label": "课题记录", "url": "/research/topics?" + urlencode({"topic": topic_id})}
        )
    links.extend(
        {"label": symbol, "url": "/research/symbol?" + urlencode({"symbol": symbol})}
        for symbol in symbols
    )
    links.append({"label": "机会与历史检验", "url": "/research/opportunities"})
    return links


def _opportunity_limits(a: Answers) -> list[str]:
    """Only an eligibility hint. The opportunity tool owns the actual evidence."""
    if a.signal != "pullback":
        return ["主板回撤筛选不能代替其他研究方向。"]
    reasons = []
    if a.scope != "main_board":
        reasons.append("机会检验的股票池是沪深主板。")
    if a.horizon_sessions not in (5, 10, 20):
        reasons.append("机会检验仅覆盖 5、10 或 20 个交易日。")
    if a.success not in ("touch", "close_confirmed", "exit_net_gain"):
        reasons.append("到期收盘或固定持有到期盈利与期间收盘达标退出的口径不同。")
    if a.target_pct is None or not a.target_pct.is_integer() or not 1 <= a.target_pct <= 30:
        reasons.append("机会检验的目标涨幅为 1% 至 30% 的整数。")
    if a.budget_cny is None:
        reasons.append("若需匹配机会检验,请先核对单笔预算,不要代填。")
    elif a.budget_cny > 500_000:
        reasons.append("机会检验的预算范围为 1 至 500000 整元。")
    if a.check == "weekly":
        reasons.append("每周才看盘与逐日确认的检验频次不同。")
    return reasons


def _snapshot(a: Answers) -> dict[str, Any]:
    required = list(_QUESTIONS)
    if a.scope not in {"one", "watchlist"}:
        required.remove("symbols")
    if a.success not in _TARGET_EVENTS:
        required.remove("target_pct")
    missing = [key for key in required if getattr(a, key) is None]
    scope = _SCOPE.get(a.scope or "", "待选股票范围")
    title_scope = a.symbols[0] if a.scope == "one" and a.symbols else scope
    if a.symbols:
        scope = "、".join(a.symbols)
    signal = _SIGNAL.get(a.signal or "", "待定条件")
    horizon = f"{a.horizon_sessions} 个交易日" if a.horizon_sessions else "待定期限"
    success = _SUCCESS.get(a.success or "", "待定达标条件")
    if a.success is None and a.target_pct is not None:
        success = f"目标 +{a.target_pct:g}%,待确认达标口径"
    if a.success in _TARGET_EVENTS:
        target = f"+{a.target_pct:g}%" if a.target_pct else "待定涨幅"
        if a.success == "exit_net_gain":
            success = f"收盘较买入价达到 {target} 或到期后,下一开盘试算退出扣费后盈利"
        else:
            success += f"(相对买入价 {target})"
    check = _CHECK.get(a.check or "", "待定")
    risk = "待定"
    risk_test = ""
    if a.loss_limit_pct == "observe":
        risk = "先看风险,暂不设提醒线"
    elif a.loss_limit_pct is not None:
        risk = f"亏损 {a.loss_limit_pct:g}% 时重新评估"
        risk_test = f"检查「{risk}」的触发次数。"
    question = (
        f"{scope}出现「{signal}」的信号后,买入并观察 {horizon},有多大比例能做到「{success}」?"
    )
    criteria = (
        f"以可买入且走完 {horizon} 的样本统计「{success}」的比例。"
        "同股票持有期重叠只计第一次。对照同范围、同期未触发信号的表现。"
        f"同时列出样本数、未成交和未到期数、区间净收益与最大不利波动。{risk_test}"
        "按时间分开开发期与样本外,报告不确定性和失败案例。"
    )
    if a.min_success_pct is not None:
        criteria += f"核对样本外达标比例是否至少 {a.min_success_pct:g}%。这是待检验的要求。"
    assumptions = [
        "仅研究手动做多。按收盘后已知信息判断,下一交易日开盘尝试买入,买入日计为第 1 天。",
        "单独核对可交易日、停牌、涨跌停、最小买入量、费用与滑点。亏损线只作风险提示。",
        "研究前还需核对历史股票池、冻结行情与财务数据、信号公式和检验区间。数据不足时保留未知。",
    ]
    if a.success == "touch":
        assumptions.append("期间触价只说明日内最高价达到目标,无法证明当时能卖出或扣费后盈利。")
    if a.horizon_sessions == 1:
        assumptions.append(
            "一天内的价格变化单独列示。若到期无法卖出,不得把账面盈利记作已实现收益。"
        )
    if a.check == "weekly":
        assumptions.append("每周末看盘仅在该周最后一个交易日收盘后判断,另列两次查看之间的风险。")
    if a.symbols:
        assumptions.append("用今天选定的股票回看历史有事后选择偏差,结果只适用于该列表。")
    if a.budget_cny is None:
        assumptions.append("未提供单笔预算,暂不判断买入金额是否可行。")
    if a.signal == "pullback":
        assumptions.append(
            "主板回撤的机会检验从买入第 2 日到末日分别统计盘中触价与收盘达标。"
            "收盘达标或到期后按下一开盘试算退出。"
        )
    opportunity_fit = "incomplete"
    if not missing:
        limits = _opportunity_limits(a)
        opportunity_fit = "separate_test" if limits else "check_evidence"
        if a.signal == "pullback":
            assumptions.extend(limits or ["参数范围相符,需另查机会页的实际证据与是否通过验证。"])
    next_question = None
    if missing:
        key = "success" if a.success is None and a.target_pct is not None else missing[0]
        prompt, choices = _QUESTIONS[key]
        if key == "success" and a.target_pct is not None:
            prompt = (
                f"你提到上涨 {a.target_pct:g}%。盘中碰到就算、看收盘价,"
                "还是按这个目标试算退出后看扣费盈利?"
            )
        if a.signal == "pullback" and key == "horizon_sessions":
            prompt = "希望观察多少个交易日? 机会检验支持 5、10、20 天,其他期限可另行研究。"
        if a.signal == "pullback" and key == "target_pct":
            prompt = "希望相对买入价上涨百分之几? 机会检验支持 1 至 30 的整数,例如 5 表示 5%。"
        next_question = {"key": key, "prompt": prompt, "choices": choices}
    return {
        "schema_version": SCHEMA,
        "answers": a.model_dump(exclude_none=True),
        "title": f"{title_scope} · {signal}",
        "question": question,
        "criteria": criteria,
        "opportunity_fit": opportunity_fit,
        "review": {
            "范围": scope,
            "判断条件": signal,
            "观察期": horizon,
            "达标口径": success,
            "看盘时间": check,
            "风险提醒": risk,
            "单笔预算": f"{a.budget_cny:,} 元" if a.budget_cny else "未提供",
            **({"期望达标比例": f"至少 {a.min_success_pct:g}%"} if a.min_success_pct else {}),
            **(
                {
                    "机会检验": "需另行检验"
                    if opportunity_fit == "separate_test"
                    else "待核对实际证据"
                }
                if a.signal == "pullback" and not missing
                else {}
            ),
        },
        "assumptions": assumptions,
        "ready": not missing,
        "missing": missing,
        "next_question": next_question,
    }


def _plan(row: ResearchTopicModel | None, patch: dict[str, Any]) -> dict[str, Any]:
    saved = {}
    if row:
        previous = row.payload.get("interview")
        if not isinstance(previous, dict) or previous.get("schema_version") != SCHEMA:
            raise TopicInvalidInputError("此课题没有兼容的访谈记录,请用 finboard_topic_read 续接")
        saved = previous["answers"]
    return _snapshot(_answers(saved, patch))


def _preview(row: ResearchTopicModel | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    topic_id = row.topic_id if row else None
    base = {
        "topic_id": topic_id,
        "revision": row.revision if row else None,
        "status": row.status if row else None,
    }
    return {
        **base,
        **snapshot,
        "preview_checksum": checksum({**base, "snapshot": snapshot}),
        "links": _links(topic_id, snapshot["answers"].get("symbols", [])),
    }


async def preview_interview(
    session: AsyncSession, *, topic_id: str | None = None, answers: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Read at most one topic. An empty patch resumes its last saved answers."""
    row = await ResearchTopicRepository(session).get(topic_id) if topic_id is not None else None
    return _preview(row, _plan(row, answers or {}))


def _topic(snapshot: dict[str, Any], goal: dict[str, Any] | None = None) -> dict[str, Any]:
    question = snapshot["next_question"]
    return {
        "created_as": "interview",
        "status": "active" if goal else "draft",
        "title": snapshot["title"],
        "question": snapshot["question"],
        "conclusion": "unknown",
        "summary": "访谈目标已记录,尚未检验。" if goal else "访谈草稿,尚未确认。",
        "open_questions": [question["prompt"]] if question else [],
        "next_step": (
            "核对可用数据与检验设计,再另行决定是否执行。"
            if goal
            else (question["prompt"] if question else "请在外部助手核对目标和假设。")
        ),
        "goal": goal,
        "interview": snapshot,
    }


async def _entry(session: AsyncSession, topic_id: str, key: str) -> ResearchTopicEntryModel | None:
    result = await session.execute(
        select(ResearchTopicEntryModel).where(
            ResearchTopicEntryModel.topic_id == topic_id,
            ResearchTopicEntryModel.idempotency_key == key,
        )
    )
    return result.scalar_one_or_none()


async def _draft(
    repo: ResearchTopicRepository, actor: str, key: str, answers: dict[str, Any]
) -> tuple[ResearchTopicModel, str]:
    if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", key):
        raise TopicInvalidInputError("新建草稿须提供不含个人信息的幂等键(1 至 128 个英文标识字符)")
    snapshot = _snapshot(_answers({}, answers))
    if not snapshot["answers"]:
        raise TopicInvalidInputError("请至少记录一项答案后再建草稿")
    existing = await repo.find_by_idempotency_key(key)
    if existing is None:
        try:
            async with repo.session.begin_nested():
                created = await repo.create(
                    _topic(snapshot), actor, status="draft", idempotency_key=key
                )
            return created, "draft_created"
        except IntegrityError:
            existing = await repo.find_by_idempotency_key(key)
            if existing is None:
                raise
    # Match the original request even if a later interview has changed the draft.
    first = await _entry(repo.session, existing.topic_id, "initial-draft")
    initial = first.payload.get("topic") if first else None
    original = initial.get("interview") if isinstance(initial, dict) else None
    if (
        not isinstance(original, dict)
        or original.get("schema_version") != SCHEMA
        or original.get("answers") != snapshot["answers"]
    ):
        raise IdempotencyConflictError(key)
    return existing, "idempotent_hit"


async def save_interview(
    session: AsyncSession,
    *,
    actor: str,
    mode: str | None,
    answers: dict[str, Any] | None = None,
    topic_id: str | None = None,
    expected_revision: int | None = None,
    idempotency_key: str | None = None,
    preview_checksum: str | None = None,
) -> dict[str, Any]:
    """Write inside workspace_write's audit transaction, never schedule research."""
    repo = ResearchTopicRepository(session)
    patch = answers or {}
    if mode not in ("draft", "confirm") or (preview_checksum is not None and mode == "draft"):
        raise TopicInvalidInputError("草稿用 draft,核对完成后用 confirm 并附预览摘要")
    if topic_id is None:
        if mode != "draft" or expected_revision is not None or not idempotency_key:
            raise TopicInvalidInputError("首次保存请用 draft 并提供 idempotency_key")
        row, result = await _draft(repo, actor, idempotency_key, patch)
    else:
        if expected_revision is None or idempotency_key is not None:
            raise TopicInvalidInputError("续填请提供 expected_revision,无需重复幂等键")
        row = await repo.get(topic_id, lock=True)
        if row.revision != expected_revision:
            raise _revision_conflict(
                row, expected=expected_revision, incoming={}, changed_fields=["interview"]
            )
        if row.status != "draft" and not (row.status == "active" and mode == "confirm"):
            raise IllegalTransitionError(
                current=row.status,
                allowed=allowed_transitions(row.status),
                action=f"interview_{mode}",
            )
        snapshot = _plan(row, patch)
        if mode == "confirm":
            if not snapshot["ready"] or not preview_checksum:
                raise TopicInvalidInputError("请先补齐答案并回显完整预览,待用户确认后提交预览摘要")
            if preview_checksum != _preview(row, snapshot)["preview_checksum"]:
                raise TopicWriteConflictError(
                    "答案或预览已变化,请重新展示并确认", detail={"code": "interview_preview_drift"}
                )
        if row.payload["interview"] == snapshot and (mode == "draft" or row.status == "active"):
            result = "unchanged"
        elif mode == "draft":
            if not snapshot["answers"]:
                raise TopicInvalidInputError("草稿至少保留一项答案")
            row = await repo.update(topic_id, _topic(snapshot), expected_revision, actor)
            result = "draft_updated"
        else:
            version = f"interview-r{row.revision + 1}"
            source = {
                "kind": "interview",
                "ref_id": topic_id,
                "version": version,
                "checksum": checksum(snapshot),
            }
            goal = {"version": version, "criteria": snapshot["criteria"], "source": source}
            data = _topic(snapshot, goal)
            if row.status == "draft":
                row = await repo.apply_transition(
                    row,
                    target="active",
                    action="activate",
                    reason="外部助手声明已确认访谈目标",
                    actor=actor,
                    payload_updates=data,
                )
                result = "activated"
            else:
                row = await repo.update(topic_id, data, expected_revision, actor)
                result = "goal_revised"
    stored = row.payload.get("interview")
    if not isinstance(stored, dict):
        raise TopicInvalidInputError("无法读取访谈记录")
    receipt = {**_preview(row, stored), "goal": row.payload.get("goal"), "result": result}
    if result not in {"unchanged", "idempotent_hit"}:
        # Tie the audit receipt to the exact immutable entry shown on the
        # timeline. This is a single lookup on (topic_id, idempotency_key).
        key = (
            "initial-draft"
            if row.revision == 1
            else (f"draft-{row.revision}" if row.status == "draft" else f"goal-{row.revision}")
        )
        entry = await _entry(session, row.topic_id, key)
        if entry is None:
            raise RuntimeError("访谈历史记录缺失")
        receipt["entry_id"] = entry.entry_id
    return receipt


async def interview_fact(
    session: AsyncSession, topic_id: str, version: str | None, digest: str | None
) -> dict[str, Any]:
    """Verify the immutable *historical* snapshot, not today's mutable topic."""
    match = re.fullmatch(r"interview-r([1-9][0-9]*)", version or "")
    if not match or not digest:
        raise TopicInvalidInputError("核验访谈须提供目标版本与完整 checksum")
    entry = await _entry(session, topic_id, f"goal-{match[1]}")
    if entry is None or entry.payload.get("entry_type") != "goal":
        return {"status": "missing"}
    topic = entry.payload.get("topic")
    if not isinstance(topic, dict):
        return {"status": "missing"}
    snapshot = topic.get("interview")
    goal = topic.get("goal") or {}
    if (
        not isinstance(snapshot, dict)
        or not isinstance(goal, dict)
        or goal.get("version") != version
    ):
        return {"status": "missing"}
    actual = checksum(snapshot)
    valid = (
        actual == digest
        and entry.checksum == checksum(entry.payload)
        and goal.get("source")
        == {"kind": "interview", "ref_id": topic_id, "version": version, "checksum": actual}
    )
    return {
        "status": "matched" if valid else "checksum_mismatch",
        "facts": {
            "topic_id": topic_id,
            "entry_id": entry.entry_id,
            "version": version,
            "checksum": actual,
            "evidence_level": "client_declared",
            "notice": "外部助手声明已与用户核对。摘要只验证当时归档的目标,不代表研究结论。",
        },
    }
