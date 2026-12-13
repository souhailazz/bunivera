
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import repo_unified

router = APIRouter()


class DevisePricingApprovalRequest(BaseModel):
    reviewer_id: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    tax_basis: Literal["HT"] = "HT"
    valid_until: date | None = None
    pricing_scope: Literal["historical_quote_ratebook", "construction_work_ratebook"] = "historical_quote_ratebook"
    pricing_kind: Literal["historical_estimate", "installed_work", "labor"] = "historical_estimate"


@router.get("/")
async def list_devis(
    q: str | None = Query(None),
    statut: str | None = Query(None),
    client: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List stored quotes with optional filters and total count."""
    return JSONResponse(
        {
            "items": repo_unified.list_devises(
                q=q, statut=statut, client=client, limit=limit, offset=offset
            ),
            "total": repo_unified.count_devises(q=q, statut=statut, client=client),
        }
    )


@router.get("/{devise_id}/lignes")
async def list_devise_lignes(
    devise_id: str,
    q: str | None = Query(None),
    chapitre: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """List stored line items for one quote."""
    devise = repo_unified.get_devise(devise_id)
    if devise is None:
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    return JSONResponse(
        {
            "devise": devise,
            "items": repo_unified.list_devise_lignes(
                devise_id, q=q, chapitre=chapitre, limit=limit, offset=offset
            ),
        }
    )


@router.post("/{devise_id}/pricing-approval")
async def approve_devise_pricing(
    devise_id: str,
    request: DevisePricingApprovalRequest,
):
    """Make an imported quote eligible for automatic historical-rate matching."""
    try:
        approved = repo_unified.approve_devise_for_pricing(
            devise_id,
            reviewer_id=request.reviewer_id,
            reason=request.reason,
            tax_basis=request.tax_basis,
            valid_until=request.valid_until.isoformat() if request.valid_until else None,
            pricing_scope=request.pricing_scope,
            pricing_kind=request.pricing_kind,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(approved)
