"""Cross-sectional ranking for the single-position study. No access to a future row."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import numpy as np

from .single_market import BARS, Market, Vector

LABELS = {
    "value": ("低市盈率", "Low P/E"),
    "book": ("低市净率", "Low P/B"),
    "quality": ("盈利能力代理", "P/B divided by P/E"),
    "defense": ("低波动", "Low volatility"),
    "quiet": ("低换手", "Low turnover"),
    "small": ("较小市值", "Smaller cap"),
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


def candidates(row: dict[str, Vector], cash: float, rule: Rule, pressure: int) -> Vector:
    c = row["close"]
    pe = row["pe"]
    pb = row["pb"]
    risk = row["risk"]
    ret = row["ret5"]
    turn = row["turnover"]
    gross = c * 100
    base = (
        row["eligible"]
        & row["tradable"]
        & np.isfinite(risk)
        & (c >= 3)
        & (gross + pressure * (np.maximum(5, gross * 0.0003) + gross * 0.00101) <= cash)
        & (pe > 0)
        & (pe <= 40)
        & (pb > 0)
        & (pb <= 5)
        & (turn >= 0.002)
        & (turn <= 0.10)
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
    else:
        raise ValueError("single_unknown_rule")
    return np.flatnonzero(base & pick)


def choose(
    m: Market, i: int, cash: float, rule: Rule, pressure: int, *, baseline: bool = False
) -> tuple[int, int, list[dict[str, Any]]] | None:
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
            "yield": row["yield_ttm"],
            "drop": -row["ret5"],
            "dry": -row["turn_ratio"],
            "recover": row["recovery"],
            "intraday": -row["day_move"],
            "deep": -row["ret20"],
        }
    for k in rule.weights:
        idx = idx[np.isfinite(fields[k][idx])]
    if not len(idx):
        return None
    parts = scores({k: fields[k][idx] for k in rule.weights}, rule)
    totals = parts.sum(axis=1)
    # Codes were sorted before alignment. Only exact score ties use this order.
    order = np.arange(len(idx)) if baseline else np.argsort(-totals, kind="stable")
    top = []
    for j in order[:3]:
        sid = int(idx[j])
        symbol = m.codes[sid]
        top.append(
            {
                "symbol": symbol,
                "score": round(float(totals[j]), 6),
                "parts": [round(float(x), 6) for x in parts[j]],
                "close": float(row["close"][sid]),
                "link": "/research/symbol?"
                + urlencode({"symbol": symbol, "date": str(m.days[i]), "release": BARS}),
            }
        )
    return int(idx[order[0]]), len(idx), top
