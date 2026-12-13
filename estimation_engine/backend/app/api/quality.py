from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .. import repo_unified
from ..db import get_connection

router = APIRouter()


@router.get("/summary")
async def quality_summary():
    with get_connection() as conn:
        total_documents = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        total_lines = int(conn.execute("SELECT COUNT(*) FROM line_items").fetchone()[0])
        valid_specs = int(conn.execute("SELECT COUNT(*) FROM extracted_specs WHERE validation_status='valid'").fetchone()[0])
        rejected_specs = int(conn.execute("SELECT COUNT(*) FROM extracted_specs WHERE validation_status='rejected'").fetchone()[0])
        needs_review_specs = int(conn.execute("SELECT COUNT(*) FROM extracted_specs WHERE validation_status='needs_review'").fetchone()[0])
        top_reasons = conn.execute(
            """
            SELECT COALESCE(rejection_reason, 'needs review') AS reason, COUNT(*) AS count
            FROM extracted_specs
            WHERE validation_status IN ('rejected', 'needs_review')
            GROUP BY COALESCE(rejection_reason, 'needs review')
            ORDER BY count DESC, reason ASC
            LIMIT 10
            """
        ).fetchall()
        documents_with_rejections = conn.execute(
            """
            SELECT
                d.document_id,
                COALESCE(d.project_name, f.original_filename) AS title,
                f.original_filename,
                COUNT(*) AS rejected_specs
            FROM extracted_specs es
            JOIN line_items li
              ON es.entity_type = 'line_item'
             AND es.entity_id = li.line_item_id::TEXT
            JOIN documents d ON d.document_id = li.document_id
            JOIN files f ON f.file_id = d.file_id
            WHERE es.validation_status IN ('rejected', 'needs_review')
            GROUP BY d.document_id, d.project_name, f.original_filename
            ORDER BY rejected_specs DESC, d.document_id DESC
            LIMIT 10
            """
        ).fetchall()
        partial_imports = conn.execute(
            """
            SELECT id, import_type, file_name, status, rows_imported, error_text, created_at, finished_at
            FROM database_imports
            WHERE status = 'partial'
            ORDER BY finished_at DESC NULLS LAST, created_at DESC
            LIMIT 20
            """
        ).fetchall()
        rows_needing_review = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM line_items
                WHERE has_math_error = TRUE
                   OR has_price_anomaly = TRUE
                   OR price_flag IS NOT NULL
                   OR name_flag IS NOT NULL
                """
            ).fetchone()[0]
        )
        staged_rows = int(conn.execute("SELECT COUNT(*) FROM line_item_staging").fetchone()[0])

    return JSONResponse(
        repo_unified.make_jsonable(
            {
                "total_documents": total_documents,
                "total_lines": total_lines,
                "valid_specs_count": valid_specs,
                "rejected_specs_count": rejected_specs,
                "needs_review_specs_count": needs_review_specs,
                "top_rejection_reasons": _rows(top_reasons),
                "documents_with_most_rejected_specs": _rows(documents_with_rejections),
                "partial_imports": _rows(partial_imports),
                "rows_needing_review": rows_needing_review,
                "staged_rows": staged_rows,
            }
        )
    )


@router.get("/documents/{document_id}")
async def quality_document_detail(document_id: int):
    with get_connection() as conn:
        specs = conn.execute(
            """
            SELECT es.*, li.description_raw, li.item_ref, li.row_no, li.page_no
            FROM extracted_specs es
            JOIN line_items li
              ON es.entity_type = 'line_item'
             AND es.entity_id = li.line_item_id::TEXT
            WHERE li.document_id = ?
            ORDER BY es.validation_status DESC, li.row_no ASC NULLS LAST, es.created_at DESC
            """,
            (document_id,),
        ).fetchall()
        line_flags = conn.execute(
            """
            SELECT line_item_id, row_no, item_ref, description_raw,
                   price_flag, price_note, name_flag, name_note,
                   has_math_error, has_price_anomaly
            FROM line_items
            WHERE document_id = ?
              AND (
                price_flag IS NOT NULL OR name_flag IS NOT NULL
                OR has_math_error = TRUE OR has_price_anomaly = TRUE
              )
            ORDER BY row_no ASC NULLS LAST, line_item_id ASC
            """,
            (document_id,),
        ).fetchall()
    return JSONResponse({"specs": _rows(specs), "rows_needing_review": _rows(line_flags)})


@router.get("/specs")
async def quality_specs(
    status: str | None = Query(None, pattern="^(valid|rejected|needs_review)$"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    sql = """
        SELECT *
        FROM extracted_specs
        WHERE 1=1
    """
    params: list[object] = []
    if status:
        sql += " AND validation_status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return JSONResponse({"items": _rows(rows)})


def _rows(rows) -> list[dict]:
    return repo_unified.make_jsonable([{key: row[key] for key in row.keys()} for row in rows])

