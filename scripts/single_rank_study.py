"""Reproduce #647 from immutable local releases. Never overwrite prior evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

import numpy as np

from finboard_backtest.single_account import INITIAL, Ledger, Row
from finboard_backtest.single_durability import Durable, income_rule
from finboard_backtest.single_market import ANCHORS, Market, load_market
from finboard_backtest.single_rank import RULES, Rule

VERSION = "single_rank_647_v1"
DEV = ("2016-01-01", "2020-12-31")
VALID = ("2021-01-01", "2023-12-29")
TEST = ("2024-01-01", "2026-11-27")
RULE_HASH = hashlib.sha256(
    json.dumps([asdict(r) for r in RULES], ensure_ascii=False).encode()
).hexdigest()


def evaluate_pair(
    m: Market, r: Rule, window: tuple[str, str], *, baseline: bool = False
) -> tuple[Ledger, Row]:
    base = Ledger(m, r, baseline=baseline).run(*window)
    stress = Ledger(m, r, pressure=2, baseline=baseline).run(*window)
    record = base.stats()
    stressed = stress.stats()
    record.update(
        stress_return=stressed["total_return"],
        stress_win_rate=stressed["win_rate"],
        stress_issues=stressed["issues"],
        stress_closed=stressed["closed"],
    )
    return base, record


def eligible(s: Row) -> bool:
    return bool(
        s["closed"] >= 30
        and (s["win_rate"] or 0) > 0.5
        and s["total_return"] > 0
        and s["stress_return"] > 0
        and s["max_drawdown"] <= 0.25
        and not s["issues"]
        and not s["stress_issues"]
    )


def priority(s: Row) -> tuple[bool, float]:
    def clip(x: float) -> float:
        return max(-1.0, min(1.0, x))

    return (
        eligible(s),
        4 * ((s["win_rate"] or 0) - 0.5)
        + clip(s["total_return"])
        + clip(s["stress_return"])
        - s["max_drawdown"],
    )


def compare(m: Market) -> Row:
    report: Row = {
        "version": VERSION,
        "anchors": ANCHORS,
        "rules": RULE_HASH,
        "development": [],
        "validation": [],
    }
    for name, window in (("development", DEV), ("validation", VALID)):
        for r in RULES:
            _, s = evaluate_pair(m, r, window)
            code = Ledger(m, r, baseline=True).run(*window).stats()
            s.update(code_return=code["total_return"], code_win_rate=code["win_rate"])
            print(
                name,
                r.key,
                s["closed"],
                " ".join(
                    f"{(s[k] or 0):.2%}"
                    for k in (
                        "win_rate",
                        "total_return",
                        "stress_return",
                        "max_drawdown",
                        "code_return",
                    )
                ),
                len(s["issues"]),
                flush=True,
            )
            report[name].append(s)
    chosen = max(report["validation"], key=priority)
    report.update(selected=chosen["id"], validation_passed=eligible(chosen))
    print("frozen", report["selected"], report["validation_passed"], flush=True)
    return report


def locked(prior: Row) -> Rule:
    # Only the original pre-reveal choice can address the inspected window.
    encoded = json.dumps(prior, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    if hashlib.sha256(encoded.encode()).hexdigest() != (
        "7cd4a55cabcb390c202409ac208a00cf75900d19c49229602a0aa24b68559070"
    ):
        raise ValueError("single_rank_invalid_selection")
    rows = prior["validation"]
    selected = max(rows, key=priority)
    if (
        prior["anchors"] != ANCHORS
        or prior["version"] != VERSION
        or prior["rules"] != RULE_HASH
        or [s["id"] for s in rows] != [r.key for r in RULES]
        or any(s["end"] != VALID[1] for s in rows)
        or prior["selected"] != selected["id"]
        or prior["validation_passed"] != eligible(selected)
    ):
        raise ValueError("single_rank_invalid_selection")
    return next(r for r in RULES if r.key == prior["selected"])


def matched(ledger: Ledger) -> Row:
    """Recreate the first code with identical decision date and spendable cash."""
    m = ledger.market
    count = won = code_won = same = 0
    difference = 0.0
    gaps = 0
    for trade in ledger.trades:
        day = int(m.days.searchsorted(np.datetime64(trade["day"])))
        shadow: Ledger
        if isinstance(ledger, Durable):
            shadow = Durable(
                m, ledger.rule, baseline=True, cash=trade["cash_before"], extend=ledger.extend
            )
        else:
            shadow = Ledger(m, ledger.rule, baseline=True, cash=trade["cash_before"])
        shadow.step(day)
        other = shadow.trades[0]
        if trade["pool"] != other["pool"]:
            raise ValueError("single_rank_not_same_pool")
        if trade["top"][0]["symbol"] == other["top"][0]["symbol"]:
            same += 1
        for t in range(day + 1, len(m.days)):
            shadow.step(t)
            if other["status"] not in ("awaiting_open", "open"):
                break
        if shadow.issues:
            gaps += 1
            continue
        if trade["status"] == other["status"] == "closed":
            count += 1
            won += int(trade["profit"] > 0)
            code_won += int(other["profit"] > 0)
            difference += trade["profit"] - other["profit"]
    return {
        "paired": count,
        "excluded": len(ledger.trades) - count,
        "issues": gaps,
        "same_pick": same,
        "rank_wins": won,
        "code_wins": code_won,
        "mean_profit_delta": round(difference / count, 2) if count else None,
    }


def evidence(m: Market, prior: Row) -> Row:
    r = locked(prior)
    picked, s = evaluate_pair(m, r, TEST)
    _, b = evaluate_pair(m, r, TEST, baseline=True)
    return summarize(picked, s, b, prior["validation_passed"], prior["validation"])


def summarize(picked: Ledger, s: Row, b: Row, passed: bool, validation: list[Row]) -> Row:
    r, m = picked.rule, picked.market
    pairs = matched(picked)
    failed = {
        "unstable": not passed,
        "small_sample": s["closed"] < 200,
        "win_rate": (s["win_rate"] or 0) < 0.55,
        "negative_return": s["total_return"] <= 0,
        "mean_net": (s["mean_net"] or 0) <= 0,
        "drawdown": s["max_drawdown"] > 0.20,
        "stress": s["stress_return"] <= 0,
        "confidence": not s["win_ci"] or s["win_ci"][0] <= 0.5,
        "baseline": s["total_return"] <= b["total_return"],
        "relative_win": b["win_rate"] is None or (s["win_rate"] or 0) - b["win_rate"] < 0.03,
        "data_quality": bool(
            s["issues"]
            or b["issues"]
            or s["stress_issues"]
            or b["stress_issues"]
            or pairs["issues"]
        ),
    }
    gaps = [k for k, v in failed.items() if v]
    return {
        "version": VERSION,
        "anchors": ANCHORS,
        "rules": RULE_HASH,
        "verified": False,
        "budget": INITIAL,
        "sessions": r.sessions,
        "target_pct": r.target,
        "factors": r.factors(),
        "selected": s,
        "baseline": {**b, "name": "同规则按代码首只", "en": "First code in same screen"},
        "paired": pairs,
        "validation": validation,
        "trades": picked.trades,
        "equity": picked.equity,
        "latest": picked.last(),
        "gaps": [*gaps, "fresh_oos"],
        "historical_passed": not gaps,
        "quality": "warnings",
        "stocks": len(m.codes),
        "policy": f"{r.name}。基础池至少 100 只且近 20 日上涨的占一半以上。股息率至少 2%、20 日波动低于 3% 的候选不少于 20 只。收盘排名选第一。次日开盘试算,跳空超过 3% 不买,买不到不递补。收盘确认或到期后下一开盘尝试退出。",
        "policy_en": f"{r.en}. At least 100 eligible stocks, half up over 20 days. At least 20 with dividend yield ≥2% and 20-day volatility below 3%. Take the top score only. Skip opening gaps above 3% in either direction. Exit at the next open after confirmation or expiry.",
    }


def carry_report(m: Market, *, continuous: bool = False) -> Row:
    """Use the same fixed rule and preserve the early account across calendar years."""
    end = TEST[1] if continuous else VALID[1]
    if str(m.days[-1]) != end:
        raise ValueError("single_duration_locked")
    rule = income_rule()

    def replay(*, baseline: bool = False) -> tuple[Durable, Row]:
        primary = Durable(m, rule, baseline=baseline, extend=True)
        primary.run("2018-01-01", end)
        stress = (
            Durable(m, rule, baseline=baseline, pressure=2, extend=True)
            .run("2018-01-01", end)
            .stats()
        )
        return primary, {
            **primary.stats(),
            "id": "D",
            "stress_return": stress["total_return"],
            "stress_win_rate": stress["win_rate"],
            "stress_issues": stress["issues"],
            "stress_closed": stress["closed"],
        }

    led, s = replay()
    _, b = replay(baseline=True)
    report = summarize(led, s, b, False, [])
    spec = {"rule": asdict(rule), "max_extensions": 2, "protocol": "duration_647_carry"}
    report.update(
        version="single_carry_647_v1",
        rules=hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest(),
        policy="过去三年均有现金分红且每年末股息率至少 2%，当前至少 3%，市值至少 200 亿元，股息率乘市盈率不超过 80%。至少 5 只可比。空仓选第一名，次日开盘跳空超过 3% 放弃，不递补。满 20 日未达标且仍排第一可延长 20 日，最多两次。目标收盘确认或不再延长后下一开盘尝试卖出。",  # noqa: RUF001 - localized report copy
        policy_en="Cash dividends in each of three prior years with year-end yields ≥2%, yield now ≥3%, cap ≥¥20bn and yield × P/E ≤80%. At least five candidates. Top rank only, skip opening gaps over 3%. If still first at expiry and target unconfirmed, extend up to twice by 20 sessions. Attempt to exit at the next open after confirmation or final expiry.",  # noqa: RUF001 - localized report copy
    )
    return report


def continuous_report(m: Market, early: Row) -> Row:
    result = carry_report(m, continuous=True)
    if result["equity"][: len(early["equity"])] != early["equity"] or any(
        result["trades"][i] != row
        for i, row in enumerate(early["trades"])
        if row["status"] == "closed"
    ):
        raise ValueError("single_history_drift")
    result["early"] = early["selected"]
    result["watch"] = watch(m)
    return result


def watch(m: Market) -> Row:
    if str(m.days[-1]) != TEST[1]:
        raise ValueError("single_snapshot_day")
    ledger = Durable(m, income_rule(), extend=True)
    ledger.step(len(m.days) - 1)
    return {**ledger.last(), "budget": INITIAL, "verified": False, "empty_start": True}


def save(path: Path, report: Row) -> None:
    raw = json.dumps(report, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(raw + "\n")


def financial(m: Market, root: Path) -> Row:
    from finboard_backtest.single_financial import FINANCIAL_ID, FINANCIAL_SHA, with_financials
    from finboard_backtest.single_rank import FINANCIAL_RULES

    augmented = with_financials(m, root)
    results = []
    for rule in FINANCIAL_RULES:
        window = (DEV[0], VALID[1])
        ledger, stats = evaluate_pair(augmented, rule, window)
        _, code = evaluate_pair(augmented, rule, window, baseline=True)
        results.append(
            {"rule": asdict(rule), "account": stats, "baseline": code, "paired": matched(ledger)}
        )
        print(
            rule.key,
            stats["closed"],
            stats["win_rate"],
            stats["total_return"],
            stats["stress_return"],
            stats["max_drawdown"],
            code["total_return"],
            flush=True,
        )
    return {
        "version": "announced_financials_v1",
        "verified": False,
        "anchors": {**ANCHORS, FINANCIAL_ID: FINANCIAL_SHA},
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--selection", type=Path)
    mode.add_argument("--financial", action="store_true")
    mode.add_argument("--learning", action="store_true")
    mode.add_argument("--durability", action="store_true")
    mode.add_argument("--extend", action="store_true")
    mode.add_argument("--carry-report", action="store_true")
    mode.add_argument("--continuous", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    prior = None
    if args.selection:
        prior = json.loads(args.selection.read_text(encoding="utf-8"))
        locked(prior)
    end = TEST[1] if prior else VALID[1]
    market = load_market(args.root, date.fromisoformat(end))
    if args.carry_report or args.continuous:
        report = carry_report(market)
        del market
        snapshot = load_market(args.root, date.fromisoformat(TEST[1]))
        if args.continuous:
            report = continuous_report(snapshot, report)
        else:
            report["watch"] = watch(snapshot)
        save(args.output, report)
        return
    if args.durability or args.extend:
        from finboard_backtest.single_durability import durability

        save(args.output, durability(market, extend=args.extend))
        return
    if args.learning:
        from finboard_backtest.single_learning import learning

        save(args.output, learning(market))
        return
    if args.financial:
        save(args.output, financial(market, args.root))
        return
    result = evidence(market, prior) if prior else compare(market)
    save(args.output, result)


if __name__ == "__main__":
    main()
