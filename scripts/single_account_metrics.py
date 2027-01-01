"""Rebuild the #651 read-only metrics from #647. Never change a frozen report."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np

from finboard_app.research_diagnostics import interval_metrics
from finboard_backtest.single_account import INITIAL, Ledger, Row
from finboard_backtest.single_durability import Durable, income_rule
from finboard_backtest.single_market import ANCHORS, BARS, Market, load_market
from finboard_backtest.single_rank import RULES, candidate_scores
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import load_dataset_release

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "packages/finboard-app/src/finboard_app"
STUDIES = {"original": "single_rank_evidence.json", "carry": "single_carry_evidence.json"}


class OriginalTableLedger(Ledger):
    """Use the original stable float ordering solely for the pre-correction validation table."""

    def _pick(self, i: int) -> tuple[int, int, list[Row]] | None:
        inputs = candidate_scores(self.market, i, self.cash, self.rule, self.pressure)
        if inputs is None:
            return None
        idx, parts = inputs
        # argmax picks the first maximum, like the archived stable descending sort.
        j = int(np.argmax(parts.sum(axis=1)))
        return int(idx[j]), len(idx), []


def measures(equity: list[Row], *, initial: float = INITIAL) -> Row:
    pts = [(date.fromisoformat(t["day"]), Decimal(str(t["value"]))) for t in equity]
    stats = interval_metrics(pts, pts[0][0], pts[-1][0], Decimal(str(initial)))
    return {
        key: stats[key]
        for key in (
            "annualized_return",
            "annualized_return_calendar",
            "sharpe_rf0_ddof1",
        )
    }


def verify(stats: Row, recorded: Row, *, stress: bool = False) -> None:
    fields = (
        {
            "total_return": "stress_return",
            "closed": "stress_closed",
            "win_rate": "stress_win_rate",
            "issues": "stress_issues",
        }
        if stress
        else {
            k: k
            for k in (
                "start",
                "end",
                "total_return",
                "max_drawdown",
                "closed",
                "wins",
                "ending_equity",
                "fees",
                "by_year",
                "issues",
            )
        }
    )
    for key, name in fields.items():
        if stats[key] != recorded[name]:
            raise ValueError(f"single_metrics_drift:{recorded['id']}:{name}")


def derive(m: Market, study: str, root: Path) -> Row:
    raw = (APP / STUDIES[study]).read_text(encoding="utf-8")
    report = json.loads(raw)
    if report["anchors"] != ANCHORS or report["budget"] != INITIAL:
        raise ValueError("single_metrics_anchor")
    extra: Row = {"source_sha256": hashlib.sha256(raw.encode()).hexdigest(), "validation": {}}
    watch = report.get("watch")
    if watch and watch["top"]:
        bars = load_dataset_release(root / BARS)
        if bars.release_checksum != ANCHORS[BARS]:
            raise ValueError("single_metrics_name_source")
        instrument = bars.instrument(watch["top"][0]["symbol"])
        name, exact = name_at_decision(instrument, date.fromisoformat(watch["day"]))
        if exact:
            extra["first_name"] = name
    for key in ("selected", "baseline"):
        control = key == "baseline"
        row = report[key]
        values = {}
        for pressure in (1, 2):
            ledger: Ledger
            if study == "carry":
                ledger = Durable(m, income_rule(), pressure=pressure, baseline=control, extend=True)
            else:
                rule = next(r for r in RULES if r.key == row["id"])
                ledger = Ledger(m, rule, pressure=pressure, baseline=control)
            ledger.run(row["start"], row["end"])
            verify(ledger.stats(), row, stress=pressure == 2)
            if pressure == 1 and not control:
                if ledger.equity != report["equity"] or ledger.trades != report["trades"]:
                    raise ValueError("single_metrics_ledger_changed")
                if "early" in report:
                    cutoff = report["early"]["end"]
                    prefix = [t for t in ledger.equity if t["day"] <= cutoff]
                    if prefix[-1]["value"] != report["early"]["ending_equity"]:
                        raise ValueError("single_metrics_early_drift")
                    extra["early"] = measures(prefix)
            values["stress" if pressure == 2 else "standard"] = measures(ledger.equity)
        extra[key] = values
    for row in report["validation"]:
        rule = next(r for r in RULES if r.key == row["id"])
        history = OriginalTableLedger(m, rule).run(row["start"], row["end"])
        verify(history.stats(), row)
        extra["validation"][rule.key] = measures(history.equity)
    return extra


def build(m: Market, root: Path) -> Row:
    return {study: derive(m, study, root) for study in STUDIES}


def earlier_metrics(m: Market, root: Path) -> list[Row]:
    """Audit the ten early experiments with locked rules and archived annual weights."""
    from finboard_backtest.single_financial import FINANCIAL_ID, FINANCIAL_SHA, with_financials
    from finboard_backtest.single_learning import rolling_account
    from finboard_backtest.single_rank import FINANCIAL_RULES, Rule

    if str(m.days[-1]) != "2023-12-29":
        raise ValueError("single_metrics_early_cutoff")
    folder = ROOT / "docs/research/rounds/2026-12-17-single-rank"
    result = []
    for group in ("financial", "learning", "durability", "extension"):
        archive = json.loads((folder / f"{group}.json").read_text(encoding="utf-8"))
        anchors = {**ANCHORS, FINANCIAL_ID: FINANCIAL_SHA} if group == "financial" else ANCHORS
        if archive["anchors"] != anchors or archive["verified"] is not False:
            raise ValueError("single_metrics_early_anchor")
        inputs = with_financials(m, root) if group == "financial" else m
        for item in archive["results"]:
            row = item["account"]
            key, horizon, target = row["id"], row["sessions"], row["target_pct"]
            account: Ledger
            if group == "learning":
                # Never re-fit or use a later training period to improve the account.
                rule = Rule(key, row["name"], row["en"], {"learned": 100}, horizon, target)
                weights = {
                    fit["prediction_year"]: np.asarray(fit["coefficients"]) for fit in item["fits"]
                }
                account = rolling_account(inputs, rule, weights)
                choices = [(t["day"], t["top"][0]["symbol"]) for t in account.trades]
                if choices != [(t["day"], t["symbol"]) for t in item["choices"]]:
                    raise ValueError("single_metrics_learning_choices")
            elif group == "financial":
                rule = next(r for r in FINANCIAL_RULES if r.key == key)
                account = Ledger(inputs, rule).run(row["start"], row["end"])
            else:
                account = Durable(inputs, income_rule(horizon, target), extend=group == "extension")
                account.run(row["start"], row["end"])
                if account.trades != item["trades"]:
                    raise ValueError("single_metrics_early_trades")
            verify(account.stats(), row)
            result.append({"group": group, "id": key, **measures(account.equity)})
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument(
        "--early", action="store_true", help="derive only the ten early experiments"
    )
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    result = (
        earlier_metrics(load_market(args.root, date(2023, 12, 29)), args.root)
        if args.early
        else build(load_market(args.root, date(2026, 11, 27)), args.root)
    )
    with args.output.open("x", encoding="utf-8", newline="\n") as target:
        json.dump(result, target, ensure_ascii=False, allow_nan=False, indent=2)
        target.write("\n")


if __name__ == "__main__":
    main()
