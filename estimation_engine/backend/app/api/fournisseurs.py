"""Fournisseur (supplier) API endpoints."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from .. import repo_unified
from ..extractors.normalizer import normalize_text

router = APIRouter()


@router.get("/")
async def list_fournisseurs(
    q: str | None = Query(None),
    domaine: str | None = Query(None),
    limit: int = Query(100, le=500),
    offset: int = Query(0),
):
    """List all suppliers, optionally filtered by name or domain."""
    explicit_total = repo_unified.count_fournisseurs(q=q, domaine=domaine)
    explicit_names = {
        normalize_text(str(item.get("nom") or ""))
        for item in repo_unified.list_fournisseurs(q=q, domaine=domaine, limit=10_000, offset=0)
    }

    items: list[dict] = []
    if offset < explicit_total:
        items = repo_unified.list_fournisseurs(q=q, domaine=domaine, limit=limit, offset=offset)

    remaining = max(0, limit - len(items))
    derived_offset = max(0, offset - explicit_total)
    derived_items: list[dict] = []
    if remaining and domaine is None:
        derived_items = repo_unified.list_extracted_fournisseurs(
            q=q,
            limit=remaining,
            offset=derived_offset,
            exclude_norm_names=explicit_names,
        )

    items.extend(derived_items)
    total = explicit_total
    if domaine is None:
        total += repo_unified.count_extracted_fournisseurs(q=q, exclude_norm_names=explicit_names)

    # Parse JSON fields for list view
    import json
    for f in items:
        for field in ("domaines", "commerciaux"):
            raw = f.get(field)
            if isinstance(raw, str):
                try:
                    f[field] = json.loads(raw)
                except Exception:
                    f[field] = []
            elif f.get(field) is None:
                f[field] = []
    return JSONResponse({"items": items, "total": total})


@router.get("/{fournisseur_id}")
async def get_fournisseur_profile(fournisseur_id: str):
    """Full supplier profile: identity + commerciaux + product catalogue."""
    profile = repo_unified.get_fournisseur_profile(fournisseur_id)
    if profile is None:
        profile = repo_unified.get_extracted_fournisseur_profile(fournisseur_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Fournisseur introuvable.")
    return JSONResponse(profile)


@router.get("/{fournisseur_id}/produits")
async def list_fournisseur_produits(
    fournisseur_id: str,
    q: str | None = Query(None),
    categorie: str | None = Query(None),
    limit: int = Query(200, le=1000),
    offset: int = Query(0),
):
    """List products for a specific supplier."""
    import json
    produits = repo_unified.list_fournisseur_produits(
        fournisseur_id, q=q, categorie=categorie, limit=limit, offset=offset
    )
    extracted = repo_unified.list_extracted_fournisseur_produits(
        fournisseur_id, q=q, categorie=categorie, limit=limit, offset=offset
    )
    produits = repo_unified._merge_product_rows(produits, extracted)
    for p in produits:
        specs = p.get("specifications")
        if isinstance(specs, str) and specs:
            try:
                p["specifications"] = json.loads(specs)
            except Exception:
                p["specifications"] = {}
    return JSONResponse({"items": produits, "total": len(produits)})


@router.patch("/{fournisseur_id}")
async def patch_fournisseur(fournisseur_id: str, body: dict):
    """Partially update a fournisseur (e.g. enrich with online-found contacts)."""
    existing = repo_unified.get_fournisseur(fournisseur_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Fournisseur introuvable.")
    updated = repo_unified.update_fournisseur(fournisseur_id, **body)
    return JSONResponse(updated or {})
