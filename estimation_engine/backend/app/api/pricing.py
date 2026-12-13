"""Read-only pricing intelligence endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ..pricing.public_materials import count_materials, search_materials
from ..pricing.regional_benchmarks import count_benchmarks, list_benchmarks

router = APIRouter()


@router.get("/regional-benchmarks")
async def get_regional_benchmarks(
    region: str | None = Query(None),
    building_type: str | None = Query(None),
    standing: str | None = Query(None),
    trade: str | None = Query(None),
    year: int | None = Query(None, ge=2000, le=2100),
    limit: int = Query(200, ge=1, le=1000),
):
    """Return public macro benchmarks with source/license provenance.

    This endpoint is informational.  These DH/m² indicators are not supplier
    quotes and are not eligible for automatic BOQ line pricing.
    """
    return JSONResponse(
        {
            "items": list_benchmarks(
                region=region,
                building_type=building_type,
                standing=standing,
                trade=trade,
                year=year,
                limit=limit,
            ),
            "total_imported": count_benchmarks(),
            "pricing_role": "macro_reference_only",
            "automatic_estimator_eligible": False,
        }
    )


@router.get("/public-materials")
async def get_public_material_references(
    query: str = Query(..., min_length=2, max_length=500),
    limit: int = Query(5, ge=1, le=20),
):
    """Return CC-BY public material references, never automatic prices."""
    return JSONResponse(
        {
            "query": query,
            "items": search_materials(query, limit=limit),
            "total_imported": count_materials(),
            "pricing_role": "public_material_reference_only",
            "automatic_estimator_eligible": False,
        }
    )
