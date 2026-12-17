"""版本化冻结发布包的预览、流式校验及导出。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from itertools import batched
from typing import TYPE_CHECKING, Any

import pyarrow.parquet as pq

from finboard_data.releases import (
    EXECUTION_INPUT_KINDS,
    RELEASE_FIELDS,
    RELEASE_MANIFEST_FILENAME,
    ReleaseDatasetKind,
    ResearchDatasetRelease,
    _fields_whitelist,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path
    from typing import IO

    from finboard_data.releases import ReleasedInstrument

BUNDLE_FORMAT = "finboard-release-bundle-v1"
BUNDLE_INDEX = "bundle.json"
MAX_BUNDLE_BYTES = 64 * 1024**3
_MAX_INDEX_BYTES = 32 * 1024**2
_MAX_MANIFEST_BYTES = 32 * 1024**2
_MAX_RELEASES = 32
_MAX_FILES = 100_000
_MAX_CALENDAR_DAYS = 150_000
_BLOCK_SIZE = 1024 * 1024
_PARQUET_READ_WORKERS = 4
_PARQUET_READ_BATCH = 64
_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,159}")
_CHECKSUM = re.compile(r"[0-9a-f]{64}")
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", re.I)
_FINANCIAL_STATEMENT_KINDS = {
    ReleaseDatasetKind.INCOME_STATEMENTS,
    ReleaseDatasetKind.BALANCE_SHEETS,
    ReleaseDatasetKind.CASHFLOW_STATEMENTS,
}
_KINDS = {
    ReleaseDatasetKind.BARS,
    ReleaseDatasetKind.DAILY_METRICS,
    ReleaseDatasetKind.FINANCIAL_INDICATORS,
    ReleaseDatasetKind.CONVERTIBLE_METRICS,
    ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS,
    *_FINANCIAL_STATEMENT_KINDS,
    *EXECUTION_INPUT_KINDS,
}


class ReleaseBundleError(ValueError):
    """包内容无法作为冻结发布登记。"""


@dataclass(frozen=True, slots=True)
class BundleCalendarDay:
    exchange: str
    cal_date: date
    is_open: bool
    source: str

    def as_dict(self) -> dict[str, object]:
        return {
            "exchange": self.exchange,
            "cal_date": self.cal_date.isoformat(),
            "is_open": self.is_open,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class ReleaseBundle:
    releases: tuple[ResearchDatasetRelease, ...]
    calendar: tuple[BundleCalendarDay, ...]
    unpacked_bytes: int
    archive_bytes: int

    def summary(self) -> dict[str, object]:
        return {
            "format": BUNDLE_FORMAT,
            "archive_bytes": self.archive_bytes,
            "unpacked_bytes": self.unpacked_bytes,
            "calendar_days": len(self.calendar),
            "releases": [
                {
                    "release_id": release.release_id,
                    "release_checksum": release.release_checksum,
                    "version": release.version,
                    "dataset_kind": release.dataset_kind.value,
                    "dataset_name": release.dataset_name,
                    "source": release.source,
                    "adjustment": release.adjustment,
                    "start_date": release.start_date.isoformat(),
                    "end_date": release.end_date.isoformat(),
                    "symbol_count": release.symbol_count,
                }
                for release in self.releases
            ],
        }


def _valid_component(value: object) -> str:
    if (
        not isinstance(value, str)
        or not _COMPONENT.fullmatch(value)
        or value.endswith(".")
        or _WINDOWS_DEVICE.fullmatch(value.split(".")[0])
    ):
        raise ReleaseBundleError("bundle_unsafe_path")
    return value


def _relative_name(value: str) -> str:
    return "/".join(_valid_component(part) for part in value.split("/"))


def _checksum(value: object) -> str:
    if not isinstance(value, str) or not _CHECKSUM.fullmatch(value):
        raise ReleaseBundleError("bundle_invalid_checksum")
    return value


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _object(data: bytes) -> dict[str, Any]:
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ReleaseBundleError("bundle_invalid_json") from exc
    if not isinstance(result, dict):
        raise ReleaseBundleError("bundle_invalid_json")
    return result


def _release_from_wire(data: bytes, release_id: str, checksum: str) -> ResearchDatasetRelease:
    raw = _object(data)
    try:
        release = ResearchDatasetRelease.from_dict(raw)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
        raise ReleaseBundleError("bundle_invalid_release_manifest") from exc
    if (
        release.release_id != release_id
        or release.release_checksum != checksum
        or release.dataset_kind not in _KINDS
        or not release.is_usable
        or not release.instruments
    ):
        raise ReleaseBundleError("bundle_release_identity_mismatch")
    # 用原始 manifest 重算, 避免对旧发布补入当前 from_dict 的默认字段。
    raw["release_checksum"] = ""
    if release.dataset_kind is ReleaseDatasetKind.BARS:
        raw.pop("dataset_kind", None)
    if hashlib.sha256(_json(raw)).hexdigest() != checksum:
        raise ReleaseBundleError("bundle_release_checksum_mismatch")
    if release.dataset_kind in EXECUTION_INPUT_KINDS and (
        release.adjustment != "none"
        or release.period.value != "1d"
        or set(release.fields) != _fields_whitelist(release.dataset_kind)
    ):
        raise ReleaseBundleError("bundle_execution_input_contract_mismatch")
    return release


def _directory_manifest(release_root: Path) -> bytes:
    path = release_root / RELEASE_MANIFEST_FILENAME
    if path.resolve() != path:
        raise ReleaseBundleError("bundle_unsafe_path")
    with path.open("rb") as source:
        data = source.read(_MAX_MANIFEST_BYTES + 1)
    if len(data) > _MAX_MANIFEST_BYTES:
        raise ReleaseBundleError("bundle_metadata_too_large")
    return data


def verify_release_directory(
    root: Path, expected: ResearchDatasetRelease, *, checkpoint: Callable[[], None] | None = None,
    verify_parquet: bool = False,
) -> None:
    """既存目录只有清单和所有工件均通过原摘要校验才能复用。"""
    directory = root.resolve() / _valid_component(expected.release_id)
    if directory.resolve() != directory:
        raise ReleaseBundleError("bundle_unsafe_path")
    release = _release_from_wire(
        _directory_manifest(directory), expected.release_id, _checksum(expected.release_checksum),
    )
    validated_parents: set[Path] = set()
    for item in release.instruments:
        path = directory / _relative_name(item.artifact_path)
        if path.parent not in validated_parents:
            if path.parent.resolve() != path.parent:
                raise ReleaseBundleError(f"bundle_file_missing_or_unsafe:{item.code}")
            validated_parents.add(path.parent)
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise ReleaseBundleError(f"bundle_file_missing_or_unsafe:{item.code}") from exc
        reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if not stat.S_ISREG(info.st_mode) or reparse_point:
            raise ReleaseBundleError(f"bundle_file_missing_or_unsafe:{item.code}")
        with path.open("rb") as source:
            digest = hashlib.sha256()
            while block := source.read(_BLOCK_SIZE):
                if checkpoint is not None:
                    checkpoint()
                digest.update(block)
            if digest.hexdigest() != item.artifact_checksum:
                raise ReleaseBundleError(f"bundle_file_checksum_mismatch:{item.code}")
    if verify_parquet:
        _verify_release_parquet(directory, release, checkpoint)


def _calendar_from_wire(data: object) -> tuple[BundleCalendarDay, ...]:
    if not isinstance(data, list) or len(data) > _MAX_CALENDAR_DAYS:
        raise ReleaseBundleError("bundle_invalid_calendar")
    days: dict[tuple[str, date], BundleCalendarDay] = {}
    for raw in data:
        if not isinstance(raw, dict):
            raise ReleaseBundleError("bundle_invalid_calendar")
        exchange = raw.get("exchange")
        source = raw.get("source")
        is_open = raw.get("is_open")
        day = raw.get("cal_date")
        if (
            not isinstance(exchange, str)
            or not re.fullmatch(r"[A-Z0-9]{1,16}", exchange)
            or not isinstance(source, str)
            or not 0 < len(source) <= 32
            or not isinstance(is_open, bool)
            or not isinstance(day, str)
        ):
            raise ReleaseBundleError("bundle_invalid_calendar")
        try:
            cal_date = date.fromisoformat(day)
        except ValueError as exc:
            raise ReleaseBundleError("bundle_invalid_calendar") from exc
        key = (exchange, cal_date)
        if key in days:
            raise ReleaseBundleError("bundle_duplicate_calendar_day")
        days[key] = BundleCalendarDay(exchange, cal_date, is_open, source)
    return tuple(days[key] for key in sorted(days))


def bundle_calendar_exchanges(releases: Sequence[ResearchDatasetRelease]) -> set[str]:
    exchanges = {
        item.exchange.upper()
        for release in releases
        for item in release.instruments
        if item.exchange
    }
    if any(item.market.value == "a_share" for release in releases for item in release.instruments):
        exchanges.update(("SSE", "SZSE"))
    return exchanges


def _validate_calendar(
    calendar: Sequence[BundleCalendarDay], releases: Sequence[ResearchDatasetRelease],
) -> None:
    exchanges = bundle_calendar_exchanges(releases)
    start = min(release.start_date for release in releases)
    end = max(release.end_date for release in releases)
    if any(day.exchange not in exchanges or not start <= day.cal_date <= end for day in calendar):
        raise ReleaseBundleError("bundle_calendar_outside_release_scope")
    for release in releases:
        if release.dataset_kind is not ReleaseDatasetKind.BARS:
            continue
        required_exchanges = bundle_calendar_exchanges((release,))
        if not any(
            day.is_open and day.exchange in required_exchanges
            and release.start_date <= day.cal_date <= release.end_date
            for day in calendar
        ):
            raise ReleaseBundleError("bundle_calendar_missing")


def _read_small(archive: zipfile.ZipFile, name: str, limit: int) -> bytes:
    if archive.getinfo(name).file_size > limit:
        raise ReleaseBundleError("bundle_metadata_too_large")
    return archive.read(name)


def _archive_index(
    archive: zipfile.ZipFile, archive_bytes: int, limit: int,
) -> tuple[ReleaseBundle, dict[str, str]]:
    members = archive.infolist()
    names = {item.filename for item in members}
    unpacked = sum(item.file_size for item in members)
    if archive_bytes > limit or unpacked > limit or len(members) > _MAX_FILES:
        raise ReleaseBundleError("bundle_quota_exceeded")
    if BUNDLE_INDEX not in names or len({name.casefold() for name in names}) != len(members):
        raise ReleaseBundleError("bundle_invalid_index")
    for member in members:
        _relative_name(member.filename)
        if stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG):
            raise ReleaseBundleError("bundle_unsafe_path")
    index = _object(_read_small(archive, BUNDLE_INDEX, _MAX_INDEX_BYTES))
    refs = index.get("releases")
    raw_files = index.get("files")
    if (
        index.get("format") != BUNDLE_FORMAT
        or not isinstance(refs, list)
        or not 0 < len(refs) <= _MAX_RELEASES
        or not isinstance(raw_files, dict)
        or set(raw_files) != names - {BUNDLE_INDEX}
    ):
        raise ReleaseBundleError("bundle_invalid_index")
    files = {name: _checksum(value) for name, value in raw_files.items()}
    expected_files: set[str] = set()
    releases = []
    for entry in refs:
        if not isinstance(entry, dict):
            raise ReleaseBundleError("bundle_invalid_index")
        release_id = _valid_component(entry.get("release_id"))
        manifest_name = f"{release_id}/{RELEASE_MANIFEST_FILENAME}"
        if manifest_name in expected_files or manifest_name not in files:
            raise ReleaseBundleError("bundle_invalid_release_index")
        manifest = _read_small(archive, manifest_name, _MAX_MANIFEST_BYTES)
        if hashlib.sha256(manifest).hexdigest() != files[manifest_name]:
            raise ReleaseBundleError("bundle_manifest_file_checksum_mismatch")
        release = _release_from_wire(manifest, release_id, _checksum(entry.get("release_checksum")))
        expected_files.add(manifest_name)
        for item in release.instruments:
            name = f"{release_id}/{_relative_name(item.artifact_path)}"
            if name in expected_files or files.get(name) != item.artifact_checksum:
                raise ReleaseBundleError("bundle_artifact_index_mismatch")
            expected_files.add(name)
        releases.append(release)
    calendar = _calendar_from_wire(index.get("calendar"))
    _validate_calendar(calendar, releases)
    if expected_files != set(files):
        raise ReleaseBundleError("bundle_unreferenced_files")
    return ReleaseBundle(tuple(releases), calendar, unpacked, archive_bytes), files


def inspect_release_bundle(path: Path, *, limit: int = MAX_BUNDLE_BYTES) -> ReleaseBundle:
    """验证归档结构与冻结清单, 预览阶段不解包数据文件。"""
    try:
        with zipfile.ZipFile(path) as archive:
            bundle, _ = _archive_index(archive, path.stat().st_size, limit)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ReleaseBundleError("bundle_unreadable_archive") from exc
    return bundle


def verify_release_bundle(path: Path, *, limit: int = MAX_BUNDLE_BYTES) -> ReleaseBundle:
    """验证保存在受控导出目录中的已有归档, 不重复解包落盘。"""
    try:
        with zipfile.ZipFile(path) as archive:
            bundle, files = _archive_index(archive, path.stat().st_size, limit)
            for name, digest in files.items():
                actual = hashlib.sha256()
                with archive.open(name) as source:
                    while block := source.read(_BLOCK_SIZE):
                        actual.update(block)
                if actual.hexdigest() != digest:
                    raise ReleaseBundleError(f"bundle_file_checksum_mismatch:{name}")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ReleaseBundleError("bundle_unreadable_archive") from exc
    return bundle


def _copy_hashed(
    source: IO[bytes], output: IO[bytes] | None, limit: int, checkpoint: Callable[[], None] | None,
) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    while block := source.read(_BLOCK_SIZE):
        if checkpoint is not None:
            checkpoint()
        count += len(block)
        if count > limit:
            raise ReleaseBundleError("bundle_quota_exceeded")
        if output is not None:
            output.write(block)
        digest.update(block)
    return count, digest.hexdigest()


def _check_parquet_item(
    directory: Path, columns: set[str], checkpoint: Callable[[], None] | None,
    item: ReleasedInstrument,
) -> None:
    if checkpoint is not None:
        checkpoint()
    with pq.ParquetFile(directory / item.artifact_path) as parquet:
        if parquet.metadata.num_rows != item.row_count or not columns.issubset(parquet.schema_arrow.names):
            raise ReleaseBundleError(f"bundle_dataset_contract_mismatch:{item.code}")


def _verify_release_parquet(
    directory: Path, release: ResearchDatasetRelease, checkpoint: Callable[[], None] | None,
) -> None:
    columns = set(release.fields)
    if release.dataset_kind is ReleaseDatasetKind.BARS:
        columns.update(RELEASE_FIELDS)
    elif release.dataset_kind in EXECUTION_INPUT_KINDS:
        columns.update(("available_at", "symbol", "source"))
    elif release.dataset_kind in _FINANCIAL_STATEMENT_KINDS:
        columns.update(("announcement_date", "report_period", "available_at", "observed_at", "source"))
    elif release.dataset_kind is ReleaseDatasetKind.INDUSTRY_MEMBERSHIPS:
        columns.update(("effective_from", "effective_to", "available_at", "observed_at", "source"))
    else:
        columns.add("available_at")
        columns.add(
            "report_period" if release.dataset_kind is ReleaseDatasetKind.FINANCIAL_INDICATORS else "trade_date"
        )
    check_item = partial(_check_parquet_item, directory, columns, checkpoint)
    if len(release.instruments) < _PARQUET_READ_BATCH:
        for item in release.instruments:
            check_item(item)
        return
    # Limited batches keep extra file handles and pending work bounded when cancelling.
    with ThreadPoolExecutor(max_workers=_PARQUET_READ_WORKERS) as pool:
        for batch in batched(release.instruments, _PARQUET_READ_BATCH):
            list(pool.map(check_item, batch))


def _verify_parquet(staging: Path, bundle: ReleaseBundle, checkpoint: Callable[[], None] | None) -> None:
    from finboard_data.futures_bundle import verify_futures_bundle_records

    for release in bundle.releases:
        _verify_release_parquet(staging / release.release_id, release, checkpoint)
    verify_futures_bundle_records(staging, bundle, checkpoint)


def unpack_release_bundle(
    path: Path, staging: Path, *, limit: int = MAX_BUNDLE_BYTES,
    checkpoint: Callable[[], None] | None = None,
    reuse_root: Path | None = None,
) -> ReleaseBundle:
    """逐块校验和解包。指定复用根时, 调用方须在提交前复验未解包的目录。"""
    try:
        with zipfile.ZipFile(path) as archive:
            bundle, files = _archive_index(archive, path.stat().st_size, limit)
            reusable = {
                release.release_id for release in bundle.releases
                if reuse_root is not None and (reuse_root / release.release_id).is_dir()
            }
            members = [(archive.getinfo(name), digest) for name, digest in files.items()]
            staging_bytes = sum(item.file_size for item, _ in members if item.filename.split("/", 1)[0] not in reusable)
            if staging_bytes > shutil.disk_usage(staging).free:
                raise ReleaseBundleError("bundle_insufficient_disk")
            created_directories: set[Path] = set()
            for item, digest in members:
                if checkpoint is not None:
                    checkpoint()
                parts = item.filename.split("/")
                with archive.open(item) as source:
                    if parts[0] in reusable:
                        count, actual = _copy_hashed(source, None, item.file_size, checkpoint)
                    else:
                        target = staging.joinpath(*parts)
                        if target.parent not in created_directories:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            created_directories.add(target.parent)
                        with target.open("xb") as output:
                            count, actual = _copy_hashed(source, output, item.file_size, checkpoint)
                if count != item.file_size or actual != digest:
                    raise ReleaseBundleError(f"bundle_file_checksum_mismatch:{item.filename}")
        staged = replace(bundle, releases=tuple(item for item in bundle.releases if item.release_id not in reusable))
        _verify_parquet(staging, staged, checkpoint)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ReleaseBundleError("bundle_unreadable_archive") from exc
    return bundle


def export_release_bundle(
    destination: Path,
    root: Path,
    releases: Sequence[ResearchDatasetRelease],
    calendar: Sequence[BundleCalendarDay],
    *,
    limit: int = MAX_BUNDLE_BYTES,
    checkpoint: Callable[[], None] | None = None,
) -> ReleaseBundle:
    """从已登记发布导出, 流式复验文件并在成功后原子发布包。"""
    if not 0 < len(releases) <= _MAX_RELEASES:
        raise ReleaseBundleError("bundle_invalid_release_index")
    root = root.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".release-bundle-", dir=destination.parent, delete=False,
    ) as temp:
        temporary = destination.parent / os.path.basename(temp.name)
    try:
        files: dict[str, str] = {}
        refs = []
        total = 0
        with zipfile.ZipFile(temporary, "w", allowZip64=True) as archive:
            for registered in releases:
                if checkpoint is not None:
                    checkpoint()
                release_id = _valid_component(registered.release_id)
                claim = _checksum(registered.release_checksum)
                release_root = root / release_id
                if release_root.resolve() != release_root:
                    raise ReleaseBundleError("bundle_unsafe_path")
                manifest = _directory_manifest(release_root)
                release = _release_from_wire(manifest, release_id, claim)
                key = f"{release_id}/{RELEASE_MANIFEST_FILENAME}"
                if key in files:
                    raise ReleaseBundleError("bundle_duplicate_release")
                archive.writestr(zipfile.ZipInfo(key), manifest)
                files[key] = hashlib.sha256(manifest).hexdigest()
                total += len(manifest)
                refs.append({"release_id": release_id, "release_checksum": claim})
                for item in release.instruments:
                    if checkpoint is not None:
                        checkpoint()
                    relative = _relative_name(item.artifact_path)
                    path = (release_root / relative).resolve()
                    key = f"{release_id}/{relative}"
                    if key in files or not path.is_relative_to(release_root):
                        raise ReleaseBundleError("bundle_unsafe_path")
                    with path.open("rb") as source, archive.open(
                        key, "w", force_zip64=True,
                    ) as output:
                        count, digest = _copy_hashed(source, output, limit - total, checkpoint)
                    if digest != item.artifact_checksum:
                        raise ReleaseBundleError(f"bundle_file_checksum_mismatch:{key}")
                    files[key] = digest
                    total += count
            archive.writestr(zipfile.ZipInfo(BUNDLE_INDEX), _json({
                "format": BUNDLE_FORMAT,
                "releases": refs,
                "calendar": [day.as_dict() for day in calendar],
                "files": files,
            }))
        bundle = inspect_release_bundle(temporary, limit=limit)
        if checkpoint is not None:
            checkpoint()
        os.link(temporary, destination)
        return bundle
    finally:
        temporary.unlink(missing_ok=True)
