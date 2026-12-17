"""Read-only manual investor event studies."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_app.opportunity_carry import CarryScan, scan_carry
from finboard_app.opportunity_study import OpportunityRequest, opportunities, single_report

router = APIRouter(prefix="/api/research/opportunities", tags=["research-opportunities"])


@router.get("/single")
def single(study: Literal["carry", "original"] = "original") -> dict[str, Any]:
    """One precomputed history, no all-market scan on the request path."""
    return single_report(study)


@router.post("")
async def review(
    body: OpportunityRequest, session: AsyncSession = Depends(get_db_session)
) -> dict[str, Any]:
    return await _read(session, body)


@router.post("/carry-scan")
async def refresh(
    body: CarryScan, session: AsyncSession = Depends(get_db_session)
) -> dict[str, Any]:
    return await _read(session, body)


async def _read(session: AsyncSession, body: CarryScan | OpportunityRequest) -> dict[str, Any]:
    try:
        if isinstance(body, CarryScan):
            return await scan_carry(session, body)
        return await opportunities(session, body)
    except LookupError as exc:
        raise HTTPException(404, "opportunity_release_missing") from exc
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(
            422, code if code.startswith("opportunity_") else "opportunity_release_integrity"
        ) from exc
    except RuntimeError as exc:
        if str(exc) != "opportunity_busy":
            raise
        raise HTTPException(429, "opportunity_busy") from exc
