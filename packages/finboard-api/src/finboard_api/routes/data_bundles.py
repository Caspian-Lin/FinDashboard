"""冻结发布包操作。预览仅暂存上传文件, 提交后才登记发布。"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Annotated, Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_api.job_schemas import JobOut
from finboard_api.schemas import BaseSchema
from finboard_app.release_bundle import (
    available_preview_bytes,
    lock_bundle_previews,
    managed_bundle_path,
    new_bundle_id,
    preview_registered_bundle,
    release_root,
)
from finboard_app.release_bundle_jobs import (
    bundle_receipt,
    submit_bundle_export,
    submit_bundle_import,
)
from finboard_app.research_audit import ResearchAuditEvent, ResearchAuditRecorder
from finboard_app.research_operation import ResearchOperationContext
from finboard_data.release_bundle import MAX_BUNDLE_BYTES, ReleaseBundleError

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Awaitable, Callable
    from pathlib import Path

router = APIRouter(prefix="/api/data/bundles", tags=["data-bundles"])
_UPLOAD_WRITE_BYTES = 1024 * 1024


class BundleImportIn(BaseSchema):
    bundle_id: str = Field(pattern=r"^RB-[a-f0-9]{32}$")
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")


class BundleExportIn(BaseSchema):
    release_ids: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(
        min_length=1, max_length=32,
    )


def _error(exc: ReleaseBundleError) -> HTTPException:
    message = str(exc)
    if message == "bundle_file_not_found":
        return HTTPException(status_code=404, detail=message)
    if message == "bundle_quota_exceeded":
        return HTTPException(status_code=413, detail=message)
    if message == "bundle_preview_busy":
        return HTTPException(status_code=409, detail=message)
    if message == "bundle_preview_capacity":
        return HTTPException(status_code=507, detail=message)
    return HTTPException(status_code=422, detail=message)


async def _stage_preview(
    request: Request,
    session: AsyncSession,
    write_bundle: Callable[[Path, int], Awaitable[tuple[int, str]]],
) -> dict[str, Any]:
    bundle_id = new_bundle_id()
    local_path = managed_bundle_path(bundle_id, pending=True)
    path = anyio.Path(local_path)
    receipt = anyio.Path(local_path.with_suffix(".sha256"))
    retained = False
    context = ResearchOperationContext.for_web()
    recorder = ResearchAuditRecorder(session_maker=request.app.state.session_maker)
    try:
        await lock_bundle_previews(session)
        budget = await anyio.to_thread.run_sync(available_preview_bytes, local_path.parent)
        if not budget:
            raise ReleaseBundleError("bundle_preview_capacity")
        count, checksum = await write_bundle(local_path, budget)
        preview = await preview_registered_bundle(
            session, local_path, root=release_root(),
        )
        await receipt.write_text(checksum, encoding="ascii")
        await recorder.record(session, ResearchAuditEvent(
            operation="bundle.preview", outcome="succeeded", context=context,
            entity_type="release_bundle", entity_id=bundle_id,
            params_summary={"archive_bytes": count},
        ))
        await session.commit()
        retained = True
        return {**preview, "bundle_id": bundle_id, "checksum": checksum}
    except ReleaseBundleError as exc:
        await session.rollback()
        await recorder.record_detached(ResearchAuditEvent(
            operation="bundle.preview", outcome="rejected", context=context,
            entity_type="release_bundle", entity_id=bundle_id, result_code=str(exc).split(":", 1)[0],
        ))
        raise _error(exc) from exc
    except OSError as exc:
        await session.rollback()
        await recorder.record_detached(ResearchAuditEvent(
            operation="bundle.preview", outcome="failed", context=context,
            entity_type="release_bundle", entity_id=bundle_id, result_code="bundle_storage_unavailable",
        ))
        raise HTTPException(status_code=507, detail="bundle_storage_unavailable") from exc
    finally:
        if not retained:
            with anyio.CancelScope(shield=True):
                await path.unlink(missing_ok=True)
                await receipt.unlink(missing_ok=True)


async def _write_bundle(
    chunks: AsyncIterable[bytes], path: Path, budget: int,
) -> tuple[int, str]:
    checksum = hashlib.sha256()
    count = 0
    pending = bytearray()
    async with await anyio.Path(path).open("xb") as output:
        async for chunk in chunks:
            count += len(chunk)
            if count > MAX_BUNDLE_BYTES:
                raise ReleaseBundleError("bundle_quota_exceeded")
            if count > budget:
                raise ReleaseBundleError("bundle_preview_capacity")
            checksum.update(chunk)
            if len(chunk) >= _UPLOAD_WRITE_BYTES:
                if pending:
                    await output.write(pending)
                    pending.clear()
                await output.write(chunk)
            else:
                pending.extend(chunk)
                if len(pending) >= _UPLOAD_WRITE_BYTES:
                    await output.write(pending)
                    pending.clear()
        if pending:
            await output.write(pending)
    return count, checksum.hexdigest()


@router.post("/preview")
async def preview_upload(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    mime = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if mime not in {"application/zip", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="bundle_archive_required")

    async def write_upload(path: Path, budget: int) -> tuple[int, str]:
        return await _write_bundle(request.stream(), path, budget)

    return await _stage_preview(request, session, write_upload)


async def _available_starter(request: Request) -> Path | None:
    path: Path | None = getattr(request.app.state, "research_starter_bundle", None)
    if path is not None and await anyio.Path(path).is_file():
        return path
    return None


@router.get("/starter")
async def starter_status(request: Request) -> dict[str, bool]:
    return {"available": await _available_starter(request) is not None}


@router.post("/starter/preview")
async def preview_starter(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    source = await _available_starter(request)
    if source is None:
        raise HTTPException(status_code=404, detail="starter_bundle_unavailable")

    async def write_starter(path: Path, budget: int) -> tuple[int, str]:
        async def chunks() -> AsyncIterable[bytes]:
            async with await anyio.Path(source).open("rb") as sample:
                while chunk := await sample.read(1024 * 1024):
                    yield chunk

        return await _write_bundle(chunks(), path, budget)

    return await _stage_preview(request, session, write_starter)


@router.post("/imports", status_code=202, response_model=JobOut)
async def import_archive(
    body: BundleImportIn,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> JobOut:
    context = ResearchOperationContext.for_web()
    recorder = ResearchAuditRecorder(session_maker=request.app.state.session_maker)
    try:
        job = await submit_bundle_import(
            session,
            bundle_id=body.bundle_id,
            checksum=body.checksum,
            context=context,
        )
    except ReleaseBundleError as exc:
        await session.rollback()
        await recorder.record_detached(ResearchAuditEvent(
            operation="bundle.import", outcome="rejected", context=context,
            entity_type="release_bundle", entity_id=body.bundle_id,
            result_code=str(exc).split(":", 1)[0],
        ))
        raise _error(exc) from exc
    except OSError as exc:
        await session.rollback()
        await recorder.record_detached(ResearchAuditEvent(
            operation="bundle.import", outcome="failed", context=context,
            entity_type="release_bundle", entity_id=body.bundle_id, result_code="bundle_storage_unavailable",
        ))
        raise HTTPException(status_code=507, detail="bundle_storage_unavailable") from exc
    await session.commit()
    return JobOut.model_validate(job)


@router.post("/exports", status_code=202)
async def export_archive(
    body: BundleExportIn,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    if len(set(body.release_ids)) != len(body.release_ids):
        raise HTTPException(status_code=422, detail="bundle_duplicate_release")
    job, bundle_id = await submit_bundle_export(
        session, release_ids=body.release_ids, context=ResearchOperationContext.for_web(),
    )
    await session.commit()
    return {"job_id": job.job_id, "bundle_id": bundle_id, "status": job.status}


@router.get("/{bundle_id}")
async def get_bundle(bundle_id: str) -> dict[str, Any]:
    try:
        return await bundle_receipt(bundle_id)
    except ReleaseBundleError as exc:
        raise _error(exc) from exc


@router.get("/{bundle_id}/download")
async def download_bundle(bundle_id: str) -> FileResponse:
    try:
        path = managed_bundle_path(bundle_id)
        if not await anyio.Path(path).is_file():
            raise ReleaseBundleError("bundle_file_not_found")
    except ReleaseBundleError as exc:
        raise _error(exc) from exc
    return FileResponse(path, media_type="application/zip", filename=f"{bundle_id}.zip")
