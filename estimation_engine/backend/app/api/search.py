from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from ..search import alias_memory, product_index, product_search
from ..search.maintenance import purge_or_replace_polluted_embeddings
from ..search.normalizer import normalize_search_text
from ..search.schemas import AliasRequest, ProductSearchRequest, ReindexRequest
from ..ai.providers import build_embedding_provider

router = APIRouter()


@router.get("/products")
async def search_products_get(
    query: str = Query(..., min_length=1, max_length=500),
    supplier_id: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    user_id: str | None = None,
    session_id: str | None = None,
    supplier_only: bool = Query(True),
    include_historical_quotes: bool = Query(False),
):
    items = product_search.search_products(
        query,
        supplier_id=supplier_id,
        limit=limit,
        user_id=user_id,
        session_id=session_id,
        supplier_only=supplier_only,
        include_historical_quotes=include_historical_quotes,
    )
    return JSONResponse(
        {
            "query": query,
            "normalized_query": normalize_search_text(query),
            "supplier_only": supplier_only,
            "include_historical_quotes": include_historical_quotes,
            "total": len(items),
            "items": [item.model_dump() for item in items],
        }
    )


@router.post("/products")
async def search_products_post(request: ProductSearchRequest):
    items = product_search.search_products(
        request.query,
        supplier_id=request.supplier_id,
        limit=request.limit,
        user_id=request.user_id,
        session_id=request.session_id,
        supplier_only=request.supplier_only,
        include_historical_quotes=request.include_historical_quotes,
    )
    return JSONResponse(
        {
            "query": request.query,
            "normalized_query": normalize_search_text(request.query),
            "supplier_only": request.supplier_only,
            "include_historical_quotes": request.include_historical_quotes,
            "total": len(items),
            "items": [item.model_dump() for item in items],
        }
    )


@router.post("/aliases")
async def create_search_alias(request: AliasRequest):
    try:
        alias = alias_memory.record_alias(
            failed_query=request.failed_query,
            successful_query=request.successful_query,
            product_id=request.product_id,
            supplier_id=request.supplier_id,
            user_id=request.user_id,
            session_id=request.session_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(alias)


@router.post("/reindex")
async def reindex_products(
    request: ReindexRequest | None = None,
    dry_run: bool = Query(False),
    clear_existing: bool = Query(False),
):
    request = request or ReindexRequest()
    if request.product_id:
        if dry_run:
            return JSONResponse(
                {
                    "dry_run": True,
                    "clear_existing": clear_existing,
                    "products_scanned": 1,
                    "embeddings_deleted": 0,
                    "products_indexed": 0,
                    "specs_accepted": 0,
                    "specs_rejected": 0,
                    "specs_needs_review": 0,
                    "aliases_skipped": 0,
                    "warnings": ["Single-product dry run would refresh this product but did not write product_embeddings."],
                }
            )
        if clear_existing:
            from ..db import get_connection

            with get_connection() as conn:
                deleted = int(
                    conn.execute("SELECT COUNT(*) FROM product_embeddings WHERE product_id = ?", (request.product_id,)).fetchone()[0]
                )
                conn.execute("DELETE FROM product_embeddings WHERE product_id = ?", (request.product_id,))
                conn.commit()
        else:
            deleted = 0
        embedding_provider, embedding_model = build_embedding_provider()
        refreshed = product_index.refresh_product(
            request.product_id,
            embedding_provider=embedding_provider,
            embedding_model=embedding_model,
        )
        return JSONResponse(
            {
                "dry_run": False,
                "clear_existing": clear_existing,
                "products_scanned": 1,
                "embeddings_deleted": deleted,
                "products_indexed": 1 if refreshed else 0,
                "specs_accepted": 0,
                "specs_rejected": 0,
                "specs_needs_review": 0,
                "aliases_skipped": 0,
                "warnings": [] if refreshed else ["Product not found."],
                "item": refreshed,
            }
        )
    return JSONResponse(
        purge_or_replace_polluted_embeddings(
            dry_run=dry_run,
            clear_existing=clear_existing,
            limit=request.limit,
        )
    )
