"""跨实例冻结发布包的持久化与受控文件目录。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from functools import partial
from pathlib import Path
from tempfile import mkdtemp
from threading import Event
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from finboard_app.research_audit import ResearchAuditEvent, ResearchAuditRecorder
from finboard_data.release_bundle import (
    MAX_BUNDLE_BYTES,
    BundleCalendarDay,
    ReleaseBundle,
    ReleaseBundleError,
    bundle_calendar_exchanges,
    export_release_bundle,
    inspect_release_bundle,
    unpack_release_bundle,
    verify_release_directory,
)
from finboard_persistence import BackgroundJobRepository, ResearchDatasetReleaseRepository
from finboard_persistence.models import (
    InstrumentModel,
    ResearchDatasetReleaseModel,
    TradeCalModel,
)
from finboard_shared.background_jobs import BackgroundJobStatus

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from finboard_app.research_operation import ResearchOperationContext
    from finboard_backtest.background_jobs.contracts import ProgressCallback
    from finboard_data.releases import ResearchDatasetRelease

_ID = re.compile(r"RB-[a-f0-9]{32}")
_PREVIEW_TTL_SECONDS = 24 * 60 * 60
_PREVIEW_BUDGET_BYTES = 2 * MAX_BUNDLE_BYTES
_STAGING_NAME = re.compile(r"\.bundle-import-[a-z0-9_]{8}")
_RELEASE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,159}")
_ACTIVATION_JOURNAL = ".activated.json"
_ACTIVATION_RETRY_DELAYS = (0.02, 0.05, 0.1, 0.2, 0.4)


def release_root() -> Path:
    return Path(os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases"))


def new_bundle_id() -> str:
    return f"RB-{uuid4().hex}"


def managed_bundle_path(bundle_id: str, *, pending: bool = False) -> Path:
    if not _ID.fullmatch(bundle_id):
        raise ReleaseBundleError("bundle_invalid_file_id")
    root = Path(os.getenv("FINBOARD_DATA_BUNDLE_ROOT", str(release_root().parent / "data_bundles"))).resolve()
    if pending:
        root = root / "pending"
        if root.resolve() != root:
            raise ReleaseBundleError("bundle_unsafe_path")
    file = root / f"{bundle_id}.zip"
    if file.is_symlink():
        raise ReleaseBundleError("bundle_unsafe_file")
    return file


async def lock_bundle_previews(session: AsyncSession) -> None:
    locked = await session.scalar(text("SELECT pg_try_advisory_xact_lock(559, 1)"))
    if not locked:
        raise ReleaseBundleError("bundle_preview_busy")


def available_preview_bytes(directory: Path) -> int:
    """持有预览锁时回收废弃文件, 计算独立暂存预算。"""
    directory.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - _PREVIEW_TTL_SECONDS
    used = 0
    for path in directory.glob("RB-*.zip"):
        if not _ID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
            continue
        entry = path.stat()
        if entry.st_mtime < cutoff:
            path.unlink()
            path.with_suffix(".sha256").unlink(missing_ok=True)
        else:
            used += entry.st_size
    return max(0, min(_PREVIEW_BUDGET_BYTES - used, shutil.disk_usage(directory).free))


def bundle_file_checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def _complete_file_io[T](func: Callable[[], T], *, stop: Event | None = None) -> T:
    """取消等待方后让正在写入暂存目录的线程先收敛。"""
    task = asyncio.create_task(asyncio.to_thread(func))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if stop is not None:
            stop.set()
        await asyncio.gather(task, return_exceptions=True)
        raise


async def _cancellable_file_io[T](func: Callable[[Callable[[], None]], T]) -> T:
    stop = Event()

    def checkpoint() -> None:
        if stop.is_set():
            raise asyncio.CancelledError()

    return await _complete_file_io(lambda: func(checkpoint), stop=stop)


def _check_bundle_checksum(
    path: Path, expected: str, checkpoint: Callable[[], None],
) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            checkpoint()
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ReleaseBundleError("bundle_preview_changed")


async def _calendar(
    session: AsyncSession, releases: Sequence[ResearchDatasetRelease],
) -> tuple[BundleCalendarDay, ...]:
    exchanges = bundle_calendar_exchanges(releases)
    stmt = (
        select(TradeCalModel)
        .where(
            TradeCalModel.exchange.in_(exchanges),
            TradeCalModel.cal_date.between(
                min(release.start_date for release in releases),
                max(release.end_date for release in releases),
            ),
        )
        .order_by(TradeCalModel.exchange, TradeCalModel.cal_date)
    )
    return tuple(
        BundleCalendarDay(row.exchange, row.cal_date, row.is_open, row.source)
        for row in (await session.execute(stmt)).scalars()
    )


async def export_registered_bundle(
    session: AsyncSession, ids: Sequence[str], destination: Path, *, root: Path,
) -> ReleaseBundle:
    if not ids or len(set(ids)) != len(ids):
        raise ReleaseBundleError("bundle_invalid_release_selection")
    repository = ResearchDatasetReleaseRepository(session)
    releases = [await repository.require_usable(release_id) for release_id in ids]
    calendar = await _calendar(session, releases)
    return await _cancellable_file_io(
        lambda checkpoint: export_release_bundle(
            destination, root, releases, calendar, checkpoint=checkpoint,
        )
    )


async def _release_conflicts(
    session: AsyncSession, bundle: ReleaseBundle,
) -> list[str]:
    conflicts = []
    for release in bundle.releases:
        model = ResearchDatasetReleaseModel
        query = select(model.release_id, model.release_checksum).where(
            (model.release_id == release.release_id)
            | (
                (model.dataset_name == release.dataset_name)
                & (model.source == release.source)
                & (model.version == release.version)
            )
        )
        for release_id, checksum in (await session.execute(query)).all():
            if release_id != release.release_id or checksum != release.release_checksum:
                conflicts.append(release.release_id)
                break
    return conflicts


async def _calendar_conflicts(
    session: AsyncSession, calendar: Sequence[BundleCalendarDay],
) -> bool:
    by_exchange: dict[str, dict[date, bool]] = {}
    for item in calendar:
        by_exchange.setdefault(item.exchange, {})[item.cal_date] = item.is_open
    for exchange, days in by_exchange.items():
        query = select(TradeCalModel.cal_date, TradeCalModel.is_open).where(
            TradeCalModel.exchange == exchange,
            TradeCalModel.cal_date.between(min(days), max(days)),
        )
        if any(
            day in days and days[day] != is_open
            for day, is_open in (await session.execute(query)).all()
        ):
            return True
    return False


def _existing_conflicts(
    root: Path, releases: Iterable[ResearchDatasetRelease],
    checkpoint: Callable[[], None] | None = None,
    *, staging: Path | None = None,
) -> list[str]:
    result = []
    for release in releases:
        final = root / release.release_id
        needs_reuse = staging is not None and not (staging / release.release_id).is_dir()
        if final.is_symlink():
            result.append(release.release_id)
        elif final.exists():
            try:
                verify_release_directory(root, release, checkpoint=checkpoint, verify_parquet=needs_reuse)
            except (OSError, ReleaseBundleError):
                result.append(release.release_id)
        elif needs_reuse:
            result.append(release.release_id)
    return result


async def preview_registered_bundle(
    session: AsyncSession, path: Path, *, root: Path,
) -> dict[str, object]:
    bundle = await asyncio.to_thread(inspect_release_bundle, path)
    release_conflicts = await _release_conflicts(session, bundle)
    directory_conflicts = await asyncio.to_thread(_existing_conflicts, root, bundle.releases)
    calendar_conflict = await _calendar_conflicts(session, bundle.calendar)
    return {
        **bundle.summary(),
        "release_conflicts": sorted(set(release_conflicts + directory_conflicts)),
        "calendar_conflict": calendar_conflict,
    }


async def _add_metadata(session: AsyncSession, bundle: ReleaseBundle) -> None:
    calendar = [day.as_dict() | {"cal_date": day.cal_date} for day in bundle.calendar]
    for start in range(0, len(calendar), 500):
        await session.execute(
            insert(TradeCalModel).on_conflict_do_nothing(index_elements=["exchange", "cal_date"]),
            calendar[start:start + 500],
        )

    instruments: dict[str, dict[str, object]] = {}
    # 主 bars 的历史元数据优先, 研究发布只补主发布没有的标的。
    for release in sorted(bundle.releases, key=lambda r: r.dataset_kind.value != "bars"):
        for item in release.instruments:
            instruments.setdefault(
                item.code,
                {
                    "code": item.code,
                    "name": item.name,
                    "market": item.market.value,
                    "instrument_type": item.instrument_type.value,
                    "exchange": item.exchange,
                    "listing_board": item.listing_board,
                    "status": item.status.value,
                    "list_date": item.list_date,
                    "delist_date": item.delist_date,
                    "industry": item.industry,
                },
            )
    rows = list(instruments.values())
    for start in range(0, len(rows), 500):
        await session.execute(
            insert(InstrumentModel).on_conflict_do_nothing(index_elements=["code"]),
            rows[start:start + 500],
        )


def _staging_directory(root: Path) -> tuple[Path, Path]:
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=".bundle-import-", dir=root))
    if staging.resolve() != staging:
        raise ReleaseBundleError("bundle_unsafe_staging")
    return root, staging


def _activate_files(root: Path, staging: Path, bundle: ReleaseBundle) -> None:
    pending: dict[str, tuple[int, int]] = {}
    for release in bundle.releases:
        final = root / release.release_id
        if not final.exists():
            info = (staging / release.release_id).stat()
            pending[release.release_id] = (info.st_dev, info.st_ino)
    if not pending:
        return
    # 先固化将移动的目录身份。进程在任意 rename 或事务提交中强退后,
    # 恢复只会回收本次移动且没有登记的目录。
    journal = staging / _ACTIVATION_JOURNAL
    temporary = journal.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(pending, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(journal)
    for release_id in pending:
        _activate_release_directory(staging / release_id, root / release_id)


def _activate_release_directory(source: Path, destination: Path) -> None:
    for delay in _ACTIVATION_RETRY_DELAYS:
        try:
            source.rename(destination)
            return
        except PermissionError as exc:
            # Windows 文件扫描可能短暂持有刚解包文件的句柄。
            if getattr(exc, "winerror", None) not in (5, 32, 33) or destination.exists():
                raise
            time.sleep(delay)
    source.rename(destination)


async def _lock_releases(session: AsyncSession, release_ids: Iterable[str]) -> None:
    for release_id in sorted(release_ids):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:release_id))"),
            {"release_id": release_id},
        )


async def _recover_bundle_staging(
    sessions: async_sessionmaker[AsyncSession], root: Path, staging: Path,
) -> None:
    journal = staging / _ACTIVATION_JOURNAL
    if journal.is_file():
        if journal.resolve() != journal or journal.stat().st_size > 8192:
            raise ReleaseBundleError("bundle_invalid_activation_journal")
        active = json.loads(journal.read_text(encoding="utf-8"))
        if not isinstance(active, dict) or any(
            not _RELEASE_NAME.fullmatch(release_id)
            or not isinstance(identity, list) or len(identity) != 2
            or not all(type(value) is int for value in identity)
            for release_id, identity in active.items()
        ):
            raise ReleaseBundleError("bundle_invalid_activation_journal")
        async with sessions.begin() as session:
            await _lock_releases(session, active)
            registered = set((await session.scalars(
                select(ResearchDatasetReleaseModel.release_id)
                .where(ResearchDatasetReleaseModel.release_id.in_(active))
            )).all())
            for release_id, identity in active.items():
                final = root / release_id
                if release_id in registered or final.resolve() != final or not final.is_dir():
                    continue
                info = final.stat()
                if [info.st_dev, info.st_ino] == identity:
                    await _complete_file_io(partial(shutil.rmtree, final))
    await _complete_file_io(lambda: shutil.rmtree(staging))


async def recover_private_bundle_imports(
    sessions: async_sessionmaker[AsyncSession], *, root: Path,
) -> None:
    """桌面宿主启动网关前清扫已停止进程的解包和发布暂存目录。"""
    root = await asyncio.to_thread(root.resolve)
    for staging in root.glob(".bundle-import-*"):
        if _STAGING_NAME.fullmatch(staging.name) and staging.resolve() == staging and staging.is_dir():
            await _recover_bundle_staging(sessions, root, staging)


async def import_registered_bundle(
    sessions: async_sessionmaker[AsyncSession],
    path: Path,
    *,
    root: Path,
    expected_checksum: str | None = None,
    context: ResearchOperationContext | None = None,
    bundle_id: str | None = None,
    job_id: str | None = None,
    job_owner: tuple[str, int] | None = None,
    progress: ProgressCallback | None = None,
) -> ReleaseBundle:
    """校验后一次提交发布、元数据、审计及对应的任务结果。"""
    root, staging = _staging_directory(root)
    committed = False
    try:
        if expected_checksum is not None:
            await _cancellable_file_io(
                lambda checkpoint: _check_bundle_checksum(path, expected_checksum, checkpoint)
            )
        if progress is not None:
            await progress(2, 4, "bundle_extract")
        bundle = await _cancellable_file_io(
            lambda checkpoint: unpack_release_bundle(path, staging, checkpoint=checkpoint, reuse_root=root),
        )
        if progress is not None:
            await progress(3, 4, "bundle_register")
        async with sessions.begin() as session:
            await _lock_releases(session, (release.release_id for release in bundle.releases))
            mismatched = await _release_conflicts(session, bundle)
            mismatched += await _cancellable_file_io(
                lambda checkpoint: _existing_conflicts(root, bundle.releases, checkpoint, staging=staging)
            )
            if mismatched:
                raise ReleaseBundleError(f"bundle_release_conflict:{','.join(sorted(set(mismatched)))}")
            if await _calendar_conflicts(session, bundle.calendar):
                raise ReleaseBundleError("bundle_calendar_conflict")
            await _add_metadata(session, bundle)
            if await _calendar_conflicts(session, bundle.calendar):
                raise ReleaseBundleError("bundle_calendar_conflict")
            repository = ResearchDatasetReleaseRepository(session)
            for release in bundle.releases:
                await repository.publish(release)
            if context is not None:
                await ResearchAuditRecorder(session_maker=sessions).record(
                    session,
                    ResearchAuditEvent(
                        operation="bundle.import", outcome="succeeded", context=context,
                        entity_type="release_bundle", entity_id=bundle_id,
                        correlation={"job_id": job_id} if job_id else {},
                        params_summary={"release_count": len(bundle.releases)},
                    ),
                )
            if job_id is not None and job_owner is not None:
                jobs = BackgroundJobRepository(session)
                await jobs.finish(
                    job_id, target=BackgroundJobStatus.SUCCEEDED.value, result_ref=bundle_id,
                    owner=job_owner, require_running=True,
                )
                await jobs.update_progress(job_id, done=4, total=4, phase="bundle_complete")
            await _complete_file_io(lambda: _activate_files(root, staging, bundle))
        committed = True
        return bundle
    finally:
        if committed:
            await _complete_file_io(lambda: shutil.rmtree(staging))
        else:
            await _recover_bundle_staging(sessions, root, staging)
