from __future__ import annotations

import json
from typing import Any

from psycopg.types.json import Json

from ..db import get_connection
from .. import repo_unified
from ..extractors.normalizer import extract_inline_attributes
from ..pipeline.spec_validation import (
    attribute_from_validated,
    filter_trusted_spec_dict,
    validate_attribute_spec,
)
from ..ai.providers import build_embedding_provider
from . import product_index


def revalidate_existing_specs(*, dry_run: bool = True, limit: int | None = None) -> dict[str, Any]:
    stats = {
        "dry_run": dry_run,
        "products_scanned": 0,
        "line_attributes_scanned": 0,
        "specs_accepted": 0,
        "specs_rejected": 0,
        "specs_needs_review": 0,
        "trusted_product_specs_replaced": 0,
        "trusted_attributes_removed": 0,
        "trusted_attributes_updated": 0,
        "inline_attributes_scanned": 0,
        "inline_attributes_added": 0,
        "audit_rows_written": 0,
        "warnings": [],
    }
    _revalidate_product_specs(stats, dry_run=dry_run, limit=limit)
    _revalidate_line_attributes(stats, dry_run=dry_run, limit=limit)
    _backfill_inline_line_attributes(stats, dry_run=dry_run, limit=limit)
    return stats


def rebuild_product_search_index(
    *,
    dry_run: bool = True,
    clear_existing: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    stats = {
        "dry_run": dry_run,
        "clear_existing": clear_existing,
        "products_scanned": 0,
        "embeddings_deleted": 0,
        "products_indexed": 0,
        "specs_accepted": 0,
        "specs_rejected": 0,
        "specs_needs_review": 0,
        "aliases_skipped": 0,
        "warnings": [],
    }

    if clear_existing:
        with get_connection() as conn:
            deleted = int(conn.execute("SELECT COUNT(*) FROM product_embeddings").fetchone()[0])
            stats["embeddings_deleted"] = deleted
            if not dry_run:
                conn.execute("DELETE FROM product_embeddings")
                conn.commit()

    rows = repo_unified.list_products_for_indexing(limit=limit or 10000, offset=0)
    stats["products_scanned"] = len(rows)
    embedding_provider, embedding_model = build_embedding_provider()
    for row in rows:
        specs = _parse_specs(row.get("specifications"))
        if isinstance(specs, dict):
            context = _product_context(row)
            _, audited = filter_trusted_spec_dict(specs, context_text=context)
            stats["specs_accepted"] += sum(1 for spec in audited if spec.validation_status == "valid")
            stats["specs_rejected"] += sum(1 for spec in audited if spec.validation_status == "rejected")
            stats["specs_needs_review"] += sum(1 for spec in audited if spec.validation_status == "needs_review")
        if dry_run:
            continue
        product_id = row.get("product_id") or row.get("id")
        if not product_id:
            stats["warnings"].append("Product row without product_id skipped.")
            continue
        try:
            product_index.refresh_product(
                str(product_id),
                embedding_provider=embedding_provider,
                embedding_model=embedding_model,
            )
        except Exception as exc:
            stats["warnings"].append(f"Embedding provider failed for {product_id}; indexed normalized text only: {exc}")
            product_index.refresh_product(str(product_id))
        stats["products_indexed"] += 1

    if dry_run:
        stats["warnings"].append(f"Dry run only: {stats['products_scanned']} products would be reindexed.")
    return stats


def purge_or_replace_polluted_embeddings(
    *,
    dry_run: bool = True,
    clear_existing: bool = True,
    limit: int | None = None,
) -> dict[str, Any]:
    revalidation = revalidate_existing_specs(dry_run=dry_run, limit=limit)
    reindex = rebuild_product_search_index(dry_run=dry_run, clear_existing=clear_existing, limit=limit)
    return {
        **reindex,
        "revalidation": revalidation,
        "specs_accepted": revalidation["specs_accepted"],
        "specs_rejected": revalidation["specs_rejected"],
        "specs_needs_review": revalidation["specs_needs_review"],
        "warnings": [*revalidation.get("warnings", []), *reindex.get("warnings", [])],
    }


def _revalidate_product_specs(stats: dict[str, Any], *, dry_run: bool, limit: int | None) -> None:
    rows = repo_unified.list_products_for_indexing(limit=limit or 10000, offset=0)
    stats["products_scanned"] = len(rows)
    for row in rows:
        product_id = str(row.get("product_id") or row.get("id") or "")
        specs = _parse_specs(row.get("specifications"))
        if not product_id or not isinstance(specs, dict):
            continue
        trusted, audited = filter_trusted_spec_dict(specs, context_text=_product_context(row))
        stats["specs_accepted"] += sum(1 for spec in audited if spec.validation_status == "valid")
        stats["specs_rejected"] += sum(1 for spec in audited if spec.validation_status == "rejected")
        stats["specs_needs_review"] += sum(1 for spec in audited if spec.validation_status == "needs_review")
        if trusted != specs:
            stats["trusted_product_specs_replaced"] += 1
        if dry_run:
            continue
        with get_connection() as conn:
            conn.execute(
                """
                DELETE FROM extracted_specs
                WHERE entity_type = 'fournisseur_produit'
                  AND entity_id = ?
                  AND validation_status = 'valid'
                """,
                (product_id,),
            )
            conn.execute(
                "UPDATE fournisseur_produits SET specifications = ? WHERE id = ?",
                (json.dumps(trusted, ensure_ascii=False) if trusted else None, product_id),
            )
            conn.commit()
        for spec in audited:
            repo_unified.create_extracted_spec(
                entity_type="fournisseur_produit",
                entity_id=product_id,
                spec_type=spec.type,
                value_text=spec.value,
                unit_code=spec.unit,
                raw_match=spec.raw_match,
                normalized_value=spec.normalized_value,
                confidence=spec.confidence,
                source_document=str(row.get("source_file") or ""),
                validation_status=spec.validation_status,
                rejection_reason=spec.rejection_reason,
                metadata=spec.to_dict(),
            )
            stats["audit_rows_written"] += 1


def _revalidate_line_attributes(stats: dict[str, Any], *, dry_run: bool, limit: int | None) -> None:
    sql = """
        SELECT
            a.*,
            li.line_item_id,
            li.document_id,
            li.description_raw,
            li.page_no,
            li.row_no,
            f.original_filename,
            ss.span_id AS source_span_id
        FROM attributes a
        JOIN line_items li
          ON a.entity_type = 'line_item'
         AND a.entity_id = li.line_item_id
        JOIN documents d ON d.document_id = li.document_id
        JOIN files f ON f.file_id = d.file_id
        LEFT JOIN source_spans ss
          ON ss.entity_type = 'line_item'
         AND ss.entity_id = li.line_item_id
        WHERE a.entity_type = 'line_item'
        ORDER BY li.document_id ASC, li.line_item_id ASC, a.attribute_id ASC
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (limit or 100000,)).fetchall()
    items = repo_unified.make_jsonable([{key: row[key] for key in row.keys()} for row in rows])
    stats["line_attributes_scanned"] = len(items)

    if not dry_run:
        line_ids = sorted({str(item["line_item_id"]) for item in items})
        with get_connection() as conn:
            for line_id in line_ids:
                conn.execute(
                    """
                    DELETE FROM extracted_specs
                    WHERE entity_type = 'line_item'
                      AND entity_id = ?
                      AND validation_status = 'valid'
                    """,
                    (line_id,),
                )
            conn.commit()

    for item in items:
        attr = {
            "attribute_group": item.get("attribute_group"),
            "attribute_name": item.get("attribute_name"),
            "attribute_name_raw": item.get("attribute_name_raw"),
            "value_text": item.get("value_text"),
            "value_number": item.get("value_number"),
            "unit_code": item.get("unit_code"),
            "source_excerpt": item.get("source_excerpt"),
        }
        validated = validate_attribute_spec(
            attr,
            context_text=item.get("description_raw"),
            source_document=item.get("original_filename"),
            source_page=item.get("page_no"),
            source_row=item.get("row_no"),
            source_span_id=item.get("source_span_id"),
        )
        if validated.validation_status == "valid":
            stats["specs_accepted"] += 1
        elif validated.validation_status == "rejected":
            stats["specs_rejected"] += 1
        else:
            stats["specs_needs_review"] += 1
        if dry_run:
            continue

        attribute_id = int(item["attribute_id"])
        if validated.validation_status == "valid":
            trusted = attribute_from_validated(validated)
            with get_connection() as conn:
                conn.execute(
                    """
                    UPDATE attributes
                    SET attribute_group = ?,
                        attribute_name = ?,
                        attribute_name_raw = ?,
                        value_text = ?,
                        value_number = ?,
                        unit_code = ?,
                        source_page = ?,
                        source_excerpt = ?,
                        value_json = ?
                    WHERE attribute_id = ?
                    """,
                    (
                        trusted.get("attribute_group"),
                        trusted.get("attribute_name"),
                        trusted.get("attribute_name_raw"),
                        trusted.get("value_text"),
                        trusted.get("value_number"),
                        trusted.get("unit_code"),
                        trusted.get("source_page"),
                        trusted.get("source_excerpt"),
                        Json(trusted.get("value_json")),
                        attribute_id,
                    ),
                )
                conn.commit()
            stats["trusted_attributes_updated"] += 1
        else:
            with get_connection() as conn:
                conn.execute("DELETE FROM attributes WHERE attribute_id = ?", (attribute_id,))
                conn.commit()
            stats["trusted_attributes_removed"] += 1
            attribute_id = None

        repo_unified.create_extracted_spec(
            entity_type="line_item",
            entity_id=item["line_item_id"],
            attribute_id=attribute_id,
            spec_type=validated.type,
            value_text=validated.value,
            unit_code=validated.unit,
            raw_match=validated.raw_match,
            normalized_value=validated.normalized_value,
            confidence=validated.confidence,
            source_document=validated.source_document,
            source_page=validated.source_page,
            source_row=validated.source_row,
            source_span_id=validated.source_span_id,
            validation_status=validated.validation_status,
            rejection_reason=validated.rejection_reason,
            metadata=validated.to_dict(),
        )
        stats["audit_rows_written"] += 1


def _backfill_inline_line_attributes(stats: dict[str, Any], *, dry_run: bool, limit: int | None) -> None:
    sql = """
        SELECT
            li.line_item_id,
            li.document_id,
            li.description_raw,
            li.page_no,
            li.row_no,
            f.original_filename,
            ss.span_id AS source_span_id
        FROM line_items li
        JOIN documents d ON d.document_id = li.document_id
        JOIN files f ON f.file_id = d.file_id
        LEFT JOIN source_spans ss
          ON ss.entity_type = 'line_item'
         AND ss.entity_id = li.line_item_id
        ORDER BY li.document_id ASC, li.line_item_id ASC
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (limit or 100000,)).fetchall()
        existing_rows = conn.execute(
            """
            SELECT entity_id, attribute_name, value_text, unit_code
            FROM attributes
            WHERE entity_type = 'line_item'
            """
        ).fetchall()
    existing = {
        (str(row["entity_id"]), str(row["attribute_name"] or ""), str(row["value_text"] or ""), str(row["unit_code"] or ""))
        for row in existing_rows
    }
    items = repo_unified.make_jsonable([{key: row[key] for key in row.keys()} for row in rows])

    for item in items:
        line_id = str(item["line_item_id"])
        candidates = extract_inline_attributes(item.get("description_raw") or "")
        stats["inline_attributes_scanned"] += len(candidates)
        for candidate in candidates:
            validated = validate_attribute_spec(
                candidate,
                context_text=item.get("description_raw"),
                source_document=item.get("original_filename"),
                source_page=item.get("page_no"),
                source_row=item.get("row_no"),
                source_span_id=item.get("source_span_id"),
            )
            key = (
                line_id,
                str(validated.attribute_name or validated.type or ""),
                str(validated.value or ""),
                str(validated.unit or ""),
            )
            if key in existing:
                continue
            if validated.validation_status == "valid":
                stats["specs_accepted"] += 1
            elif validated.validation_status == "rejected":
                stats["specs_rejected"] += 1
            else:
                stats["specs_needs_review"] += 1
            if dry_run:
                continue

            attribute_id: int | None = None
            if validated.validation_status == "valid":
                trusted = attribute_from_validated(validated)
                attribute_id = repo_unified._create_attribute(  # noqa: SLF001 - maintenance backfill reuses repo persistence.
                    entity_type="line_item",
                    entity_id=int(item["line_item_id"]),
                    **trusted,
                )
                existing.add(key)
                stats["inline_attributes_added"] += 1
            repo_unified.create_extracted_spec(
                entity_type="line_item",
                entity_id=item["line_item_id"],
                attribute_id=attribute_id,
                spec_type=validated.type,
                value_text=validated.value,
                unit_code=validated.unit,
                raw_match=validated.raw_match,
                normalized_value=validated.normalized_value,
                confidence=validated.confidence,
                source_document=validated.source_document,
                source_page=validated.source_page,
                source_row=validated.source_row,
                source_span_id=validated.source_span_id,
                validation_status=validated.validation_status,
                rejection_reason=validated.rejection_reason,
                metadata=validated.to_dict(),
            )
            stats["audit_rows_written"] += 1


def _parse_specs(value: Any) -> Any:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except Exception:
            return {"specifications": value}
    return None


def _product_context(row: dict[str, Any]) -> str:
    return " ".join(
        str(row.get(key) or "")
        for key in ("designation", "reference", "marque", "supplier_name", "source_file")
    )
