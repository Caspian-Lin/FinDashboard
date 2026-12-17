"""Read-only manual investor event studies."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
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
    try:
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
