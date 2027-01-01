"""Verify the #657 pinned cash schedule against the two public historical tables.

Only contacts external sites with --public. This script never changes the app data.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from finboard_app.cash_reference import CASH_END, CASH_SHA256, CASH_START, _schedules

BANK = "https://www.boc.cn/fimarkets/lilv/fd31/"
BONDS = "https://yield.chinabond.com.cn/cbweb-czb-web/czb/"
SNAPSHOT = (
    Path(__file__).resolve().parents[1]
    / "packages/finboard-app/src/finboard_app/cash_rates_v1.json"
)


def _quote(value: str) -> int:
    bp = Decimal(value) * 100
    if not bp.is_finite() or bp != int(bp):
        raise ValueError("unrepresentable_quote")
    return int(bp)


def _fetch(url: str, *, post: bool = False) -> str:
    time.sleep(0.5)
    req = Request(url, method="POST" if post else "GET")
    if post:
        req.add_header("Referer", BONDS + "showHistory?locale=cn_ZH")
    with urlopen(req, timeout=20) as response:
        raw: bytes = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("oversize_cash_source")
    return raw.decode("utf-8")


def demand_quotes() -> dict[str, int]:
    # The bank lists a limited number of tables per index page. Fail if an
    # expected date falls off the page rather than guessing a missing rate.
    sources = re.findall(
        r'href="(\./\d{6}/t\d+_\d+\.html)" title="人民币存款利率表([0-9-]+)"',
        _fetch(BANK),
    )
    rates = {}
    for link, key in sources:
        if date(2014, 11, 22) <= date.fromisoformat(key) <= CASH_END:
            content = html.unescape(re.sub(r"<[^>]*>", " ", _fetch(urljoin(BANK, link))))
            match = re.search(r"活期(?:存款)?\s*([0-9.]+)", content)
            if not match:
                raise ValueError(f"demand_quote_missing:{key}")
            rates[key] = _quote(match[1])
    return rates


def treasury_quotes() -> dict[str, int]:
    latest: dict[str, tuple[str, int]] = {}
    for year in range(CASH_START.year - 1, CASH_END.year + 1):
        # The public form permits at most 365 dates. Jan 1 is not needed to
        # determine January's last quote. December 2026 first applies in 2027.
        start = f"{year}-12-01" if year < CASH_START.year else f"{year}-01-02"
        end = f"{year}-11-30" if year == CASH_END.year else f"{year}-12-31"
        url = BONDS + f"historyQuery?startDate={start}&endDate={end}&gjqx=0.25&locale=cn_ZH&qxmc=1"
        payload = json.loads(_fetch(url, post=True))
        for row in payload["heList"]:
            day = str(row["workTime"])
            if not start <= day <= end:
                raise ValueError("unexpected_treasury_date")
            if day[:7] not in latest or day > latest[day[:7]][0]:
                latest[day[:7]] = (day, _quote(row["threeMonth"]))
    return dict(latest.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--public", action="store_true", help="Read public rate pages for comparison"
    )
    args = parser.parse_args()
    demand, treasury = _schedules()
    raw = SNAPSHOT.read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != CASH_SHA256:
        raise ValueError("cash_source_mismatch")
    print(f"{CASH_SHA256}  demand={len(demand)}  treasury={len(treasury)}")
    if args.public:
        data = json.loads(raw)
        for name, read in [("demand", demand_quotes), ("treasury", treasury_quotes)]:
            actual = read()
            changed = sorted(set(actual.items()) ^ set(data[name].items()))
            if changed:
                raise ValueError(f"{name}_source_changed:{changed[:6]}")
            print(name, len(actual), "verified", flush=True)


if __name__ == "__main__":
    main()
