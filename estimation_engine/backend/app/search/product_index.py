from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .. import repo_unified
from ..pipeline.spec_validation import filter_trusted_spec_dict
from .normalizer import normalize_search_text


EmbeddingProvider = Callable[[str], list[float] | None]


SEARCH_TEXT_FIELDS = (
    "designation",
    "name",
    "reference",
    "marque",
    "brand",
    "categorie",
    "category",
    "unite",
    "unit",
    "supplier_name",
    "fournisseur_nom",
    "details",
    "description",
    "description_raw",
    "history_text",
)


def build_product_search_text(row: dict[str, Any]) -> str:
    parts: list[str] = []
    for field in SEARCH_TEXT_FIELDS:
        value = row.get(field)
        if value not in (None, ""):
            parts.append(str(value))

    specs = row.get("specifications") or row.get("specs")
    context = " ".join(str(row.get(field) or "") for field in ("designation", "reference", "supplier_name", "marque"))
    if isinstance(specs, dict):
        trusted_specs, _ = filter_trusted_spec_dict(specs, context_text=context)
        parts.extend(f"{key} {value}" for key, value in trusted_specs.items() if value not in (None, ""))
    elif isinstance(specs, str) and specs.strip():
        try:
            parsed = json.loads(specs)
        except Exception:
            trusted_specs, _ = filter_trusted_spec_dict({"specifications": specs}, context_text=context)
            parts.extend(f"{key} {value}" for key, value in trusted_specs.items() if value not in (None, ""))
        else:
            if isinstance(parsed, dict):
                trusted_specs, _ = filter_trusted_spec_dict(parsed, context_text=context)
                parts.extend(f"{key} {value}" for key, value in trusted_specs.items() if value not in (None, ""))
            else:
                trusted_specs, _ = filter_trusted_spec_dict({"specifications": specs}, context_text=context)
                parts.extend(f"{key} {value}" for key, value in trusted_specs.items() if value not in (None, ""))

    return " | ".join(parts)


def refresh_product(
    product_id: str,
    *,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_model: str = "normalized-text-only",
) -> dict[str, Any] | None:
    row = repo_unified.get_product_for_search(product_id)
    if row is None:
        return None

    source_text = build_product_search_text(row)
    normalized_text = normalize_search_text(source_text)
    embedding: list[float] | None = None
    model_name = embedding_model
    if embedding_provider is not None:
        embedding = embedding_provider(source_text)
        model_name = embedding_model or "external-provider"

    return repo_unified.upsert_product_embedding(
        product_id=product_id,
        embedding_model=model_name,
        normalized_text=normalized_text,
        source_text=source_text,
        embedding=embedding,
    )


def bulk_refresh_products(
    *,
    limit: int | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_model: str = "normalized-text-only",
) -> dict[str, int]:
    refreshed = 0
    skipped = 0
    offset = 0
    batch_size = 500
    remaining = limit

    while True:
        current_limit = batch_size if remaining is None else min(batch_size, remaining)
        if current_limit <= 0:
            break
        rows = repo_unified.list_products_for_indexing(limit=current_limit, offset=offset)
        if not rows:
            break
        for row in rows:
            product_id = row.get("product_id") or row.get("id")
            if not product_id:
                skipped += 1
                continue
            result = refresh_product(
                str(product_id),
                embedding_provider=embedding_provider,
                embedding_model=embedding_model,
            )
            refreshed += 1 if result else 0
            skipped += 0 if result else 1
        offset += len(rows)
        if remaining is not None:
            remaining -= len(rows)
        if len(rows) < current_limit:
            break

    return {"refreshed": refreshed, "skipped": skipped}
