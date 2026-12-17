"""Cross-sectional ranking for the single-position study. No access to a future row."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import numpy as np

from .opportunity_data import Vector
from .single_market import BARS, Market

LABELS = {
    "prior_pressure": ("前期换手加权收盘强度或改善", "Prior turnover-weighted close strength or change"),
    "activity": ("换手放大或回踩缩量", "Turnover expansion or contraction on retest"),
    "setup": ("相对前高或突破价", "Position vs prior high or breakout"),
    "prior_move": ("中期涨幅或超跌幅度", "Medium-term return or pullback"),
    "floor": ("过去三年末最低股息率", "Lowest yield across three year-ends"),
    "drawdown": ("半年回撤较低", "Lower six-month drawdown"),
    "downside": ("下行风险较低", "Lower downside deviation"),
    "learned": ("历史盈利与收益分", "Fitted win and return scores"),
    "roe": ("单季净资产回报", "Quarterly ROE"),
    "growth": ("收入同比", "Revenue growth"),
    "profit_growth": ("利润同比", "Earnings growth"),
    "cash_ratio": ("每股经营现金流与盈利之比", "Cash earnings coverage"),
    "solvency": ("低负债", "Low leverage"),
    "value": ("低市盈率", "Low P/E"),
    "book": ("低市净率", "Low P/B"),
    "quality": ("盈利能力代理", "P/B divided by P/E"),
    "defense": ("低波动", "Low volatility"),
    "risk": ("高波动", "High volatility"),
    "day_gain": ("当日涨幅", "Daily gain"),
    "quiet": ("低换手", "Low turnover"),
    "small": ("较小市值", "Smaller cap"),
    "large": ("较大市值", "Larger cap"),
    "yield": ("股息率", "Dividend yield"),
    "drop": ("五日回撤", "Five-day pullback"),
    "dry": ("缩量换手", "Turnover contraction"),
    "recover": ("收盘位置", "Close location"),
    "intraday": ("日内跌幅", "Intraday decline"),
    "deep": ("二十日回撤", "20-day pullback"),
}


@dataclass(frozen=True)
class Rule:
    key: str
    name: str
    en: str
    weights: dict[str, int]
    sessions: int = 10
    target: int = 5

    def __post_init__(self) -> None:
        if (
            sum(self.weights.values()) != 100
            or not self.weights.keys() <= LABELS.keys()
            or min(self.weights.values()) <= 0
        ):
            raise ValueError("single_bad_weights")

    def factors(self) -> list[dict[str, Any]]:
        return [
            {"name": LABELS[k][0], "en": LABELS[k][1], "weight": w} for k, w in self.weights.items()
        ]


ROUND1 = (
    Rule(
        "F",
        "深跌价值修复",
        "Deep value pullback",
        {"value": 25, "quality": 20, "defense": 25, "quiet": 15, "recover": 15},
    ),
    Rule(
        "G",
        "回撤后企稳",
        "Stabilizing pullback",
        {"quality": 20, "drop": 25, "recover": 25, "defense": 15, "dry": 15},
    ),
    Rule(
        "H",
        "缩量回撤",
        "Contracting turnover",
        {"dry": 30, "value": 20, "quiet": 15, "recover": 15, "deep": 20},
    ),
    Rule(
        "I",
        "股息防御",
        "Dividend defense",
        {"yield": 35, "quality": 15, "defense": 25, "value": 15, "drop": 10},
    ),
    Rule(
        "J",
        "低关注与市值",
        "Low attention & size",
        {"small": 35, "quiet": 25, "defense": 15, "value": 10, "recover": 15},
    ),
    Rule(
        "K",
        "普跌修复",
        "Broad pullback",
        {"drop": 20, "quality": 20, "defense": 20, "recover": 20, "dry": 20},
    ),
)


ROUND2 = (
    Rule("L", "深跌有足够可比股", "Crowded deep pullback", ROUND1[0].weights),
    Rule(
        "M",
        "普跌后回暖",
        "Recovery after a selloff",
        {"quality": 20, "defense": 25, "small": 20, "quiet": 20, "book": 15},
    ),
    Rule(
        "N",
        "宽度过滤的低关注股",
        "Quiet stocks with market breadth",
        {"small": 40, "quiet": 30, "quality": 10, "defense": 10, "value": 10},
        20,
        5,
    ),
    Rule(
        "O",
        "市场转强与股息",
        "Market breadth and dividends",
        {"yield": 25, "quality": 25, "defense": 20, "small": 15, "quiet": 15},
        20,
        5,
    ),
    Rule(
        "P",
        "短期日内超跌",
        "Intraday pressure",
        {"intraday": 30, "quiet": 25, "quality": 20, "small": 15, "defense": 10},
        2,
        3,
    ),
    Rule(
        "Q",
        "换手收缩与市场宽度",
        "Breadth and turnover contraction",
        {"quiet": 25, "dry": 15, "small": 30, "quality": 15, "deep": 15},
        5,
        3,
    ),
)


ROUND3 = (
    Rule(
        "R",
        "大盘红利与低波动",
        "Large dividend and low risk",
        {"large": 25, "yield": 25, "defense": 25, "value": 15, "quality": 10},
        20,
        5,
    ),
    Rule(
        "S",
        "盈利覆盖与回撤",
        "Covered dividends on a dip",
        {"yield": 25, "quality": 20, "drop": 25, "large": 15, "defense": 15},
        10,
        5,
    ),
    Rule(
        "T",
        "低估值大盘防御",
        "Defensive large value",
        {"large": 30, "book": 25, "value": 20, "defense": 15, "yield": 10},
        20,
        3,
    ),
    Rule(
        "U",
        "普跌后的大盘股",
        "Large stocks after stress",
        {"large": 30, "quality": 20, "yield": 15, "defense": 20, "recover": 15},
        10,
        5,
    ),
    Rule(
        "V",
        "高质量低换手",
        "Earnings and low turnover",
        {"quality": 30, "defense": 20, "large": 25, "quiet": 15, "yield": 10},
        20,
        5,
    ),
    Rule(
        "W",
        "分红与价格企稳",
        "Dividend stabilization",
        {"yield": 30, "large": 20, "book": 15, "quiet": 15, "defense": 20},
        15,
        4,
    ),
)
RULES = (*ROUND1, *ROUND2, *ROUND3)


FINANCIAL_RULES = (
    Rule(
        "E1",
        "新披露双增长",
        "Announced growth",
        {"growth": 20, "profit_growth": 20, "roe": 20, "value": 20, "quiet": 20},
        10,
        5,
    ),
    Rule(
        "E2",
        "低债与盈利兑现",
        "Earnings backed by cash",
        {"solvency": 20, "cash_ratio": 20, "roe": 25, "defense": 20, "value": 15},
        20,
        5,
    ),
    Rule(
        "E3",
        "盈利质量与大盘股息",
        "Quality large dividends",
        {"roe": 20, "large": 30, "yield": 25, "defense": 15, "value": 10},
        20,
        5,
    ),
    Rule(
        "E4",
        "财报改善与市场宽度",
        "Breadth with earnings growth",
        {"growth": 15, "profit_growth": 15, "roe": 15, "small": 25, "quiet": 15, "defense": 15},
        10,
        5,
    ),
)


def percentile(values: Vector) -> Vector:
    """Midranks share points. A singleton and an all-tied field are neutral."""
    n = len(values)
    if n <= 1:
        return np.full(n, 0.5)
    ordered = np.sort(values)
    lo = ordered.searchsorted(values)
    hi = ordered.searchsorted(values, side="right")
    return np.asarray((lo + hi - 1) / (2 * (n - 1)))


def scores(columns: dict[str, Vector], rule: Rule) -> Vector:
    return np.column_stack([percentile(columns[k]) * w for k, w in rule.weights.items()])


def rank_order(points: Vector, codes: Vector) -> Vector:
    """The weighted midranks share denominator 2 * (n - 1). Compare integer sums."""
    units = np.rint(points * (2 * max(len(points) - 1, 1))).astype(np.int64)
    return np.lexsort((codes, -units.sum(axis=1)))


@dataclass(frozen=True, slots=True)
class RankSignal:
    symbol: str
    link: str
    price: float
    fields: dict[str, float]


def rank_signals(
    signals: list[RankSignal], rule: Rule, *, baseline: bool = False
) -> list[dict[str, Any]]:
    if not signals:
        return []
    values = {k: np.array([s.fields[k] for s in signals]) for k in rule.weights}
    if not all(np.isfinite(v).all() for v in values.values()):
        raise ValueError("opportunity_invalid_rank_input")
    points = scores(values, rule)
    totals = points.sum(axis=1)
    order = (
        np.arange(len(signals))
        if baseline
        else rank_order(points, np.array([s.symbol for s in signals]))
    )
    return [
        {
            "symbol": signals[j].symbol,
            "close": signals[j].price,
            "link": signals[j].link,
            "score": round(float(totals[j]), 6),
            "parts": np.round(points[j], 6).tolist(),
        }
        for j in order[:3]
    ]


def basic_pool(
    row: dict[str, Vector], cash: float, pressure: int, *, min_turnover: float = 0.002
) -> Vector:
    c = row["close"]
    pe = row["pe"]
    pb = row["pb"]
    risk = row["risk"]
    turn = row["turnover"]
    gross = c * 100
    return (
        row["eligible"]
        & row["tradable"]
        & np.isfinite(risk)
        & (c >= 3)
        & (gross + pressure * (np.maximum(5, gross * 0.0003) + gross * 0.00101) <= cash)
        & (pe > 0)
        & (pe <= 40)
        & (pb > 0)
        & (pb <= 5)
        & (turn >= min_turnover)
        & (turn <= 0.10)
    )


def candidates(row: dict[str, Vector], cash: float, rule: Rule, pressure: int) -> Vector:
    pe = row["pe"]
    pb = row["pb"]
    risk = row["risk"]
    ret = row["ret5"]
    turn = row["turnover"]
    base = basic_pool(
        row,
        cash,
        pressure,
        min_turnover=0.0002 if rule in ROUND3 or rule in FINANCIAL_RULES else 0.002,
    )
    cheap = (risk <= 0.025) & (pe <= 25)
    key = rule.key
    if key == "F":
        pick = (ret <= -0.08 + 1e-12) & cheap
    elif key == "G":
        pick = (ret <= -0.05) & (row["recovery"] >= 0.5)
    elif key == "H":
        pick = (ret <= -0.03) & (row["turn_ratio"] < 0.8)
    elif key == "I":
        pick = cheap & (row["yield_ttm"] > 0.025) & (ret < 0)
    elif key == "J":
        pick = (turn < 0.02) & (ret < 0) & (risk <= 0.03)
    elif key == "K":
        if base.sum() < 100 or (base & (ret <= -0.05)).sum() < 0.15 * base.sum():
            return np.empty(0, dtype=int)
        pick = (ret <= -0.05) & (row["recovery"] >= 0.35)
    elif rule in FINANCIAL_RULES:
        if base.sum() < 100:
            return np.empty(0, dtype=int)
        if key == "E1":
            pick = (
                (row["age"] < 10)
                & (row["growth"] > 0.10)
                & (row["profit_growth"] > 0.20)
                & (row["roe"] > 0.02)
            )
        elif key == "E2":
            pick = (
                (row["cash_ratio"] >= 1)
                & (row["solvency"] >= -0.5)
                & (row["roe"] > 0.02)
                & (risk < 0.025)
            )
        elif key == "E3":
            pick = (
                (row["cap"] >= 50e9)
                & (row["yield_ttm"] >= 0.025)
                & (row["roe"] > 0.02)
                & (row["profit_growth"] >= 0)
                & (risk <= 0.025)
            )
        else:
            if (base & (row["ret20"] > 0)).sum() < 0.55 * base.sum():
                return np.empty(0, dtype=int)
            pick = (
                (row["growth"] > 0.05)
                & (row["profit_growth"] > 0.1)
                & (row["roe"] > 0.02)
                & (turn <= 0.02)
                & (risk <= 0.025)
            )
        if (base & pick).sum() < 5:
            return np.empty(0, dtype=int)
    elif rule in ROUND3:
        # Large issuers turn over a smaller fraction of outstanding shares.
        cap = row["cap"]
        div = row["yield_ttm"]
        covered = (div > 0) & (div * pe <= 0.8)
        liquid = (cap >= 20e9) & (turn <= 0.03) & (risk <= 0.025)
        if base.sum() < 100:
            return np.empty(0, dtype=int)
        if key == "R":
            pick = liquid & covered & (div >= 0.02)
        elif key == "S":
            pick = liquid & covered & (ret <= -0.02)
        elif key == "T":
            pick = liquid & (pb <= 1.5) & (pe <= 15) & (div >= 0.02)
        elif key == "U":
            if (base & (ret <= -0.05)).sum() < 0.25 * base.sum():
                return np.empty(0, dtype=int)
            pick = liquid & (ret < 0)
        elif key == "V":
            pick = (
                liquid & (pb / np.where(pe > 0, pe, np.nan) >= 0.12) & (turn <= 0.01) & (ret < 0.03)
            )
        else:
            pick = liquid & covered & (div >= 0.03) & (row["day_move"] > 0) & (ret < 0.02)
        if (base & pick).sum() < 5:
            return np.empty(0, dtype=int)
    elif key == "L":
        pick = (ret <= -0.08 + 1e-12) & cheap
        if (base & pick).sum() < 15:
            return np.empty(0, dtype=int)
    else:
        if base.sum() < 100:
            return np.empty(0, dtype=int)
        broad = (base & (row["ret20"] > 0)).sum() / base.sum()
        rise = (base & (row["day_move"] > 0)).sum() / base.sum()
        if key == "M":
            pick = (ret <= -0.04) & (rise >= 0.55) & (broad <= 0.35)
        elif key == "N":
            pick = (turn < 0.02) & (risk < 0.03) & (broad > 0.55) & (ret < 0.03)
        elif key == "O":
            pick = (row["yield_ttm"] >= 0.02) & (broad >= 0.5) & (risk < 0.03)
        elif key == "P":
            pick = (row["day_move"] < -0.01) & (broad >= 0.5) & (ret > -0.08)
        elif key == "Q":
            pick = (row["turn_ratio"] < 0.85) & (risk < 0.03) & (broad >= 0.6)
        else:
            raise ValueError("single_unknown_rule")
        if (base & pick).sum() < 20:
            return np.empty(0, dtype=int)
    return np.flatnonzero(base & pick)


def candidate_scores(
    m: Market,
    i: int,
    cash: float,
    rule: Rule,
    pressure: int,
) -> tuple[Vector, Vector] | None:
    row = {k: v[i] for k, v in m.data.items()}
    idx = candidates(row, cash, rule, pressure)
    if not len(idx):
        return None
    with np.errstate(invalid="ignore", divide="ignore"):
        fields = {
            "value": -row["pe"],
            "book": -row["pb"],
            "quality": row["pb"] / row["pe"],
            "defense": -row["risk"],
            "quiet": -row["turnover"],
            "small": -row["cap"],
            "large": row["cap"],
            "yield": row["yield_ttm"],
            "drop": -row["ret5"],
            "dry": -row["turn_ratio"],
            "recover": row["recovery"],
            "intraday": -row["day_move"],
            "deep": -row["ret20"],
        }
    if rule in FINANCIAL_RULES:
        fields.update({k: row[k] for k in rule.weights if k not in fields})
    for k in rule.weights:
        idx = idx[np.isfinite(fields[k][idx])]
    if not len(idx):
        return None
    return idx, scores({k: fields[k][idx] for k in rule.weights}, rule)


def choose(
    m: Market, i: int, cash: float, rule: Rule, pressure: int, *, baseline: bool = False
) -> tuple[int, int, list[dict[str, Any]]] | None:
    candidates_and_scores = candidate_scores(m, i, cash, rule, pressure)
    if candidates_and_scores is None:
        return None
    idx, parts = candidates_and_scores
    totals = parts.sum(axis=1)
    order = (
        np.arange(len(idx))
        if baseline
        else rank_order(parts, np.array([m.codes[sid] for sid in idx]))
    )
    top = []
    for j in order[:3]:
        sid = int(idx[j])
        symbol = m.codes[sid]
        top.append(
            {
                "symbol": symbol,
                "score": round(float(totals[j]), 6),
                "parts": [round(float(x), 6) for x in parts[j]],
                "close": float(m.data["close"][i, sid]),
                "link": "/research/symbol?"
                + urlencode({"symbol": symbol, "date": str(m.days[i]), "release": BARS}),
            }
        )
    return int(idx[order[0]]), len(idx), top
