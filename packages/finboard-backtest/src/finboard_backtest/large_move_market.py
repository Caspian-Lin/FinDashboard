"""Fixed-release loader for #653. The ordinary opportunities route remains main-board only."""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import date
from pathlib import Path

from finboard_data.releases import ReleasedInstrument, load_dataset_release

from .opportunity_data import Sample, eligible_stock
from .single_market import ANCHORS, Market, assemble_market
from .strategy_spec.universe_precheck import is_benchmark_only_instrument

CUTOFF = date(2026, 11, 27)


def in_scope(item: ReleasedInstrument) -> bool:
    if is_benchmark_only_instrument(item) or not item.ready:
        return False
    if item.market.value != "a_share" or item.instrument_type.value != "stock":
        return False
    if item.listing_board in ("star", "chinext"):
        return True
    return eligible_stock(item)


PDF_SHA = "c7a85040406ab9832ed6e1a531ac0ac09399c022d8aaf28a109b8aa0d6a6ea14"
MAP_SHA = "139a47780ebbf50b581412e55d132530d659823009c143b967da3ab32c5b1e32"


def industry_map(document: Path) -> dict[str, int]:
    """Read only the pinned CSRC 2019Q4 publication. No network or current labels."""
    payload = document.read_bytes()
    if hashlib.sha256(payload).hexdigest() != PDF_SHA:
        raise ValueError("large_move_industry_pdf")
    text = subprocess.run(
        ["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"],
        input=payload,
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout.decode("utf-8")
    result: dict[str, int] = {}
    for page in text.strip().split("\f"):
        group = None
        for line in page.splitlines():
            matches = list(re.finditer(r"(?<!\d)(\d{6})(?!\d)", line))
            if not matches:
                continue
            (security,) = matches
            classes = re.findall(r"(?<!\d)(\d{2})(?!\d)", line[: security.start()])
            if classes:
                (industry,) = classes
                group = int(industry)
            code = security[1]
            if group is None or code in result:
                raise ValueError("large_move_industry_ambiguous")
            result[code] = group
    encoded = "".join(f"{k},{v:02d}\n" for k, v in sorted(result.items())).encode("ascii")
    if hashlib.sha256(encoded).hexdigest() != MAP_SHA:
        raise ValueError("large_move_industry_digest")
    return result


class GrowthSample(Sample):
    @staticmethod
    def _check_stock(item: ReleasedInstrument) -> None:
        if not in_scope(item):
            raise ValueError("large_move_ineligible")


def load_inputs(root: Path) -> tuple[Market, list[str], list[ReleasedInstrument]]:
    root = root.resolve(strict=True)
    releases = tuple(load_dataset_release(root / key) for key in ANCHORS)
    if {r.release_id: r.release_checksum for r in releases} != ANCHORS:
        raise ValueError("large_move_release")
    sample = GrowthSample.prepare(root, releases[:3], CUTOFF)
    universe = sorted((i for i in sample.bars.instruments if in_scope(i)), key=lambda i: i.code)
    codes = [i.code for i in universe]
    if not codes or len(codes) != len(set(codes)):
        raise ValueError("large_move_universe")
    boards = [str(i.listing_board) for i in universe]
    return assemble_market(sample, releases[3], codes, 4), boards, universe
