"""按冻结发布的沪深股票名单下载 BaoStock 原始日线,保留停牌和 ST 原始字段。"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from finboard_data.baostock_provider import baostock_session, history_rows

FIELDS = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,isST"
SCHEMA = pa.schema(
    [(name, pa.string()) for name in FIELDS.split(",")],
    metadata={b"source": b"baostock", b"adjustment": b"none", b"period": b"1d"},
)


def download(manifest: Path, output: Path, part: int, parts: int) -> None:
    release = json.loads(manifest.read_bytes())
    symbols = sorted(
        item["code"]
        for item in release["instruments"]
        if item["instrument_type"] == "stock" and item["code"].endswith((".SH", ".SZ"))
    )[part::parts]
    if not symbols:
        raise ValueError("发布中没有可下载的沪深股票")
    output.mkdir(parents=True, exist_ok=True)
    start, end = date.fromisoformat(release["start_date"]), date.fromisoformat(release["end_date"])
    failed: dict[str, str] = {}
    with (output / f"progress-{part}.log").open("a", encoding="utf-8") as log:
        with baostock_session():
            for index, symbol in enumerate(symbols, 1):
                destination = output / f"{symbol}.parquet"
                if not destination.is_file():
                    try:
                        rows = history_rows(symbol, FIELDS, start, end, "d", "none")
                        temporary = destination.with_suffix(".pending")
                        pq.write_table(
                            pa.Table.from_pylist(rows, schema=SCHEMA), temporary, compression="zstd"
                        )
                        temporary.replace(destination)
                    except (OSError, ValueError, RuntimeError) as exc:
                        failed[symbol] = str(exc)
                if index % 50 == 0 or index == len(symbols):
                    print(f"{index}/{len(symbols)} failed={len(failed)}", file=log, flush=True)
    (output / f"failed-{part}.json").write_text(
        json.dumps(failed, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if failed:
        raise SystemExit(f"{len(failed)} 个标的拉取失败,可按同参数重试")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--part", default=0, type=int)
    parser.add_argument("--parts", default=1, type=int)
    args = parser.parse_args()
    if not 0 <= args.part < args.parts:
        parser.error("part 必须在 [0, parts) 范围内")
    download(args.manifest, args.output, args.part, args.parts)


if __name__ == "__main__":
    main()
