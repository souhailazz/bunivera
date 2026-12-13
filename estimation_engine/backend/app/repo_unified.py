from __future__ import annotations

import decimal

# --- Global utility for JSON serialization ---
def make_jsonable(val):
    if isinstance(val, decimal.Decimal):
        try:
            f = float(val)
            if f == float('inf') or f == float('-inf') or f != f:
                return str(val)
            return f
        except Exception:
            return str(val)
    elif isinstance(val, (datetime, date)):
        return val.isoformat()
    elif isinstance(val, dict):
        return {k: make_jsonable(v) for k, v in val.items()}
    elif isinstance(val, list):
        return [make_jsonable(v) for v in val]
    elif isinstance(val, tuple):
        return tuple(make_jsonable(v) for v in val)
    return val

import json
import hashlib
import mimetypes
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from psycopg.types.json import Json
from app.customer_identity import is_customer_identity

from .config import settings
from .db import get_connection
from .extractors.normalizer import extract_inline_attributes, normalize_text
from .search.normalizer import normalize_search_text
from .pipeline.quality import (
    PipelineValidationError,
    classify_line_item,
    infer_supplier_profile,
    is_junk_row,
    is_reviewable_product_line,
    is_unpriced_technical_product_line,
    money,
    normalize_line_for_commit,
    parse_numeric_value,
    sanitize_text,
    validate_document_before_commit,
)
from .pipeline.spec_validation import (
    attribute_from_validated,
    filter_trusted_spec_dict,
    validate_attribute_spec,
)

UNSET = object()
PROCESSED_FILE_STATUSES = {"parsed", "ocr_needed"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    import decimal
    # The make_jsonable function is now defined globally above
    
    if row is None:
        return None
    return {key: make_jsonable(row[key]) for key in row.keys()}


def _rows_to_dicts(rows: list[Any]) -> list[dict[str, Any]]:
    import decimal
    # The make_jsonable function is now defined globally above
    return [
        {key: make_jsonable(row[key]) for key in row.keys()}
        for row in rows
    ]


def _new_id() -> str:
    return uuid.uuid4().hex


def _is_client_side_identity(value: Any) -> bool:
    return is_customer_identity(value)


def _ensure_quality_schema() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS repair_issues (
                issue_id BIGSERIAL PRIMARY KEY,
                issue_category TEXT NOT NULL,
                table_name TEXT NOT NULL,
                row_id TEXT NOT NULL,
                column_name TEXT,
                diagnosis TEXT NOT NULL,
                fix_sql TEXT NOT NULL,
                fix_status TEXT NOT NULL DEFAULT 'GENERATED',
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS line_item_staging (
                staging_id BIGSERIAL PRIMARY KEY,
                file_id BIGINT REFERENCES files(file_id) ON DELETE CASCADE,
                document_id BIGINT REFERENCES documents(document_id) ON DELETE CASCADE,
                source_file TEXT,
                row_no INT,
                raw_line JSONB NOT NULL,
                rejection_reasons TEXT NOT NULL,
                confidence NUMERIC(5,2),
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS line_item_review_events (
                event_id BIGSERIAL PRIMARY KEY,
                line_item_id BIGINT NOT NULL REFERENCES line_items(line_item_id) ON DELETE CASCADE,
                project_id BIGINT REFERENCES projects(project_id) ON DELETE CASCADE,
                reviewer_id TEXT NOT NULL,
                action TEXT NOT NULL,
                previous_values JSONB,
                new_values JSONB,
                reason TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_review_events_line_item
                ON line_item_review_events(line_item_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_review_events_project
                ON line_item_review_events(project_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS requirement_review_events (
                event_id BIGSERIAL PRIMARY KEY,
                requirement_id TEXT NOT NULL REFERENCES cps_requirements(id) ON DELETE CASCADE,
                project_id BIGINT REFERENCES projects(project_id) ON DELETE CASCADE,
                reviewer_id TEXT NOT NULL,
                action TEXT NOT NULL,
                previous_values JSONB,
                new_values JSONB,
                reason TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_review_events_requirement
                ON requirement_review_events(requirement_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_review_events_requirement_project
                ON requirement_review_events(project_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS estimate_runs (
                estimate_id TEXT PRIMARY KEY,
                project_id BIGINT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                target_currency TEXT,
                config_json JSONB,
                subtotal_ht NUMERIC(18,2),
                total_cost_ht NUMERIC(18,2),
                total_sell_ht NUMERIC(18,2),
                price_coverage NUMERIC(8,4),
                auto_processed_ratio NUMERIC(8,4),
                warnings_json JSONB,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS estimate_lines (
                estimate_line_id BIGSERIAL PRIMARY KEY,
                estimate_id TEXT NOT NULL REFERENCES estimate_runs(estimate_id) ON DELETE CASCADE,
                line_item_id BIGINT REFERENCES line_items(line_item_id) ON DELETE SET NULL,
                product_id TEXT,
                supplier_id TEXT,
                source_file TEXT,
                source_url TEXT,
                price_valid_until TEXT,
                price_basis TEXT,
                pricing_scope TEXT,
                pricing_kind TEXT,
                source_price_ht NUMERIC(18,4),
                source_price_unit TEXT,
                conversion_factor NUMERIC(18,8),
                conversion_note TEXT,
                source_page INT,
                source_row INT,
                candidate_alternatives JSONB,
                designation TEXT NOT NULL,
                quantity NUMERIC(18,4),
                unit_code TEXT,
                unit_price_ht NUMERIC(18,2),
                currency TEXT,
                line_total_ht NUMERIC(18,2),
                automation_status TEXT NOT NULL,
                match_score NUMERIC(8,4),
                match_reasons JSONB,
                warnings_json JSONB,
                review_status TEXT NOT NULL DEFAULT 'pending',
                reviewed_by TEXT,
                reviewed_at TIMESTAMP,
                review_note TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_estimate_runs_project
                ON estimate_runs(project_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_estimate_lines_estimate
                ON estimate_lines(estimate_id);

            CREATE TABLE IF NOT EXISTS project_automation_runs (
                automation_run_id TEXT PRIMARY KEY,
                project_id        BIGINT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                estimate_id        TEXT REFERENCES estimate_runs(estimate_id) ON DELETE SET NULL,
                status             TEXT NOT NULL,
                document_ids      JSONB,
                result_json       JSONB,
                warnings_json     JSONB,
                created_at        TIMESTAMP DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_project_automation_runs_project
                ON project_automation_runs(project_id, created_at DESC);
            """
        )

        def _col_exists(table: str, column: str) -> bool:
            return conn.execute(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_schema='public' AND table_name=%s AND column_name=%s
                """,
                (table, column),
            ).fetchone() is not None

        for column, ddl in {
            "raw_extracted_total": "ALTER TABLE line_items ADD COLUMN raw_extracted_total NUMERIC(18,2)",
            "price_flag": "ALTER TABLE line_items ADD COLUMN price_flag TEXT",
            "price_note": "ALTER TABLE line_items ADD COLUMN price_note TEXT",
            "math_note": "ALTER TABLE line_items ADD COLUMN math_note TEXT",
            "name_flag": "ALTER TABLE line_items ADD COLUMN name_flag TEXT",
            "name_note": "ALTER TABLE line_items ADD COLUMN name_note TEXT",
        }.items():
            if not _col_exists("line_items", column):
                conn.execute(ddl)

        for column, ddl in {
            "review_status": "ALTER TABLE line_items ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'",
            "value_state": "ALTER TABLE line_items ADD COLUMN value_state TEXT NOT NULL DEFAULT 'extracted'",
            "reviewed_by": "ALTER TABLE line_items ADD COLUMN reviewed_by TEXT",
            "reviewed_at": "ALTER TABLE line_items ADD COLUMN reviewed_at TIMESTAMP",
            "is_manual": "ALTER TABLE line_items ADD COLUMN is_manual BOOLEAN NOT NULL DEFAULT FALSE",
            "selected_product_id": "ALTER TABLE line_items ADD COLUMN selected_product_id TEXT",
            "selected_supplier_id": "ALTER TABLE line_items ADD COLUMN selected_supplier_id TEXT",
            "price_source": "ALTER TABLE line_items ADD COLUMN price_source TEXT",
            "price_provenance": "ALTER TABLE line_items ADD COLUMN price_provenance TEXT",
        }.items():
            if not _col_exists("line_items", column):
                conn.execute(ddl)

        if not _col_exists("estimate_lines", "source_url"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_url TEXT")
        if not _col_exists("estimate_lines", "price_valid_until"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN price_valid_until TEXT")
        if not _col_exists("estimate_lines", "price_basis"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN price_basis TEXT")
        if not _col_exists("estimate_lines", "pricing_scope"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN pricing_scope TEXT")
        if not _col_exists("estimate_lines", "pricing_kind"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN pricing_kind TEXT")
        for column, ddl in {
            "source_price_ht": "ALTER TABLE estimate_lines ADD COLUMN source_price_ht NUMERIC(18,4)",
            "source_price_unit": "ALTER TABLE estimate_lines ADD COLUMN source_price_unit TEXT",
            "conversion_factor": "ALTER TABLE estimate_lines ADD COLUMN conversion_factor NUMERIC(18,8)",
            "conversion_note": "ALTER TABLE estimate_lines ADD COLUMN conversion_note TEXT",
        }.items():
            if not _col_exists("estimate_lines", column):
                conn.execute(ddl)
        if not _col_exists("estimate_lines", "source_page"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_page INT")
        if not _col_exists("estimate_lines", "source_row"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_row INT")
        if not _col_exists("estimate_lines", "candidate_alternatives"):
            conn.execute("ALTER TABLE estimate_lines ADD COLUMN candidate_alternatives JSONB")
        for column, ddl in {
            "review_status": "ALTER TABLE estimate_lines ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'",
            "reviewed_by": "ALTER TABLE estimate_lines ADD COLUMN reviewed_by TEXT",
            "reviewed_at": "ALTER TABLE estimate_lines ADD COLUMN reviewed_at TIMESTAMP",
            "review_note": "ALTER TABLE estimate_lines ADD COLUMN review_note TEXT",
        }.items():
            if not _col_exists("estimate_lines", column):
                conn.execute(ddl)

        for column, ddl in {
            "supplier_flag": "ALTER TABLE documents ADD COLUMN supplier_flag TEXT",
            "supplier_note": "ALTER TABLE documents ADD COLUMN supplier_note TEXT",
            "total_flag": "ALTER TABLE documents ADD COLUMN total_flag TEXT",
            "total_note": "ALTER TABLE documents ADD COLUMN total_note TEXT",
            "duplicate_flag": "ALTER TABLE documents ADD COLUMN duplicate_flag TEXT",
            "duplicate_note": "ALTER TABLE documents ADD COLUMN duplicate_note TEXT",
            "date_flag": "ALTER TABLE documents ADD COLUMN date_flag TEXT",
            "date_note": "ALTER TABLE documents ADD COLUMN date_note TEXT",
        }.items():
            if not _col_exists("documents", column):
                conn.execute(ddl)

        for column, ddl in {
            "data_flag": "ALTER TABLE fournisseurs ADD COLUMN data_flag TEXT",
            "data_note": "ALTER TABLE fournisseurs ADD COLUMN data_note TEXT",
        }.items():
            if not _col_exists("fournisseurs", column):
                conn.execute(ddl)

        conn.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conname = 'chk_total_matches'
                ) THEN
                    ALTER TABLE line_items
                    ADD CONSTRAINT chk_total_matches
                    CHECK (
                        quantity IS NULL
                        OR unit_price_ht IS NULL
                        OR line_total_ht IS NULL
                        OR abs(line_total_ht - round(quantity * unit_price_ht, 2)) < 0.03
                    ) NOT VALID;
                END IF;
            END $$;
            """
        )
        conn.commit()


def record_repair_issue(
    *,
    issue_category: str,
    table_name: str,
    row_id: str,
    diagnosis: str,
    fix_sql: str,
    column_name: str | None = None,
    fix_status: str = "GENERATED",
) -> None:
    _ensure_quality_schema()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO repair_issues
                (issue_category, table_name, row_id, column_name, diagnosis, fix_sql, fix_status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (issue_category, table_name, row_id, column_name, diagnosis, fix_sql, fix_status),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# Canonical files / documents / lines / attributes
# ---------------------------------------------------------------------------


def upsert_file_record(
    file_path: Path,
    *,
    original_filename: str,
    source_name: str = "upload",
    ingestion_status: str = "pending",
    language_code: str | None = "fr",
    ocr_used: bool = False,
    ocr_confidence: float | None = None,
    parse_confidence: float | None = None,
) -> int:
    file_hash = _hash_file(file_path)
    file_type = file_path.suffix.lower().lstrip(".") or None
    mime_type = mimetypes.guess_type(original_filename)[0]
    page_count, sheet_count = _count_pages_and_sheets(file_path)

    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO files
                (source_name, original_filename, file_type, mime_type,
                 file_hash, language_code, page_count, sheet_count,
                 ingestion_status, ocr_used, ocr_confidence, parse_confidence)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (file_hash) DO UPDATE SET
                source_name = EXCLUDED.source_name,
                original_filename = EXCLUDED.original_filename,
                file_type = EXCLUDED.file_type,
                mime_type = EXCLUDED.mime_type,
                language_code = EXCLUDED.language_code,
                page_count = EXCLUDED.page_count,
                sheet_count = EXCLUDED.sheet_count,
                ingestion_status = EXCLUDED.ingestion_status,
                ocr_used = EXCLUDED.ocr_used,
                ocr_confidence = EXCLUDED.ocr_confidence,
                parse_confidence = EXCLUDED.parse_confidence
            RETURNING file_id
            """,
            (
                source_name,
                original_filename,
                file_type,
                mime_type,
                file_hash,
                language_code,
                page_count,
                sheet_count,
                ingestion_status,
                ocr_used,
                ocr_confidence,
                parse_confidence,
            ),
        ).fetchone()
        conn.commit()
    return int(row["file_id"])


def get_file_by_hash(file_hash: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM files WHERE file_hash = ?",
            (file_hash,),
        ).fetchone()
        file_row = _row_to_dict(row)
        if file_row is None:
            return None

        document_row = conn.execute(
            """
            SELECT d.document_id, d.document_type, COUNT(li.line_item_id) AS line_items
            FROM documents d
            LEFT JOIN line_items li ON li.document_id = d.document_id
            WHERE d.file_id = ?
            GROUP BY d.document_id, d.document_type, d.created_at
            ORDER BY d.created_at DESC, d.document_id DESC
            LIMIT 1
            """,
            (file_row["file_id"],),
        ).fetchone()
        run_row = conn.execute(
            """
            SELECT run_id, status AS run_status, rows_extracted
            FROM ingestion_runs
            WHERE file_id = ?
            ORDER BY started_at DESC NULLS LAST, run_id DESC
            LIMIT 1
            """,
            (file_row["file_id"],),
        ).fetchone()

    document = _row_to_dict(document_row) or {}
    latest_run = _row_to_dict(run_row) or {}
    file_row.update(
        {
            "document_id": document.get("document_id"),
            "document_type": document.get("document_type"),
            "line_items": int(document.get("line_items") or 0),
            "latest_run_id": latest_run.get("run_id"),
            "latest_run_status": latest_run.get("run_status"),
            "latest_run_rows": latest_run.get("rows_extracted"),
        }
    )
    return file_row


def get_document_source_file(document_id: int) -> dict[str, Any] | None:
    """Resolve a persisted document to its verified local source file.

    The database deliberately stores the upload filename, not an arbitrary
    filesystem path. Resolve only below the configured storage root and verify
    the recorded SHA-256 before a caller can serve the document.
    """
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT d.document_id, d.file_id, f.original_filename, f.source_name,
                   f.file_hash, f.mime_type, f.page_count
            FROM documents d
            JOIN files f ON f.file_id = d.file_id
            WHERE d.document_id = ?
            """,
            (document_id,),
        ).fetchone()
    if row is None:
        return None

    root = settings.storage_root.resolve()
    filename = Path(str(row["original_filename"] or row["source_name"] or "upload.bin")).name
    source_name = str(row["source_name"] or "").strip()
    candidates: list[Path] = []
    if source_name:
        source_path = Path(source_name)
        if not source_path.is_absolute():
            source_path = settings.storage_root / source_path
        candidates.append(source_path)
    candidates.extend(settings.storage_root.rglob(filename))

    seen: set[str] = set()
    expected_hash = str(row["file_hash"] or "").lower()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved).lower()
        if key in seen or not resolved.is_file():
            continue
        seen.add(key)
        if root not in resolved.parents:
            continue
        if expected_hash and _hash_file(resolved).lower() != expected_hash:
            continue
        return {
            "document_id": int(row["document_id"]),
            "file_id": int(row["file_id"]),
            "path": resolved,
            "filename": filename,
            "media_type": row["mime_type"] or mimetypes.guess_type(filename)[0] or "application/octet-stream",
            "page_count": row["page_count"],
            "file_hash": expected_hash,
        }
    return None


def get_document_reprocess_info(project_id: int, document_id: int) -> dict[str, Any] | None:
    """Return a safe, source-verified reprocess plan for one dossier document.

    Reprocessing is deliberately narrow: it is currently intended for local
    Excel schedules whose canonical rows were lost to an old quality gate.
    The plan refuses documents with review activity, manual values, approved
    supplier selections, or estimate references because replacing those rows
    would erase a user's work or detach a published estimate.
    """
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT d.document_id, d.project_id, d.file_id, d.document_type,
                   f.original_filename, f.file_hash, f.mime_type
            FROM documents d
            JOIN files f ON f.file_id = d.file_id
            WHERE d.document_id = ? AND d.project_id = ?
            """,
            (document_id, project_id),
        ).fetchone()
        if row is None:
            return None

        line_state = conn.execute(
            """
            SELECT
                COUNT(*) AS line_count,
                COUNT(*) FILTER (
                    WHERE COALESCE(li.review_status, 'pending') <> 'pending'
                       OR li.reviewed_by IS NOT NULL
                       OR COALESCE(li.is_manual, FALSE) = TRUE
                       OR li.selected_product_id IS NOT NULL
                ) AS protected_line_count,
                COUNT(*) FILTER (
                    WHERE EXISTS (
                        SELECT 1 FROM line_item_review_events ev
                        WHERE ev.line_item_id = li.line_item_id
                    )
                ) AS reviewed_line_count,
                COUNT(*) FILTER (
                    WHERE EXISTS (
                        SELECT 1 FROM estimate_lines el
                        WHERE el.line_item_id = li.line_item_id
                    )
                ) AS estimate_reference_count
            FROM line_items li
            WHERE li.document_id = ?
            """,
            (document_id,),
        ).fetchone()
        requirement_state = conn.execute(
            """
            SELECT
                COUNT(*) AS requirement_count,
                COUNT(*) FILTER (
                    WHERE EXISTS (
                        SELECT 1 FROM requirement_review_events ev
                        WHERE ev.requirement_id = cr.id
                    )
                ) AS reviewed_requirement_count
            FROM cps_requirements cr
            WHERE cr.document_id = ?
            """,
            (document_id,),
        ).fetchone()

    source = get_document_source_file(document_id)
    if source is None:
        return None

    filename = str(row["original_filename"] or source["filename"] or "")
    suffix = Path(filename).suffix.lower()
    reasons: list[str] = []
    if suffix not in {".xls", ".xlsx", ".xlsm"}:
        reasons.append("only Excel schedule reprocessing is enabled")
    if int(line_state["protected_line_count"] or 0) > 0:
        reasons.append("document contains corrected, approved, manual, or selected line values")
    if int(line_state["reviewed_line_count"] or 0) > 0:
        reasons.append("document contains line review history")
    if int(requirement_state["reviewed_requirement_count"] or 0) > 0:
        reasons.append("document contains requirement review history")
    if int(line_state["estimate_reference_count"] or 0) > 0:
        reasons.append("document lines are referenced by a persisted estimate")

    return {
        "project_id": int(project_id),
        "document_id": int(document_id),
        "file_id": int(row["file_id"]),
        "document_type": row["document_type"],
        "filename": filename,
        "file_hash": str(row["file_hash"] or "").lower(),
        "mime_type": row["mime_type"],
        "path": source["path"],
        "line_count": int(line_state["line_count"] or 0),
        "requirement_count": int(requirement_state["requirement_count"] or 0),
        "protected": bool(reasons),
        "protection_reasons": reasons,
    }


def get_narrative_refresh_info(project_id: int, document_id: int) -> dict[str, Any] | None:
    """Return a guarded preflight for native-only narrative refresh.

    This operation replaces derived CPS/CCTP/RC requirement rows and their
    catalogue matches only when no requirement has review history. BOQ rows,
    estimates and source files are intentionally outside this operation.
    """
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT d.document_id, d.project_id, d.file_id, d.document_type,
                   f.original_filename, f.file_hash, f.mime_type,
                   COUNT(DISTINCT cr.id) AS requirement_count,
                   COUNT(DISTINCT rm.id) AS match_count,
                   COUNT(DISTINCT ev.event_id) AS review_event_count,
                   COUNT(*) FILTER (
                       WHERE COALESCE(cr.metadata->>'review_status', 'pending')
                             IN ('approved', 'rejected', 'needs_correction')
                   ) AS reviewed_metadata_count
            FROM documents d
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN cps_requirements cr ON cr.document_id = d.document_id
            LEFT JOIN requirement_matches rm ON rm.requirement_id = cr.id
            LEFT JOIN requirement_review_events ev ON ev.requirement_id = cr.id
            WHERE d.document_id = ? AND d.project_id = ?
            GROUP BY d.document_id, d.project_id, d.file_id, d.document_type,
                     f.original_filename, f.file_hash, f.mime_type
            """,
            (document_id, project_id),
        ).fetchone()
    if row is None:
        return None

    filename = str(row["original_filename"] or "")
    canonical_type = _canonical_dossier_type(row["document_type"], filename)
    reasons: list[str] = []
    if Path(filename).suffix.lower() != ".pdf":
        reasons.append("native narrative refresh is limited to PDF sources")
    if canonical_type not in {"CCTP", "CPS", "RC", "CCAP"}:
        reasons.append("document is not a supported narrative dossier type")
    if int(row["review_event_count"] or 0) > 0:
        reasons.append("document contains requirement review history")
    if int(row["reviewed_metadata_count"] or 0) > 0:
        reasons.append("document contains reviewed requirement metadata")

    source = get_document_source_file(document_id)
    if source is None:
        reasons.append("verified source file is unavailable")

    return {
        "project_id": int(project_id),
        "document_id": int(document_id),
        "file_id": int(row["file_id"]),
        "document_type": canonical_type,
        "filename": filename,
        "file_hash": str(row["file_hash"] or "").lower(),
        "mime_type": row["mime_type"],
        "requirement_count": int(row["requirement_count"] or 0),
        "match_count": int(row["match_count"] or 0),
        "review_event_count": int(row["review_event_count"] or 0),
        "protected": bool(reasons),
        "protection_reasons": reasons,
    }


def refresh_native_narrative_requirements(
    project_id: int,
    document_id: int,
    *,
    expected_source_sha256: str,
) -> dict[str, Any]:
    """Replace one unreviewed document's narrative requirements natively.

    The source hash is checked before extraction and the review guard is
    checked again in the write transaction. No OCR, LLM, line-item or estimate
    mutation occurs here.
    """
    plan = get_narrative_refresh_info(project_id, document_id)
    if plan is None:
        raise LookupError("Document not found for project")
    expected = str(expected_source_sha256 or "").strip().lower()
    actual = str(plan.get("file_hash") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("expected_source_sha256 must be a SHA-256 hex digest")
    if expected != actual:
        raise ValueError("source hash changed; narrative refresh aborted")
    if plan["protected"]:
        raise ValueError("narrative refresh refused: " + "; ".join(plan["protection_reasons"]))

    source = get_document_source_file(document_id)
    if source is None:
        raise LookupError("Verified source file is unavailable")

    from .pipeline.orchestrator import extract_native_narrative_requirements

    extracted = extract_native_narrative_requirements(source["path"])
    requirements = extracted.get("requirements") or []
    if not requirements:
        raise ValueError("native narrative refresh produced no reviewable requirements")

    now = _utc_now()
    stored_count = 0
    with get_connection() as conn:
        protected = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM requirement_review_events ev
            JOIN cps_requirements cr ON cr.id = ev.requirement_id
            WHERE cr.document_id = ?
            """,
            (document_id,),
        ).fetchone()
        if int(protected["count"] or 0) > 0:
            raise ValueError("narrative refresh refused: requirement review history appeared during refresh")

        conn.execute(
            """
            DELETE FROM requirement_matches
            WHERE requirement_id IN (
                SELECT id FROM cps_requirements WHERE document_id = ?
            )
            """,
            (document_id,),
        )
        conn.execute("DELETE FROM cps_requirements WHERE document_id = ?", (document_id,))

        for requirement in requirements:
            metadata = dict(requirement.get("metadata") or {})
            metadata["refresh_mode"] = "native_only"
            metadata["refreshed_at"] = now
            conn.execute(
                """
                INSERT INTO cps_requirements
                    (id, document_id, dossier_id, designation,
                     normalized_designation, quantity, unit, location,
                     confidence, source_span_id, metadata, created_at, updated_at)
                VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                """,
                (
                    _new_id(),
                    document_id,
                    requirement["designation"],
                    normalize_search_text(requirement["designation"]),
                    requirement.get("quantity"),
                    requirement.get("unit"),
                    requirement.get("location"),
                    requirement.get("confidence"),
                    Json(metadata),
                    now,
                    now,
                ),
            )
            stored_count += 1
        conn.commit()

    return {
        "project_id": int(project_id),
        "document_id": int(document_id),
        "filename": plan["filename"],
        "source_sha256": actual,
        "refresh_mode": "native_only",
        "ocr_used": False,
        "llm_used": False,
        "page_count": int(extracted.get("page_count") or 0),
        "native_char_count": int(extracted.get("native_char_count") or 0),
        "native_nonempty_pages": int(extracted.get("native_nonempty_pages") or 0),
        "requirements": stored_count,
        "catalogue_matches": 0,
        "replaced_previous_requirements": int(plan["requirement_count"]),
        "replaced_previous_matches": int(plan["match_count"]),
    }


def reprocess_excel_document(
    project_id: int,
    document_id: int,
    *,
    expected_source_sha256: str,
) -> dict[str, Any]:
    """Safely replace one unreviewed Excel document from its verified source.

    This operation never creates a new file record and never reads outside the
    configured storage root. It inserts the replacement document first, then
    removes the old document graph. A hash mismatch or any protected review
    state aborts before the database is changed.
    """
    plan = get_document_reprocess_info(project_id, document_id)
    if plan is None:
        raise LookupError("Document not found for project")
    expected = str(expected_source_sha256 or "").strip().lower()
    actual = str(plan.get("file_hash") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("expected_source_sha256 must be a SHA-256 hex digest")
    if expected != actual:
        raise ValueError("source hash changed; reprocess aborted")
    if plan["protected"]:
        raise ValueError("reprocess refused: " + "; ".join(plan["protection_reasons"]))

    from .extractors.devise_excel import extract_devise_excel

    file_id = int(plan["file_id"])
    old_document_id = int(plan["document_id"])
    path = Path(plan["path"])
    run_id = start_ingestion_run(file_id, parser_name="xlsx_reader_reprocess")
    update_file_ingestion(
        file_id,
        ingestion_status="running",
        detail_status="Reprocessing verified Excel source...",
    )
    replacement_document_id: int | None = None
    old_document_deleted = False
    try:
        extracted = extract_devise_excel(path)
        raw_devis = extracted.get("devis") or {}
        raw_lines = extracted.get("lignes") or []
        canonical = persist_document_from_devise(
            file_id=file_id,
            raw_devis=raw_devis,
            lignes=raw_lines,
            source_file=str(plan["filename"]),
            project_id=project_id,
            replace_existing_for_file=False,
        )
        replacement_document_id = int(canonical["document_id"])
        if not delete_document_by_id(old_document_id):
            raise RuntimeError("replacement persisted but old document could not be removed")
        old_document_deleted = True

        saved_rows = int(canonical.get("line_items") or 0)
        validation_errors = list(canonical.get("validation_errors") or [])
        detail = "; ".join(validation_errors) if validation_errors else None
        update_file_ingestion(
            file_id,
            ingestion_status="parsed",
            ocr_used=False,
            parse_confidence=92.0 if saved_rows >= 5 else (74.0 if saved_rows else 35.0),
            detail_status=detail,
            clear_detail_status=detail is None,
        )
        finish_ingestion_run(
            run_id,
            status="success",
            rows_extracted=len(raw_lines),
            warnings=validation_errors,
        )
        return {
            "project_id": project_id,
            "file_id": file_id,
            "source_document_id": old_document_id,
            "document_id": replacement_document_id,
            "source_sha256": actual,
            "raw_rows": len(raw_lines),
            "persisted_rows": saved_rows,
            "document_type": canonical.get("document_type"),
            "validation_errors": validation_errors,
        }
    except Exception as exc:
        # If canonical persistence created a replacement but the swap failed,
        # remove only that replacement. The old graph remains available unless
        # the explicit old-document deletion already succeeded.
        if replacement_document_id is not None and not old_document_deleted:
            try:
                delete_document_by_id(replacement_document_id)
            except Exception:
                pass
        finish_ingestion_run(run_id, status="failed", errors=[str(exc)])
        update_file_ingestion(
            file_id,
            ingestion_status="parsed",
            detail_status=f"Reprocess failed: {exc}",
        )
        raise


def get_processed_file_by_hash(file_hash: str) -> dict[str, Any] | None:
    existing = get_file_by_hash(file_hash)
    if existing is None:
        return None
    status = str(existing.get("ingestion_status") or "")
    if status not in PROCESSED_FILE_STATUSES:
        return None
    if existing.get("document_id") is None:
        return None
    return existing


def get_processed_file_for_path(file_path: Path) -> dict[str, Any] | None:
    return get_processed_file_by_hash(_hash_file(file_path))


def get_processed_file_for_project(file_hash: str, project_id: int) -> dict[str, Any] | None:
    """Return the processed copy of a file already attached to a project."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT f.*, d.document_id, d.document_type,
                   COUNT(li.line_item_id) AS line_items
            FROM files f
            JOIN documents d ON d.file_id = f.file_id
            LEFT JOIN line_items li ON li.document_id = d.document_id
            WHERE f.file_hash = ? AND d.project_id = ?
              AND f.ingestion_status IN ('parsed', 'ocr_needed')
            GROUP BY f.file_id, d.document_id, d.document_type
            ORDER BY d.created_at DESC, d.document_id DESC
            LIMIT 1
            """,
            (file_hash, project_id),
        ).fetchone()
    return _row_to_dict(row)


def clone_processed_document_to_project(
    file_hash: str,
    project_id: int,
) -> dict[str, Any] | None:
    """Attach a processed tender document to another project safely.

    Files are content-addressed and intentionally unique.  A duplicate upload
    must not move the original document between dossiers, and sharing one
    mutable document row would leak project-scoped corrections.  This helper
    therefore clones the canonical document graph while reusing the verified
    immutable file record.  Review events are deliberately not copied: the
    target dossier starts with the extracted values, but approvals must be
    made in that dossier.
    """
    existing = get_processed_file_for_project(file_hash, project_id)
    if existing is not None:
        existing["duplicate_action"] = "already_linked"
        return existing

    document_fields = [
        "supplier_name", "client_name", "project_name", "project_code",
        "document_number", "reference_code", "version_label", "issue_date",
        "validity_date", "currency_code", "payment_terms", "delivery_terms",
        "incoterms", "total_ht", "total_tva", "total_ttc", "net_to_pay",
        "raw_summary",
    ]
    section_fields = [
        "section_code", "section_name", "page_start", "page_end", "sort_order",
    ]
    line_fields = [
        "line_type", "item_ref", "manufacturer", "brand", "series_name",
        "model_name", "description_raw", "description_norm", "unit_code",
        "quantity", "unit_price_ht", "line_total_ht", "vat_rate", "page_no",
        "row_no", "is_optional", "is_variant", "has_math_error",
        "has_price_anomaly", "raw_extracted_total", "price_flag", "price_note",
        "math_note", "name_flag", "name_note",
    ]
    attribute_fields = [
        "attribute_group", "attribute_name", "attribute_name_raw", "value_text",
        "value_number", "value_boolean", "value_date", "unit_code",
        "value_json", "source_page", "source_excerpt",
    ]

    with get_connection() as conn:
        file_row = conn.execute(
            """
            SELECT * FROM files
            WHERE file_hash = ? AND ingestion_status IN ('parsed', 'ocr_needed')
            FOR UPDATE
            """,
            (file_hash,),
        ).fetchone()
        if file_row is None:
            return None
        source_document = conn.execute(
            """
            SELECT * FROM documents
            WHERE file_id = ?
            ORDER BY created_at DESC, document_id DESC
            LIMIT 1
            """,
            (file_row["file_id"],),
        ).fetchone()
        if source_document is None:
            return None
        if normalize_text(str(source_document["document_type"] or "")) == "catalog":
            # Supplier catalogue imports are not tender dossier documents.
            return None
        already = conn.execute(
            """
            SELECT d.document_id
            FROM documents d
            WHERE d.file_id = ? AND d.project_id = ?
            ORDER BY d.created_at DESC, d.document_id DESC
            LIMIT 1
            """,
            (file_row["file_id"], project_id),
        ).fetchone()
        if already is not None:
            result = get_processed_file_for_project(str(file_hash), int(project_id))
            if result is not None:
                result["duplicate_action"] = "already_linked"
            return result

        document_columns = ["file_id", "project_id", "document_type", *document_fields]
        document_values = [
            file_row["file_id"], project_id, source_document["document_type"],
            *(source_document[field] for field in document_fields),
        ]
        columns_sql = ", ".join(document_columns)
        placeholders = ", ".join("?" for _ in document_columns)
        new_document = conn.execute(
            f"""
            INSERT INTO documents ({columns_sql})
            VALUES ({placeholders})
            RETURNING document_id
            """,
            document_values,
        ).fetchone()
        new_document_id = int(new_document["document_id"])
        old_document_id = int(source_document["document_id"])

        # Copy the section tree before line items so section references remain
        # dossier-local and source corrections cannot cross projects.
        section_map: dict[int, int] = {}
        section_rows = conn.execute(
            """
            SELECT * FROM document_sections
            WHERE document_id = ?
            ORDER BY parent_section_id NULLS FIRST, section_id
            """,
            (old_document_id,),
        ).fetchall()
        pending_sections = list(section_rows)
        while pending_sections:
            progress = False
            for section in list(pending_sections):
                old_parent = section["parent_section_id"]
                if old_parent is not None and int(old_parent) not in section_map:
                    continue
                parent = section_map.get(int(old_parent)) if old_parent is not None else None
                row = conn.execute(
                    """
                    INSERT INTO document_sections
                        (document_id, parent_section_id, section_code,
                         section_name, page_start, page_end, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    RETURNING section_id
                    """,
                    (
                        new_document_id, parent,
                        section["section_code"], section["section_name"],
                        section["page_start"], section["page_end"],
                        section["sort_order"],
                    ),
                ).fetchone()
                section_map[int(section["section_id"])] = int(row["section_id"])
                pending_sections.remove(section)
                progress = True
            if not progress:
                raise RuntimeError("Unable to clone document section tree")

        line_map: dict[int, int] = {}
        line_rows = conn.execute(
            """
            SELECT * FROM line_items
            WHERE document_id = ?
            ORDER BY line_item_id
            """,
            (old_document_id,),
        ).fetchall()
        for line in line_rows:
            columns = ["document_id", "section_id", *line_fields, "parent_line_item_id"]
            values = [
                new_document_id,
                section_map.get(int(line["section_id"])) if line["section_id"] is not None else None,
                *(line[field] for field in line_fields),
                None,
            ]
            row = conn.execute(
                f"""
                INSERT INTO line_items ({', '.join(columns)})
                VALUES ({', '.join('?' for _ in columns)})
                RETURNING line_item_id
                """,
                values,
            ).fetchone()
            line_map[int(line["line_item_id"])] = int(row["line_item_id"])
        for line in line_rows:
            old_parent = line["parent_line_item_id"]
            if old_parent is not None and int(old_parent) in line_map:
                conn.execute(
                    "UPDATE line_items SET parent_line_item_id = ? WHERE line_item_id = ?",
                    (line_map[int(old_parent)], line_map[int(line["line_item_id"])]),
                )

        entity_map: dict[tuple[str, int], int] = {
            ("document", old_document_id): new_document_id,
        }
        entity_map.update({("line_item", old): new for old, new in line_map.items()})

        # Preserve source spans and build an ID map for specifications and
        # requirements.  The file hash remains the immutable source anchor.
        span_map: dict[int, int] = {}
        span_rows = conn.execute(
            "SELECT * FROM source_spans WHERE file_id = ? ORDER BY span_id",
            (file_row["file_id"],),
        ).fetchall()
        for span in span_rows:
            key = (str(span["entity_type"]), int(span["entity_id"]))
            new_entity = entity_map.get(key)
            if new_entity is None:
                continue
            row = conn.execute(
                """
                INSERT INTO source_spans
                    (entity_type, entity_id, file_id, page_no, sheet_name,
                     cell_range, text_snippet, bbox_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING span_id
                """,
                (
                    span["entity_type"], new_entity, file_row["file_id"],
                    span["page_no"], span["sheet_name"], span["cell_range"],
                    span["text_snippet"],
                    Json(span["bbox_json"]) if span["bbox_json"] is not None else None,
                ),
            ).fetchone()
            span_map[int(span["span_id"])] = int(row["span_id"])

        attribute_map: dict[int, int] = {}
        attribute_rows = conn.execute(
            "SELECT * FROM attributes ORDER BY attribute_id"
        ).fetchall()
        for attr in attribute_rows:
            key = (str(attr["entity_type"]), int(attr["entity_id"]))
            new_entity = entity_map.get(key)
            if new_entity is None:
                continue
            attr_values = [attr[field] for field in attribute_fields]
            # JSONB values must be wrapped for psycopg; scalar fields remain
            # untouched so dates and numerics retain their original types.
            attr_values[8] = Json(attr_values[8]) if attr_values[8] is not None else None
            row = conn.execute(
                f"""
                INSERT INTO attributes
                    (entity_type, entity_id, {', '.join(attribute_fields)})
                VALUES (?, ?, {', '.join('?' for _ in attribute_fields)})
                RETURNING attribute_id
                """,
                [attr["entity_type"], new_entity, *attr_values],
            ).fetchone()
            attribute_map[int(attr["attribute_id"])] = int(row["attribute_id"])

        spec_rows = conn.execute(
            "SELECT * FROM extracted_specs ORDER BY created_at, id"
        ).fetchall()
        for spec in spec_rows:
            key = (str(spec["entity_type"]), int(spec["entity_id"])) if str(spec["entity_id"]).isdigit() else None
            new_entity = entity_map.get(key) if key else None
            if new_entity is None:
                continue
            metadata = spec["metadata"]
            metadata = dict(metadata) if isinstance(metadata, dict) else metadata
            conn.execute(
                """
                INSERT INTO extracted_specs
                    (id, entity_type, entity_id, attribute_id, spec_type,
                     value_text, unit_code, raw_match, normalized_value,
                     confidence, source_document, source_page, source_row,
                     source_span_id, validation_status, rejection_reason,
                     metadata, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _new_id(), spec["entity_type"], str(new_entity),
                    attribute_map.get(int(spec["attribute_id"])) if spec["attribute_id"] is not None else None,
                    spec["spec_type"], spec["value_text"], spec["unit_code"],
                    spec["raw_match"], spec["normalized_value"], spec["confidence"],
                    spec["source_document"], spec["source_page"], spec["source_row"],
                    span_map.get(int(spec["source_span_id"])) if spec["source_span_id"] is not None else None,
                    spec["validation_status"], spec["rejection_reason"],
                    Json(metadata) if metadata is not None else None, spec["created_at"],
                ),
            )

        # Copy source-grounded requirements and their catalogue matches.  The
        # target receives the same extracted facts but starts with pending
        # review metadata and a fresh audit trail.
        requirement_map: dict[str, str] = {}
        requirement_rows = conn.execute(
            "SELECT * FROM cps_requirements WHERE document_id = ? ORDER BY created_at, id",
            (old_document_id,),
        ).fetchall()
        for requirement in requirement_rows:
            requirement_id = _new_id()
            metadata = requirement["metadata"]
            if isinstance(metadata, dict):
                metadata = dict(metadata)
                metadata["review_status"] = "pending"
                metadata.pop("reviewed_by", None)
                metadata.pop("reviewed_at", None)
                metadata.pop("review_note", None)
                metadata["cloned_from_requirement_id"] = str(requirement["id"])
            conn.execute(
                """
                INSERT INTO cps_requirements
                    (id, document_id, dossier_id, designation,
                     normalized_designation, quantity, unit, location,
                     confidence, source_span_id, metadata, created_at, updated_at)
                VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    requirement_id, new_document_id, requirement["designation"],
                    requirement["normalized_designation"], requirement["quantity"],
                    requirement["unit"], requirement["location"],
                    requirement["confidence"],
                    span_map.get(int(requirement["source_span_id"]))
                    if requirement["source_span_id"] is not None else None,
                    Json(metadata) if metadata is not None else None,
                    requirement["created_at"], requirement["updated_at"],
                ),
            )
            requirement_map[str(requirement["id"])] = requirement_id

        if requirement_map:
            match_rows = conn.execute(
                "SELECT * FROM requirement_matches WHERE requirement_id = ?",
                (next(iter(requirement_map.keys())),),
            ).fetchall()
            # The query above is only an efficient first pass for the common
            # single-requirement case; fetch all remaining requirements too.
            if len(requirement_map) > 1:
                match_rows = conn.execute(
                    "SELECT * FROM requirement_matches ORDER BY created_at, id"
                ).fetchall()
            for match in match_rows:
                new_requirement = requirement_map.get(str(match["requirement_id"]))
                if new_requirement is None:
                    continue
                old_line = match["line_item_id"]
                new_line = line_map.get(int(old_line)) if old_line is not None else None
                conn.execute(
                    """
                    INSERT INTO requirement_matches
                        (id, requirement_id, product_id, supplier_id, line_item_id,
                         score, match_type, explanation, metadata, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _new_id(), new_requirement, match["product_id"],
                        match["supplier_id"], new_line or old_line, match["score"],
                        match["match_type"], match["explanation"],
                        Json(match["metadata"]) if match["metadata"] is not None else None,
                        match["created_at"],
                    ),
                )

        # Preserve useful graph links while remapping any document-local IDs.
        entity_ids = [old_document_id, *line_map.keys()]
        links = conn.execute(
            "SELECT * FROM entity_links WHERE (from_entity_type IN ('document','line_item') AND from_entity_id = ANY(?)) OR (to_entity_type IN ('document','line_item') AND to_entity_id = ANY(?))",
            (entity_ids, entity_ids),
        ).fetchall()
        for link in links:
            from_id = entity_map.get((str(link["from_entity_type"]), int(link["from_entity_id"])), link["from_entity_id"])
            to_id = entity_map.get((str(link["to_entity_type"]), int(link["to_entity_id"])), link["to_entity_id"])
            conn.execute(
                """
                INSERT INTO entity_links
                    (from_entity_type, from_entity_id, to_entity_type,
                     to_entity_id, link_type, confidence_score)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    link["from_entity_type"], from_id, link["to_entity_type"],
                    to_id, link["link_type"], link["confidence_score"],
                ),
            )

        conn.execute(
            """
            INSERT INTO attributes
                (entity_type, entity_id, attribute_group, attribute_name,
                 value_text, source_excerpt)
            VALUES ('document', ?, 'ingestion', 'clone_origin', ?, ?)
            """,
            (new_document_id, str(old_document_id), "Safe duplicate dossier clone"),
        )
        conn.commit()

    result = get_processed_file_for_project(file_hash, project_id) or {}
    result.update(
        {
            "duplicate_action": "cloned",
            "cloned_from_document_id": old_document_id,
            "project_id": project_id,
        }
    )
    return result


def update_file_ingestion(
    file_id: int,
    *,
    ingestion_status: str,
    ocr_used: bool | None = None,
    ocr_confidence: float | None = None,
    parse_confidence: float | None = None,
    detail_status: str | None = None,
    clear_detail_status: bool = False,
) -> None:
    assignments = ["ingestion_status = ?"]
    values: list[Any] = [ingestion_status]
    if ocr_used is not None:
        assignments.append("ocr_used = ?")
        values.append(ocr_used)
    if ocr_confidence is not None:
        assignments.append("ocr_confidence = ?")
        values.append(ocr_confidence)
    if parse_confidence is not None:
        assignments.append("parse_confidence = ?")
        values.append(parse_confidence)
    if detail_status is not None:
        assignments.append("detail_status = ?")
        values.append(detail_status)
    elif clear_detail_status:
        assignments.append("detail_status = NULL")
    values.append(file_id)
    with get_connection() as conn:
        conn.execute(f"UPDATE files SET {', '.join(assignments)} WHERE file_id = ?", values)
        conn.commit()


def start_ingestion_run(
    file_id: int,
    *,
    parser_name: str,
    parser_version: str = "bunivera-v1",
) -> int:
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO ingestion_runs
                (file_id, parser_name, parser_version, started_at, status)
            VALUES (?, ?, ?, ?, 'running')
            RETURNING run_id
            """,
            (file_id, parser_name, parser_version, now),
        ).fetchone()
        conn.commit()
    return int(row["run_id"])


def finish_ingestion_run(
    run_id: int,
    *,
    status: str,
    rows_extracted: int = 0,
    warnings: list[Any] | None = None,
    errors: list[Any] | None = None,
) -> None:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE ingestion_runs
            SET ended_at = ?, status = ?, rows_extracted = ?,
                warnings_json = ?, errors_json = ?
            WHERE run_id = ?
            """,
            (
                now,
                status,
                rows_extracted,
                Json(warnings or []),
                Json(errors or []),
                run_id,
            ),
        )
        conn.commit()


def get_or_create_project(name: str) -> int | None:
    name = _clean_str(name)
    if not name:
        return None
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO projects (name)
            VALUES (?)
            ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
            RETURNING project_id
            """,
            (name,),
        ).fetchone()
        conn.commit()
    return int(row["project_id"])


def list_projects(limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
    """List project groups with real document, line and pricing rollups."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                p.project_id,
                p.name,
                p.code,
                p.location,
                p.budget_ht,
                p.status,
                p.created_at,
                COUNT(DISTINCT d.document_id) AS document_count,
                COUNT(li.line_item_id) AS line_item_count,
                COUNT(CASE WHEN li.unit_price_ht IS NOT NULL OR li.line_total_ht IS NOT NULL THEN 1 END) AS priced_line_count,
                COALESCE(SUM(CASE WHEN li.line_total_ht IS NOT NULL THEN li.line_total_ht ELSE 0 END), 0) AS total_ht,
                COUNT(DISTINCT NULLIF(COALESCE(NULLIF(d.supplier_name, ''), NULLIF(li.brand, ''), NULLIF(li.manufacturer, '')), '')) AS supplier_count,
                COALESCE(SUM(CASE WHEN li.has_math_error THEN 1 ELSE 0 END), 0) AS math_errors,
                COALESCE(SUM(CASE WHEN li.has_price_anomaly THEN 1 ELSE 0 END), 0) AS price_anomalies
            FROM projects p
            LEFT JOIN documents d ON d.project_id = p.project_id
            LEFT JOIN line_items li ON li.document_id = d.document_id
            GROUP BY p.project_id, p.name, p.code, p.location, p.budget_ht, p.status, p.created_at
            ORDER BY p.created_at DESC, p.project_id DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_project_summary(project_id: int) -> dict[str, Any] | None:
    """Return a project rollup without inventing totals for unpriced lines."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT
                p.project_id,
                p.name,
                p.code,
                p.location,
                p.budget_ht,
                p.status,
                p.created_at,
                COUNT(DISTINCT d.document_id) AS document_count,
                COUNT(li.line_item_id) AS line_item_count,
                COUNT(CASE WHEN li.unit_price_ht IS NOT NULL OR li.line_total_ht IS NOT NULL THEN 1 END) AS priced_line_count,
                COALESCE(SUM(CASE WHEN li.line_total_ht IS NOT NULL THEN li.line_total_ht ELSE 0 END), 0) AS total_ht,
                COUNT(DISTINCT NULLIF(COALESCE(NULLIF(d.supplier_name, ''), NULLIF(li.brand, ''), NULLIF(li.manufacturer, '')), '')) AS supplier_count,
                COALESCE(SUM(CASE WHEN li.has_math_error THEN 1 ELSE 0 END), 0) AS math_errors,
                COALESCE(SUM(CASE WHEN li.has_price_anomaly THEN 1 ELSE 0 END), 0) AS price_anomalies
            FROM projects p
            LEFT JOIN documents d ON d.project_id = p.project_id
            LEFT JOIN line_items li ON li.document_id = d.document_id
            WHERE p.project_id = ?
            GROUP BY p.project_id, p.name, p.code, p.location, p.budget_ht, p.status, p.created_at
            """,
            (project_id,),
        ).fetchone()
    return _row_to_dict(row)


def list_project_estimate_lines(project_id: int, limit: int = 2000) -> list[dict[str, Any]]:
    """Return canonical product lines for automatic estimation."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                li.*,
                d.document_type,
                d.currency_code,
                f.original_filename AS source_file,
                source_span.span_id AS source_span_id,
                source_span.sheet_name AS source_sheet,
                source_span.cell_range AS source_cell_range,
                source_span.text_snippet AS source_evidence
            FROM line_items li
            JOIN documents d ON d.document_id = li.document_id
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN LATERAL (
                SELECT span_id, sheet_name, cell_range, text_snippet
                FROM source_spans
                WHERE entity_type = 'line_item'
                  AND entity_id = li.line_item_id
                ORDER BY span_id DESC
                LIMIT 1
            ) AS source_span ON TRUE
            WHERE d.project_id = ?
              AND LOWER(COALESCE(li.line_type, 'product')) NOT IN ('note', 'subtotal', 'total', 'header')
            ORDER BY d.document_id ASC, li.row_no ASC NULLS LAST, li.line_item_id ASC
            LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_document_project_id(document_id: int) -> int | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT project_id FROM documents WHERE document_id = ?",
            (document_id,),
        ).fetchone()
    if row is None or row["project_id"] is None:
        return None
    return int(row["project_id"])


def create_estimate_run(
    project_id: int,
    estimate: dict[str, Any],
    *,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a preliminary estimate and its explainable line results."""
    _ensure_quality_schema()
    estimate_id = _new_id()
    now = _utc_now()
    lines = estimate.get("lines") or []
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO estimate_runs
                (estimate_id, project_id, status, target_currency, config_json,
                 subtotal_ht, total_cost_ht, total_sell_ht, price_coverage,
                 auto_processed_ratio, warnings_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (
                estimate_id,
                project_id,
                str(estimate.get("status") or "preliminary"),
                estimate.get("currency"),
                Json(config or estimate.get("config") or {}),
                estimate.get("subtotal_ht"),
                estimate.get("total_cost_ht"),
                estimate.get("total_sell_ht"),
                estimate.get("price_coverage"),
                estimate.get("auto_processed_ratio"),
                Json(estimate.get("warnings") or []),
                now,
            ),
        ).fetchone()
        for line in lines:
            conn.execute(
                """
                INSERT INTO estimate_lines
                (estimate_id, line_item_id, product_id, supplier_id, source_file, source_url, price_valid_until, price_basis, pricing_scope, pricing_kind,
                     source_price_ht, source_price_unit, conversion_factor, conversion_note,
                     source_page, source_row,
                     source_span_id, source_sheet, source_cell_range, source_evidence,
                     candidate_alternatives,
                     designation, quantity, unit_code, unit_price_ht, currency,
                     line_total_ht, automation_status, match_score, match_reasons,
                      warnings_json, cost_breakdown, review_status, reviewed_by, reviewed_at, review_note, created_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    estimate_id,
                    line.get("line_item_id"),
                    line.get("product_id"),
                    line.get("supplier_id"),
                    line.get("source_file"),
                    line.get("source_url"),
                    line.get("price_valid_until"),
                    line.get("price_basis"),
                    line.get("pricing_scope"),
                    line.get("pricing_kind"),
                    line.get("source_price_ht"),
                    line.get("source_price_unit"),
                    line.get("conversion_factor"),
                    line.get("conversion_note"),
                    line.get("source_page"),
                    line.get("source_row"),
                    line.get("source_span_id"),
                    line.get("source_sheet"),
                    line.get("source_cell_range"),
                    line.get("source_evidence"),
                    Json(line.get("candidate_alternatives") or []),
                    line.get("designation") or "",
                    line.get("quantity"),
                    line.get("unit_code"),
                    line.get("unit_price_ht"),
                    line.get("currency"),
                    line.get("line_total_ht"),
                    line.get("automation_status") or "needs_review",
                    line.get("match_score"),
                    Json(line.get("match_reasons") or []),
                    Json(line.get("warnings") or []),
                     Json(line.get("cost_breakdown")) if line.get("cost_breakdown") is not None else None,
                    line.get("review_status") or "pending",
                    line.get("reviewed_by"),
                    line.get("reviewed_at"),
                    line.get("review_note"),
                    now,
                ),
            )
        conn.commit()
    return get_estimate_run(estimate_id) or {"estimate_id": estimate_id}


def get_estimate_run(estimate_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM estimate_runs WHERE estimate_id = ?",
            (estimate_id,),
        ).fetchone()
        if row is None:
            return None
        line_rows = conn.execute(
            """
            SELECT * FROM estimate_lines
            WHERE estimate_id = ?
            ORDER BY estimate_line_id ASC
            """,
            (estimate_id,),
        ).fetchall()
    result = _row_to_dict(row) or {}
    result["lines"] = _rows_to_dicts(line_rows)
    # Counts are derived from the persisted explainable rows so the API/UI
    # remains correct after a page refresh or a later read of the estimate.
    # The builder excludes notes/subtotals before persistence; rows without a
    # designation are therefore not eligible estimate lines.
    result["eligible_line_count"] = sum(
        1 for line in line_rows if str(line["designation"] or "").strip()
    )
    result["auto_priced_line_count"] = sum(
        1 for line in line_rows if line["automation_status"] == "auto_priced"
    )
    result["review_approved_line_count"] = sum(
        1 for line in line_rows if line["automation_status"] == "review_approved"
    )
    result["priced_line_count"] = sum(
        1
        for line in line_rows
        if line["automation_status"] in {"auto_priced", "review_approved"}
    )
    scope_counts: dict[str, int] = {}
    unpriced_reason_counts: dict[str, int] = {}
    for line in line_rows:
        scope = str(line["pricing_scope"] or "unclassified")
        scope_counts[scope] = scope_counts.get(scope, 0) + 1
        if line["automation_status"] in {"auto_priced", "review_approved"}:
            continue
        reasons = line["warnings_json"] or []
        if isinstance(reasons, str):
            try:
                reasons = json.loads(reasons)
            except (TypeError, ValueError, json.JSONDecodeError):
                reasons = [reasons]
        if not isinstance(reasons, list):
            reasons = [reasons]
        normalized_reasons = [str(reason).strip() for reason in reasons if str(reason).strip()]
        for reason in normalized_reasons or ["unresolved_without_reason"]:
            unpriced_reason_counts[reason] = unpriced_reason_counts.get(reason, 0) + 1
    result["pricing_scope_counts"] = scope_counts
    result["unpriced_reason_counts"] = unpriced_reason_counts
    return result


def _estimate_summary(estimate: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the durable, low-volume estimate facts used by dossier views."""
    if not estimate:
        return None
    keys = (
        "estimate_id",
        "project_id",
        "status",
        "currency",
        "target_currency",
        "subtotal_ht",
        "total_cost_ht",
        "total_sell_ht",
        "price_coverage",
        "auto_processed_ratio",
        "eligible_line_count",
        "auto_priced_line_count",
        "review_approved_line_count",
        "priced_line_count",
        "pricing_scope_counts",
        "unpriced_reason_counts",
    )
    return {key: estimate.get(key) for key in keys if key in estimate}


def approve_estimate_alternative(
    project_id: int,
    estimate_line_id: int,
    product_id: str,
    *,
    reviewer_id: str,
    reason: str | None = None,
    confirm_technical_compatibility: bool = False,
) -> dict[str, Any]:
    """Approve one persisted catalogue alternative as a reviewed exception.

    This is deliberately separate from automatic pricing. The candidate must
    have a positive supplier price, an explicit supported price basis, matching
    unit/currency, and a reviewer identity. Technical or low-score exceptions
    require an explicit confirmation and reason, and the resulting line remains
    ``review_approved`` rather than ``auto_priced``.
    """
    reviewer = str(reviewer_id or "").strip()
    note = str(reason or "").strip()
    if not reviewer:
        raise ValueError("reviewer_id is required")

    _ensure_quality_schema()
    from .pipeline.estimation import normalize_unit

    allowed_price_basis = {"supplier_listed_ht", "approved_quote_ht", "historical_quote_ht"}
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT el.*, er.project_id, er.target_currency
            FROM estimate_lines el
            JOIN estimate_runs er ON er.estimate_id = el.estimate_id
            WHERE el.estimate_line_id = ? AND er.project_id = ?
            """,
            (estimate_line_id, project_id),
        ).fetchone()
        if row is None:
            raise LookupError("Estimate line not found for project")

        alternatives = row["candidate_alternatives"] or []
        if isinstance(alternatives, str):
            try:
                alternatives = json.loads(alternatives)
            except (TypeError, ValueError, json.JSONDecodeError):
                alternatives = []
        candidate = next(
            (
                item
                for item in alternatives
                if isinstance(item, dict) and str(item.get("product_id") or "") == str(product_id)
            ),
            None,
        )
        if candidate is None:
            raise LookupError("Candidate alternative not found on estimate line")

        rejection = str(candidate.get("rejection_reason") or "")
        price_basis = str(candidate.get("price_basis") or "").strip().lower()
        if price_basis not in allowed_price_basis:
            raise ValueError("Candidate price basis is not verified for approval")

        try:
            price = decimal.Decimal(str(candidate.get("price")))
        except (decimal.InvalidOperation, TypeError, ValueError):
            price = decimal.Decimal("0")
        if price <= 0:
            raise ValueError("Candidate must have a positive price")

        line_unit = normalize_unit(row["unit_code"])
        candidate_unit = normalize_unit(candidate.get("unit"))
        if line_unit and candidate_unit and line_unit != candidate_unit:
            raise ValueError("Candidate unit is incompatible with estimate line")

        target_currency = str(row["target_currency"] or "").strip().upper()
        candidate_currency = str(candidate.get("currency") or "").strip().upper()
        if target_currency and candidate_currency != target_currency:
            raise ValueError("Candidate currency is incompatible with estimate")
        if not candidate_currency:
            raise ValueError("Candidate currency is required")

        if rejection == "technical_compatibility_unproven" and not confirm_technical_compatibility:
            raise ValueError("Technical compatibility must be explicitly confirmed")
        if rejection == "below_min_match_score" and not note:
            raise ValueError("A reason is required when approving a low-score candidate")
        if rejection == "technical_compatibility_unproven" and not note:
            raise ValueError("A reason is required when confirming technical compatibility")
        if rejection in {
            "non_supplier_candidate",
            "no_positive_price",
            "unit_incompatible",
            "currency_missing",
            "currency_incompatible",
            "price_basis_unverified",
        }:
            raise ValueError(f"Candidate cannot be approved: {rejection}")

        quantity = row["quantity"]
        line_total = None
        if quantity is not None:
            line_total = (decimal.Decimal(str(quantity)) * price).quantize(
                decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP
            )
        warnings = row["warnings_json"] or []
        if isinstance(warnings, str):
            try:
                warnings = json.loads(warnings)
            except (TypeError, ValueError, json.JSONDecodeError):
                warnings = []
        warnings = list(warnings) if isinstance(warnings, list) else []
        for warning in ("human_approved_candidate",):
            if warning not in warnings:
                warnings.append(warning)
        if rejection == "technical_compatibility_unproven" and "human_confirmed_technical_compatibility" not in warnings:
            warnings.append("human_confirmed_technical_compatibility")
        if rejection == "below_min_match_score" and "human_approved_low_match_score" not in warnings:
            warnings.append("human_approved_low_match_score")

        previous = {
            key: row[key]
            for key in ("product_id", "supplier_id", "unit_price_ht", "currency", "line_total_ht", "automation_status")
        }
        now = _utc_now()
        selection_provenance = {
            "kind": "supplier_product_selection",
            "product_id": candidate.get("product_id"),
            "supplier_id": candidate.get("supplier_id"),
            "reference": candidate.get("reference"),
            "product_designation": candidate.get("designation"),
            "line_designation": row["designation"],
            "line_unit": row["unit_code"],
            "unit": candidate.get("unit"),
            "price": str(price),
            "currency": candidate_currency,
            "price_basis": price_basis,
            "source_url": candidate.get("source_url"),
            "source_file": candidate.get("source_file"),
            "specifications": candidate.get("specifications") or {},
            "score": candidate.get("score"),
            "match_reasons": candidate.get("match_reasons") or [],
            "reviewer_id": reviewer,
            "approved_at": now,
            "reason": note or None,
        }
        conn.execute(
            """
            UPDATE estimate_lines
            SET product_id = ?, supplier_id = ?, source_url = ?, price_basis = ?,
                unit_price_ht = ?, currency = ?, line_total_ht = ?,
                automation_status = 'review_approved', match_score = ?,
                match_reasons = ?, warnings_json = ?, review_status = 'approved',
                reviewed_by = ?, reviewed_at = ?, review_note = ?
            WHERE estimate_line_id = ?
            """,
            (
                candidate.get("product_id"),
                candidate.get("supplier_id"),
                candidate.get("source_url"),
                price_basis,
                price,
                candidate_currency,
                line_total,
                candidate.get("score"),
                Json(candidate.get("match_reasons") or []),
                Json(warnings),
                reviewer,
                now,
                note or None,
                estimate_line_id,
            ),
        )
        if row["line_item_id"] is not None:
            conn.execute(
                """
                UPDATE line_items
                SET selected_product_id = ?, selected_supplier_id = ?,
                    price_source = ?, price_provenance = ?
                WHERE line_item_id = ?
                """,
                (
                    candidate.get("product_id"),
                    candidate.get("supplier_id"),
                    "review_approved_supplier_product",
                    Json(make_jsonable(selection_provenance)),
                    row["line_item_id"],
                ),
            )
        conn.execute(
            """
            INSERT INTO line_item_review_events
                (line_item_id, project_id, reviewer_id, action, previous_values, new_values, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["line_item_id"],
                project_id,
                reviewer,
                "approve_estimate_alternative",
                Json(make_jsonable(previous)),
                Json(make_jsonable({"product_id": candidate.get("product_id"), "supplier_id": candidate.get("supplier_id"), "unit_price_ht": price, "currency": candidate_currency, "line_total_ht": line_total, "automation_status": "review_approved", "price_selection_persisted": row["line_item_id"] is not None})),
                note or None,
            ),
        )

        estimate_rows = conn.execute(
            "SELECT * FROM estimate_lines WHERE estimate_id = ? ORDER BY estimate_line_id ASC",
            (row["estimate_id"],),
        ).fetchall()
        eligible = [item for item in estimate_rows if str(item["designation"] or "").strip()]
        auto_priced = [item for item in eligible if item["automation_status"] == "auto_priced"]
        priced = [item for item in eligible if item["automation_status"] in {"auto_priced", "review_approved"}]
        currencies = {str(item["currency"] or "").strip().upper() for item in priced if item["currency"]}
        subtotal = None
        total_cost = None
        total_sell = None
        if priced and len(currencies) == 1:
            subtotal_value = sum((decimal.Decimal(str(item["line_total_ht"] or 0)) for item in priced), decimal.Decimal("0"))
            subtotal = subtotal_value.quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP)
            config = conn.execute(
                "SELECT config_json FROM estimate_runs WHERE estimate_id = ?",
                (row["estimate_id"],),
            ).fetchone()[0] or {}
            def _pct(name: str) -> decimal.Decimal:
                try:
                    return decimal.Decimal(str(config.get(name) or 0))
                except (decimal.InvalidOperation, TypeError, ValueError):
                    return decimal.Decimal("0")
            factor = decimal.Decimal("1") + sum((_pct(name) for name in ("labor_pct", "transport_pct", "overhead_pct")), decimal.Decimal("0")) / decimal.Decimal("100")
            total_cost = (subtotal * factor).quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP)
            margin = _pct("margin_pct")
            if margin < decimal.Decimal("100"):
                total_sell = (total_cost / (decimal.Decimal("1") - margin / decimal.Decimal("100"))).quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP)

        conn.execute(
            """
            UPDATE estimate_runs
            SET subtotal_ht = ?, total_cost_ht = ?, total_sell_ht = ?,
                price_coverage = ?, auto_processed_ratio = ?
            WHERE estimate_id = ?
            """,
            (
                subtotal,
                total_cost,
                total_sell,
                (decimal.Decimal(len(priced)) / decimal.Decimal(len(eligible))) if eligible else decimal.Decimal("0"),
                (decimal.Decimal(len(auto_priced)) / decimal.Decimal(len(eligible))) if eligible else decimal.Decimal("0"),
                row["estimate_id"],
            ),
        )
        conn.commit()
    return get_estimate_run(str(row["estimate_id"])) or {"estimate_id": str(row["estimate_id"])}


def get_latest_estimate(project_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT estimate_id
            FROM estimate_runs
            WHERE project_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
    return get_estimate_run(str(row["estimate_id"])) if row else None


def get_project_automation_snapshot(project_id: int) -> dict[str, Any] | None:
    """Consolidate project documents and surface safe cross-document gaps."""
    project = get_project_summary(project_id)
    if project is None:
        return None
    with get_connection() as conn:
        document_rows = conn.execute(
            """
            SELECT
                d.document_id, d.document_type, d.reference_code, d.project_name,
                d.currency_code, d.total_ht, f.original_filename,
                f.ingestion_status, f.detail_status, f.page_count,
                COUNT(DISTINCT li.line_item_id) AS line_count
            FROM documents d
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN line_items li ON li.document_id = d.document_id
            WHERE d.project_id = ?
            GROUP BY d.document_id, f.original_filename, f.ingestion_status,
                     f.detail_status, f.page_count
            ORDER BY d.created_at ASC, d.document_id ASC
            """,
            (project_id,),
        ).fetchall()
        line_rows = conn.execute(
            """
            SELECT li.line_item_id, li.document_id, d.document_type,
                   f.original_filename, li.description_raw, li.description_norm,
                   li.quantity, li.unit_code, li.unit_price_ht, li.line_total_ht,
                   li.page_no, li.row_no,
                   source_span.span_id AS source_span_id,
                   source_span.sheet_name AS source_sheet,
                   source_span.cell_range AS source_cell_range,
                   source_span.text_snippet AS source_evidence
            FROM line_items li
            JOIN documents d ON d.document_id = li.document_id
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN LATERAL (
                SELECT span_id, sheet_name, cell_range, text_snippet
                FROM source_spans
                WHERE entity_type = 'line_item'
                  AND entity_id = li.line_item_id
                ORDER BY span_id DESC
                LIMIT 1
            ) AS source_span ON TRUE
            WHERE d.project_id = ?
            ORDER BY d.document_id ASC, li.row_no ASC NULLS LAST, li.line_item_id ASC
            """,
            (project_id,),
        ).fetchall()
        requirement_rows = conn.execute(
            """
            SELECT cr.id, cr.designation, cr.normalized_designation,
                   cr.quantity, cr.unit, cr.location, cr.confidence,
                   cr.source_span_id, cr.metadata, cr.document_id,
                   d.document_type, f.original_filename
            FROM cps_requirements cr
            JOIN documents d ON d.document_id = cr.document_id
            JOIN files f ON f.file_id = d.file_id
            WHERE d.project_id = ?
            ORDER BY cr.id ASC
            """,
            (project_id,),
        ).fetchall()
        match_count_row = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM requirement_matches rm
            JOIN cps_requirements cr ON cr.id = rm.requirement_id
            JOIN documents d ON d.document_id = cr.document_id
            WHERE d.project_id = ?
            """,
            (project_id,),
        ).fetchone()

    documents = _rows_to_dicts(document_rows)
    lines = _rows_to_dicts(line_rows)
    requirements = _rows_to_dicts(requirement_rows)
    # Older imports stored DPGF/BPU files as generic ``boq``.  Resolve the
    # dossier-facing type from the persisted filename as well, so coverage
    # signals remain truthful without rewriting historical rows in-place.
    for item in documents:
        item["raw_document_type"] = item.get("document_type")
        item["document_type"] = _canonical_dossier_type(
            item.get("document_type"), item.get("original_filename")
        )
    document_types_by_id = {
        item.get("document_id"): item.get("document_type") for item in documents
    }
    for item in lines:
        item["document_type"] = document_types_by_id.get(
            item.get("document_id"), _canonical_dossier_type(item.get("document_type"), item.get("original_filename"))
        )
    for item in requirements:
        item["document_type"] = document_types_by_id.get(
            item.get("document_id"), _canonical_dossier_type(item.get("document_type"), item.get("original_filename"))
        )

    # Requirement extraction and BOQ extraction are persisted by separate
    # paths.  Reconcile them at read time so a requirement produced from a
    # table row exposes the same file/page/row/span evidence as its canonical
    # line item, including for historical rows created before this metadata
    # was added.  This is deliberately read-time enrichment: source rows stay
    # immutable and a review correction never rewrites the source evidence.
    line_by_id = {
        str(item.get("line_item_id")): item
        for item in lines
        if item.get("line_item_id") is not None
    }
    line_by_document_row = {
        (str(item.get("document_id")), str(item.get("row_no"))): item
        for item in lines
        if item.get("document_id") is not None and item.get("row_no") is not None
    }
    for item in requirements:
        metadata = item.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (TypeError, ValueError, json.JSONDecodeError):
                metadata = {}
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        row_key = metadata.get("line_item_id")
        source_line = line_by_id.get(str(row_key)) if row_key not in (None, "") else None
        if source_line is None:
            source_row = metadata.get("row_no") or metadata.get("source_row")
            if source_row not in (None, ""):
                source_line = line_by_document_row.get(
                    (str(item.get("document_id")), str(source_row))
                )
        if source_line is not None:
            metadata.setdefault("line_item_id", source_line.get("line_item_id"))
            metadata.setdefault("source_file", source_line.get("original_filename"))
            metadata.setdefault("source_page", source_line.get("page_no"))
            metadata.setdefault("source_row", source_line.get("row_no"))
            metadata.setdefault("source_span_id", source_line.get("source_span_id"))
            metadata.setdefault("source_sheet", source_line.get("source_sheet"))
            metadata.setdefault("source_cell_range", source_line.get("source_cell_range"))
            if source_line.get("source_evidence"):
                metadata.setdefault("source_evidence", source_line.get("source_evidence"))
                metadata.setdefault("evidence_text", source_line.get("source_evidence"))
            item["source_span_id"] = metadata.get("source_span_id")
        item["metadata"] = metadata
    required_types = {"RC", "CPS", "CCTP", "DPGF", "BPU"}
    present_types = {str(item.get("document_type") or "").upper() for item in documents}

    def _requirement_source(row: dict[str, Any]) -> dict[str, Any]:
        metadata = row.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (TypeError, ValueError, json.JSONDecodeError):
                metadata = {}
        metadata = metadata if isinstance(metadata, dict) else {}
        return {
            "requirement_id": row.get("id"),
            "line_item_id": metadata.get("line_item_id"),
            "document_id": row.get("document_id"),
            "source_file": metadata.get("source_file") or row.get("original_filename"),
            "page": metadata.get("source_page") or metadata.get("page_no"),
            "row": metadata.get("source_row") or metadata.get("row_no"),
            "source_span_id": metadata.get("source_span_id") or row.get("source_span_id"),
            "source_sheet": metadata.get("source_sheet"),
            "source_cell_range": metadata.get("source_cell_range"),
            "evidence": metadata.get("source_evidence") or metadata.get("evidence_text"),
        }

    def _line_source(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "line_item_id": row.get("line_item_id"),
            "document_id": row.get("document_id"),
            "source_file": row.get("original_filename"),
            "page": row.get("page_no"),
            "row": row.get("row_no"),
            "source_span_id": row.get("source_span_id"),
            "source_sheet": row.get("source_sheet"),
            "source_cell_range": row.get("source_cell_range"),
            "evidence": row.get("source_evidence"),
        }

    requirement_groups: dict[str, list[dict[str, Any]]] = {}
    for requirement in requirements:
        key = normalize_text(
            str(
                requirement.get("normalized_designation")
                or requirement.get("designation")
                or ""
            )
        )
        if key and len(key) >= 4:
            requirement_groups.setdefault(key, []).append(requirement)
    requirement_duplicates: list[dict[str, Any]] = []
    requirement_conflicts: list[dict[str, Any]] = []
    for key, grouped in requirement_groups.items():
        if len(grouped) <= 1:
            continue
        document_ids = {row.get("document_id") for row in grouped}
        requirement_duplicates.append(
            {
                "normalized_designation": key,
                "requirement_ids": [row.get("id") for row in grouped],
                "document_ids": sorted(document_ids),
                "count": len(grouped),
                "sources": [_requirement_source(row) for row in grouped],
            }
        )
        value_pairs = {
            (
                str(row.get("quantity")),
                normalize_text(str(row.get("unit") or "")).replace("²", "2").replace("³", "3"),
            )
            for row in grouped
        }
        if len(value_pairs) > 1:
            requirement_conflicts.append(
                {
                    "normalized_designation": key,
                    "values": [
                        {
                            "requirement_id": row.get("id"),
                            "document_id": row.get("document_id"),
                            "quantity": row.get("quantity"),
                            "unit": row.get("unit"),
                            "source_file": row.get("original_filename"),
                            "metadata": row.get("metadata") or {},
                            "source": _requirement_source(row),
                        }
                        for row in grouped
                    ],
                }
            )

    groups: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        key = normalize_text(str(line.get("description_norm") or line.get("description_raw") or ""))
        if key and len(key) >= 4:
            groups.setdefault(key, []).append(line)

    duplicates: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for key, grouped in groups.items():
        document_ids = {row.get("document_id") for row in grouped}
        if len(grouped) > 1:
            duplicates.append(
                {
                    "normalized_designation": key,
                    "line_item_ids": [row.get("line_item_id") for row in grouped],
                    "document_ids": sorted(document_ids),
                    "count": len(grouped),
                    "sources": [_line_source(row) for row in grouped],
                }
            )
        value_pairs = {
            (
                str(row.get("quantity")),
                normalize_text(str(row.get("unit_code") or "")).replace("²", "2").replace("³", "3"),
            )
            for row in grouped
        }
        if len(value_pairs) > 1:
            conflicts.append(
                {
                    "normalized_designation": key,
                    "values": [
                        {
                            "line_item_id": row.get("line_item_id"),
                            "document_id": row.get("document_id"),
                            "quantity": row.get("quantity"),
                            "unit": row.get("unit_code"),
                            "source_file": row.get("original_filename"),
                            "page": row.get("page_no"),
                            "row": row.get("row_no"),
                            "source_span_id": row.get("source_span_id"),
                            "source_sheet": row.get("source_sheet"),
                            "source_cell_range": row.get("source_cell_range"),
                            "evidence": row.get("source_evidence"),
                            "source": _line_source(row),
                        }
                        for row in grouped
                    ],
                }
            )

    from .pipeline.relationships import build_candidate_requirement_links

    candidate_cross_document_links = build_candidate_requirement_links(requirements, lines)
    links_by_requirement: dict[str, list[dict[str, Any]]] = {}
    for link in candidate_cross_document_links:
        key = str(link.get("requirement_id") or "")
        if key:
            links_by_requirement.setdefault(key, []).append(link)
    for requirement in requirements:
        requirement["candidate_line_links"] = links_by_requirement.get(str(requirement.get("id")), [])

    return {
        "project": project,
        "documents": documents,
        "requirements": requirements,
        "line_items": lines,
        "document_types": sorted(present_types - {""}),
        "missing_document_types": sorted(required_types - present_types),
        "duplicates": duplicates[:200],
        "conflicts": conflicts[:200],
        "requirement_duplicates": requirement_duplicates[:200],
        "requirement_conflicts": requirement_conflicts[:200],
        "candidate_cross_document_links": candidate_cross_document_links[:500],
        "match_count": int(match_count_row["count"] or 0) if match_count_row else 0,
        "latest_estimate": get_latest_estimate(project_id),
    }


def _fuse_project_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Adapt persisted project rows to the existing deterministic fusion stage."""
    from .pipeline.fusion import fuse_documents

    lines_by_document: dict[Any, list[dict[str, Any]]] = {}
    for line in snapshot.get("line_items") or []:
        lines_by_document.setdefault(line.get("document_id"), []).append(
            {
                "line_item_id": line.get("line_item_id"),
                "designation": line.get("description_raw") or line.get("description_norm"),
                "quantity": line.get("quantity"),
                "unit": line.get("unit_code"),
                "prix_unitaire_ht": line.get("unit_price_ht"),
                "montant_ht": line.get("line_total_ht"),
                "page_no": line.get("page_no"),
                "row_no": line.get("row_no"),
                "source_file": line.get("original_filename"),
            }
        )

    persisted_documents: list[dict[str, Any]] = []
    for document in snapshot.get("documents") or []:
        persisted_documents.append(
            {
                "document_id": document.get("document_id"),
                "confidence": 1.0 if document.get("ingestion_status") == "parsed" else 0.0,
                "devis": {
                    "file": document.get("original_filename"),
                    "projet": document.get("project_name"),
                    "client": document.get("client_name"),
                    "fournisseur": document.get("supplier_name"),
                    "doc_ref": document.get("reference_code"),
                    "date_document": document.get("issue_date"),
                    "doc_total_ht": document.get("total_ht"),
                    "currency": document.get("currency_code"),
                },
                "lignes": lines_by_document.get(document.get("document_id"), []),
            }
        )
    return fuse_documents(persisted_documents)


def run_project_automation(
    project_id: int,
    *,
    config: Any = None,
) -> dict[str, Any] | None:
    """Run and persist the bounded project-level fusion and estimate stages."""
    snapshot = get_project_automation_snapshot(project_id)
    if snapshot is None:
        return None

    from .pipeline.estimation import EstimateConfig, build_preliminary_estimate

    estimate_config = config if config is not None else EstimateConfig()
    conflict_line_item_ids = {
        str(value.get("line_item_id"))
        for conflict in (snapshot.get("conflicts") or [])
        for value in (conflict.get("values") or [])
        if value.get("line_item_id") not in (None, "")
    }
    conflict_line_item_ids.update(
        str(source.get("line_item_id"))
        for conflict in (snapshot.get("requirement_conflicts") or [])
        for value in (conflict.get("values") or [])
        for source in ([value.get("source")] if isinstance(value.get("source"), dict) else [])
        if source.get("line_item_id") not in (None, "")
    )
    estimate = build_preliminary_estimate(
        list_project_estimate_lines(project_id),
        config=estimate_config,
        blocked_line_item_ids=conflict_line_item_ids,
    )
    estimate["project_id"] = project_id
    stored_estimate = create_estimate_run(
        project_id,
        estimate,
        config=estimate.get("config"),
    )
    fused = _fuse_project_snapshot(snapshot)
    automation_run_id = _new_id()
    document_ids = [
        int(document["document_id"])
        for document in snapshot.get("documents") or []
        if document.get("document_id") is not None
    ]
    result_json = {
        "document_types": snapshot.get("document_types") or [],
        "missing_document_types": snapshot.get("missing_document_types") or [],
        "duplicate_count": len(snapshot.get("duplicates") or []),
        "conflict_count": len(snapshot.get("conflicts") or []),
        "requirement_duplicate_count": len(snapshot.get("requirement_duplicates") or []),
        "requirement_conflict_count": len(snapshot.get("requirement_conflicts") or []),
        "requirement_count": len(snapshot.get("requirements") or []),
        "match_count": snapshot.get("match_count") or 0,
        "conflict_line_item_ids": sorted(conflict_line_item_ids),
        "duplicate_groups": snapshot.get("duplicates") or [],
        "conflict_groups": snapshot.get("conflicts") or [],
        "requirement_duplicate_groups": snapshot.get("requirement_duplicates") or [],
        "requirement_conflict_groups": snapshot.get("requirement_conflicts") or [],
        "estimate_summary": _estimate_summary(stored_estimate),
        "fused": fused,
    }
    warnings = list(estimate.get("warnings") or [])
    if snapshot.get("missing_document_types"):
        warnings.append(
            "Missing dossier documents: "
            + ", ".join(snapshot["missing_document_types"])
        )
    if snapshot.get("conflicts"):
        warnings.append("Cross-document quantity/unit conflicts require review.")
    if snapshot.get("duplicates"):
        warnings.append("Repeated BOQ lines require review before consolidation.")
    if snapshot.get("requirement_conflicts"):
        warnings.append("Cross-document requirement quantity/unit conflicts require review.")
    if snapshot.get("requirement_duplicates"):
        warnings.append("Repeated source-grounded requirements require review.")
    _ensure_quality_schema()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO project_automation_runs
                (automation_run_id, project_id, estimate_id, status,
                 document_ids, result_json, warnings_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                automation_run_id,
                project_id,
                stored_estimate.get("estimate_id"),
                "completed",
                Json(document_ids),
                Json(make_jsonable(result_json)),
                Json(warnings),
            ),
        )
        conn.commit()
    return {
        "automation_run_id": automation_run_id,
        "project_id": project_id,
        "status": "completed",
        "document_ids": document_ids,
        "snapshot": snapshot,
        "fused": fused,
        "estimate": stored_estimate,
        "warnings": warnings,
    }


def get_latest_project_automation_run(project_id: int) -> dict[str, Any] | None:
    _ensure_quality_schema()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM project_automation_runs
            WHERE project_id = ?
            ORDER BY created_at DESC, automation_run_id DESC
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
    result = _row_to_dict(row)
    if result and result.get("estimate_id"):
        result["estimate_summary"] = _estimate_summary(
            get_estimate_run(str(result["estimate_id"]))
        )
    return result


def _stage_rejected_line(
    *,
    file_id: int,
    source_file: str,
    raw_line: dict[str, Any],
    reasons: list[str],
    confidence: float,
    document_id: int | None = None,
    row_no: int | None = None,
) -> None:
    _ensure_quality_schema()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO line_item_staging
                (file_id, document_id, source_file, row_no, raw_line, rejection_reasons, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (file_id, document_id, source_file, row_no, Json(raw_line), "; ".join(reasons), confidence),
        )
        conn.commit()


def _fatal_line_issues(issues: list[str], line: dict[str, Any]) -> list[str]:
    fatal: list[str] = []
    reviewable = is_reviewable_product_line(line)
    for issue in issues:
        if issue.startswith(("SHORT_NAME", "BAD_NAME_CHARACTERS", "BAD_QUANTITY")):
            fatal.append(issue)
        elif issue.startswith("BAD_PRICE") and not reviewable and not is_unpriced_technical_product_line(line):
            fatal.append(issue)
    return fatal


def _prepare_lignes_for_commit(
    *,
    file_id: int,
    source_file: str,
    raw_lignes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(raw_lignes, start=1):
        if not isinstance(raw_line, dict):
            _stage_rejected_line(
                file_id=file_id,
                source_file=source_file,
                raw_line={"raw": repr(raw_line)},
                row_no=idx,
                reasons=["line is not an object"],
                confidence=0.0,
            )
            continue
        classification = classify_line_item(raw_line)
        if not classification.accepted:
            candidate = dict(classification.line)
            candidate.setdefault("file", source_file)
            candidate.setdefault("source_file", source_file)
            if not is_reviewable_product_line(candidate):
                _stage_rejected_line(
                    file_id=file_id,
                    source_file=source_file,
                    raw_line=raw_line,
                    row_no=idx,
                    reasons=classification.reasons,
                    confidence=float(classification.confidence),
                )
                continue
            classification = classify_line_item(candidate, threshold=decimal.Decimal("0.50"))
        normalized, issues = normalize_line_for_commit(classification.line)
        normalized.setdefault("file", source_file)
        normalized.setdefault("source_file", source_file)
        fatal = _fatal_line_issues(issues, normalized)
        if fatal:
            _stage_rejected_line(
                file_id=file_id,
                source_file=source_file,
                raw_line=raw_line,
                row_no=idx,
                reasons=fatal,
                confidence=float(classification.confidence),
            )
            continue
        normalized["row_no"] = raw_line.get("row_no") or idx
        normalized["line_quality_issues"] = issues
        prepared.append(normalized)
    return prepared


def _upsert_supplier_profile(profile: Any) -> None:
    name = sanitize_text(getattr(profile, "name", None))
    if not name or normalize_text(name) in {"unknown", "non renseigne"}:
        return
    supplier_id = _derived_fournisseur_id(name)
    now = _utc_now()
    confidence = decimal.Decimal(str(getattr(profile, "confidence", 0)))
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO fournisseurs
                (id, nom, ref_fournisseur, siret, adresse, ville, code_postal,
                 telephone, email, site_web, domaines, commerciaux, notes,
                 source_file, created_at, updated_at, data_flag, data_note)
            VALUES (?, ?, NULL, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                nom = EXCLUDED.nom,
                siret = COALESCE(fournisseurs.siret, EXCLUDED.siret),
                adresse = COALESCE(fournisseurs.adresse, EXCLUDED.adresse),
                ville = COALESCE(fournisseurs.ville, EXCLUDED.ville),
                telephone = COALESCE(fournisseurs.telephone, EXCLUDED.telephone),
                email = COALESCE(fournisseurs.email, EXCLUDED.email),
                site_web = COALESCE(fournisseurs.site_web, EXCLUDED.site_web),
                data_flag = EXCLUDED.data_flag,
                data_note = EXCLUDED.data_note,
                updated_at = EXCLUDED.updated_at
            """,
            (
                supplier_id,
                name,
                getattr(profile, "siret", None),
                getattr(profile, "adresse", None),
                getattr(profile, "ville", None),
                getattr(profile, "telephone", None),
                getattr(profile, "email", None),
                getattr(profile, "site_web", None),
                json.dumps(["Extrait devis"], ensure_ascii=False),
                "[]",
                f"Detected by pipeline quality gate from {getattr(profile, 'source', None) or 'document context'}.",
                now,
                now,
                "OK" if confidence >= decimal.Decimal("0.75") else "NEEDS_REVIEW",
                None if confidence >= decimal.Decimal("0.75") else "Supplier detection confidence below 0.75.",
            ),
        )
        conn.commit()


def persist_document_from_devise(
    *,
    file_id: int,
    raw_devis: dict[str, Any],
    lignes: list[dict[str, Any]],
    source_file: str,
    project_id: int | None = None,
    replace_existing_for_file: bool = True,
) -> dict[str, Any]:
    _ensure_quality_schema()
    raw_devis = dict(raw_devis or {})
    raw_devis["source_file"] = source_file
    # Configured customer identities are client-side, never suppliers.
    for supplier_key in ("fournisseur", "supplier_name"):
        if _is_client_side_identity(raw_devis.get(supplier_key)):
            raw_devis["client"] = _clean_str(raw_devis.get("client")) or _clean_str(raw_devis.get(supplier_key))
            raw_devis[supplier_key] = None
    lignes = _prepare_lignes_for_commit(file_id=file_id, source_file=source_file, raw_lignes=lignes)
    supplier_profile = infer_supplier_profile(
        raw_devis,
        lignes,
        "\n".join(
            str(part)
            for part in (
                source_file,
                raw_devis.get("raw_text_excerpt"),
                raw_devis.get("notes"),
            )
            if part
        ),
    )
    if supplier_profile.name:
        raw_devis["supplier_name"] = supplier_profile.name
        raw_devis["fournisseur"] = supplier_profile.name
    validation_errors: list[str] = []
    try:
        validate_document_before_commit(raw_devis, lignes, supplier_profile)
    except PipelineValidationError as exc:
        validation_errors = list(exc.errors)
        for error in exc.errors:
            record_repair_issue(
                issue_category="pipeline_validation",
                table_name="documents",
                row_id=str(file_id),
                column_name=None,
                diagnosis=f"{source_file}: {error}",
                fix_sql="Document committed with review flags; invalid line candidates were staged.",
                fix_status="NEEDS_REVIEW",
            )

    computed_total = decimal.Decimal("0.00")
    for line in lignes:
        parsed_total = parse_numeric_value(line.get("montant_ht"), allow_zero=False)
        if parsed_total.value is not None:
            computed_total += parsed_total.value
    doc_total_mismatches = [error for error in validation_errors if error.startswith("DOC_TOTAL_MISMATCH")]
    if doc_total_mismatches and computed_total > 0:
        raw_devis["raw_extracted_document_total_ht"] = (
            raw_devis.get("montant_ht") or raw_devis.get("doc_total_ht") or raw_devis.get("total_ht")
        )
        raw_devis["montant_ht"] = float(money(computed_total))
        raw_devis["doc_total_ht"] = float(money(computed_total))

    _upsert_supplier_profile(supplier_profile)
    document_type = _infer_document_type(raw_devis, lignes)
    project_name = _clean_str(raw_devis.get("intitule") or raw_devis.get("projet"))
    # An explicit dossier assignment is authoritative.  Filename/document
    # metadata remains the fallback for older callers that do not provide one.
    if project_id is None:
        project_id = get_or_create_project(project_name) if project_name else None
    if replace_existing_for_file:
        # When a content-addressed file has been safely cloned into multiple
        # dossiers, reprocessing one target must not delete the other dossier
        # copies.  The no-project legacy path retains the old all-copies
        # cleanup behavior for callers that do not identify a target.
        delete_documents_for_file(file_id, project_id=project_id)
    supplier_errors = [
        error for error in validation_errors if error.startswith(("MISSING_SUPPLIER", "LOW_SUPPLIER_CONFIDENCE"))
    ]
    line_errors = [error for error in validation_errors if error.startswith("NO_VALID_LINE_ITEMS")]
    total_errors = [error for error in validation_errors if error.startswith("DOC_TOTAL_MISMATCH")]
    validation_note = "; ".join(validation_errors) if validation_errors else None
    raw_summary_parts = [
        _clean_str(raw_devis.get("notes") or source_file),
        f"Validation review: {validation_note}" if validation_note else None,
    ]

    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO documents
                (file_id, project_id, document_type, supplier_name, client_name,
                 project_name, project_code, document_number, reference_code,
                 issue_date, currency_code, total_ht, total_ttc, raw_summary,
                 supplier_flag, supplier_note, total_flag, total_note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            RETURNING document_id
            """,
            (
                file_id,
                project_id,
                document_type,
                _clean_str(raw_devis.get("supplier_name") or raw_devis.get("fournisseur")),
                _clean_str(raw_devis.get("client")),
                project_name,
                _clean_str(raw_devis.get("lot")),
                _clean_str(raw_devis.get("document_number") or raw_devis.get("reference") or raw_devis.get("doc_ref")),
                _clean_str(raw_devis.get("reference") or raw_devis.get("doc_ref")),
                _safe_date(raw_devis.get("date_devis") or raw_devis.get("date_document")),
                _infer_currency(raw_devis, lignes),
                _safe_float(raw_devis.get("montant_ht") or raw_devis.get("doc_total_ht") or raw_devis.get("total_ht")),
                _safe_float(raw_devis.get("montant_ttc") or raw_devis.get("total_ttc")),
                "\n".join(part for part in raw_summary_parts if part),
                "NEEDS_REVIEW" if supplier_errors else None,
                "; ".join(supplier_errors) or None,
                "RECOMPUTED" if total_errors and computed_total > 0 else ("NEEDS_REVIEW" if line_errors else None),
                "; ".join(total_errors or line_errors) or None,
            ),
        ).fetchone()
        conn.commit()

    document_id = int(row["document_id"])
    _create_source_span(
        entity_type="document",
        entity_id=document_id,
        file_id=file_id,
        text_snippet=_clean_str(raw_devis.get("notes") or source_file),
    )
    _create_document_attributes(document_id, raw_devis)
    section_map = _create_sections(document_id, lignes)
    try:
        line_count = _create_line_items(file_id, document_id, section_map, lignes)
    except Exception:
        # Line/source/spec helpers currently use small independent database
        # transactions. If one helper fails midway, remove the partially
        # materialized document before propagating the error so a retry cannot
        # expose a misleading subset of the DPGF as canonical data. In the
        # safe reprocess path, remove only the new document and leave the old
        # canonical graph intact.
        try:
            if replace_existing_for_file:
                delete_documents_for_file(file_id)
            else:
                delete_document_by_id(document_id)
        except Exception:
            # Preserve the original persistence error; the failed file is
            # already marked failed by the orchestrator and remains retryable.
            pass
        raise
    return {
        "file_id": file_id,
        "document_id": document_id,
        "document_type": document_type,
        "line_items": line_count,
        "validation_errors": validation_errors,
    }


def persist_document_from_fournisseur(
    *,
    file_id: int,
    fournisseur: dict[str, Any],
    produits: list[dict[str, Any]],
    source_file: str,
    replace_existing_for_file: bool = True,
) -> dict[str, Any]:
    if replace_existing_for_file:
        delete_documents_for_file(file_id)

    supplier_name = _clean_str(fournisseur.get("nom")) or Path(source_file).stem
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO documents
                (file_id, document_type, supplier_name, document_number,
                 reference_code, currency_code, raw_summary)
            VALUES (?, 'catalog', ?, ?, ?, ?, ?)
            RETURNING document_id
            """,
            (
                file_id,
                supplier_name,
                _clean_str(fournisseur.get("siret")),
                _clean_str(fournisseur.get("reference")),
                _clean_str(fournisseur.get("devise"))
                or next(
                    (
                        _clean_str(product.get("devise"))
                        for product in produits
                        if _clean_str(product.get("devise"))
                    ),
                    "EUR",
                ),
                source_file,
            ),
        ).fetchone()
        conn.commit()

    document_id = int(row["document_id"])
    _create_source_span(
        entity_type="document",
        entity_id=document_id,
        file_id=file_id,
        text_snippet=source_file,
    )
    lignes = [
        {
            "numero_ligne": p.get("reference"),
            "designation": p.get("designation"),
            "marque": p.get("marque"),
            "unite": p.get("unite"),
            "quantite": 1,
            "prix_unitaire_ht": p.get("prix_net_ht") or p.get("prix_unitaire_ht"),
            "montant_ht": p.get("prix_net_ht") or p.get("prix_unitaire_ht"),
            "attributes": _specs_to_attributes(p.get("specifications")),
        }
        for p in produits
        if p.get("designation")
    ]
    line_count = _create_line_items(file_id, document_id, {}, lignes)
    return {"file_id": file_id, "document_id": document_id, "document_type": "catalog", "line_items": line_count}


def _delete_document_graph(conn: Any, document_id: int) -> None:
    """Delete one canonical document and its non-FK evidence graph."""
    line_rows = conn.execute(
        "SELECT line_item_id FROM line_items WHERE document_id = ?",
        (document_id,),
    ).fetchall()
    section_rows = conn.execute(
        "SELECT section_id FROM document_sections WHERE document_id = ?",
        (document_id,),
    ).fetchall()
    line_ids = [int(row["line_item_id"]) for row in line_rows]
    section_ids = [int(row["section_id"]) for row in section_rows]

    for line_id in line_ids:
        conn.execute(
            "DELETE FROM extracted_specs WHERE entity_type = 'line_item' AND entity_id = ?",
            (str(line_id),),
        )
        conn.execute(
            "DELETE FROM attributes WHERE entity_type = 'line_item' AND entity_id = ?",
            (line_id,),
        )
        conn.execute(
            "DELETE FROM source_spans WHERE entity_type = 'line_item' AND entity_id = ?",
            (line_id,),
        )
    for section_id in section_ids:
        conn.execute(
            "DELETE FROM attributes WHERE entity_type = 'section' AND entity_id = ?",
            (section_id,),
        )

    conn.execute(
        """
        DELETE FROM requirement_matches
        WHERE requirement_id IN (
            SELECT id FROM cps_requirements WHERE document_id = ?
        )
        """,
        (document_id,),
    )
    conn.execute(
        "DELETE FROM cps_requirements WHERE document_id = ?",
        (document_id,),
    )
    conn.execute(
        "DELETE FROM attributes WHERE entity_type = 'document' AND entity_id = ?",
        (document_id,),
    )
    conn.execute(
        "DELETE FROM source_spans WHERE entity_type = 'document' AND entity_id = ?",
        (document_id,),
    )
    # Foreign-key cascades remove sections, lines, review events and staged
    # rows. estimate_lines intentionally keeps its historical row and sets its
    # line_item_id to NULL, matching the existing delete semantics.
    conn.execute("DELETE FROM documents WHERE document_id = ?", (document_id,))


def delete_document_by_id(document_id: int) -> bool:
    """Delete exactly one document graph without touching sibling copies."""
    with get_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM documents WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        if exists is None:
            return False
        _delete_document_graph(conn, int(document_id))
        conn.commit()
    return True


def delete_documents_for_file(file_id: int, project_id: int | None = None) -> int:
    with get_connection() as conn:
        f_row = conn.execute("SELECT source_name FROM files WHERE file_id = ?", (file_id,)).fetchone()
        if f_row:
            sname = f_row["source_name"]
            d_rows = conn.execute("SELECT id FROM devises WHERE source_file = ?", (sname,)).fetchall()
            for dr in d_rows:
                conn.execute("DELETE FROM devise_lignes WHERE devise_id = ?", (dr["id"],))
            conn.execute("DELETE FROM devises WHERE source_file = ?", (sname,))

        document_sql = "SELECT document_id FROM documents WHERE file_id = ?"
        document_params: list[Any] = [file_id]
        if project_id is not None:
            document_sql += " AND project_id = ?"
            document_params.append(project_id)
        doc_rows = conn.execute(document_sql, document_params).fetchall()
        document_ids = [int(row["document_id"]) for row in doc_rows]
        if not document_ids:
            return 0

        for document_id in document_ids:
            _delete_document_graph(conn, document_id)
        conn.commit()
    return len(document_ids)


def list_files(limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM files ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return _rows_to_dicts(rows)


def list_documents(
    q: str | None = None,
    document_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = """
        SELECT
            d.*,
            f.original_filename,
            f.ingestion_status,
            COUNT(DISTINCT li.line_item_id) AS line_count,
            COUNT(DISTINCT CASE WHEN li.line_total_ht IS NOT NULL OR li.unit_price_ht IS NOT NULL THEN li.line_item_id END) AS priced_line_count,
            COUNT(DISTINCT a.attribute_id) AS attribute_count,
            COUNT(DISTINCT CASE WHEN es.validation_status = 'rejected' THEN es.id END) AS rejected_specs_count,
            COUNT(DISTINCT CASE WHEN es.validation_status = 'needs_review' THEN es.id END) AS needs_review_specs_count,
            COALESCE(
                MAX(CASE WHEN li.brand IS NOT NULL AND li.brand <> '' THEN li.brand END),
                MAX(CASE WHEN li.manufacturer IS NOT NULL AND li.manufacturer <> '' THEN li.manufacturer END)
            ) AS primary_brand,
            MAX(CASE WHEN a.attribute_name = 'ocr_needed' THEN 1 ELSE 0 END) AS has_ocr_flag
        FROM documents d
        JOIN files f ON f.file_id = d.file_id
        LEFT JOIN line_items li ON li.document_id = d.document_id
            LEFT JOIN attributes a
            ON (
                (a.entity_type = 'line_item' AND a.entity_id = li.line_item_id)
                OR (a.entity_type = 'document' AND a.entity_id = d.document_id)
            )
        LEFT JOIN extracted_specs es
            ON es.entity_type = 'line_item'
           AND es.entity_id = li.line_item_id::TEXT
        WHERE 1=1
    """
    params: list[Any] = []
    if q:
        sql += """
            AND (
                d.supplier_name ILIKE ? OR d.client_name ILIKE ?
                OR d.project_name ILIKE ? OR d.reference_code ILIKE ?
                OR f.original_filename ILIKE ? OR li.brand ILIKE ?
                OR li.description_raw ILIKE ? OR a.value_text ILIKE ?
            )
        """
        like = f"%{q}%"
        params += [like, like, like, like, like, like, like, like]
    if document_type:
        sql += " AND d.document_type = ?"
        params.append(document_type)
    sql += """
        GROUP BY d.document_id, f.original_filename, f.ingestion_status
        ORDER BY d.created_at DESC
        LIMIT ? OFFSET ?
    """
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    docs = _rows_to_dicts(rows)
    return docs



def list_line_items(
    document_id: int,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                li.*,
                ds.section_name,
                COALESCE(
                    STRING_AGG(
                        CASE
                            WHEN a.attribute_name IS NULL THEN NULL
                            ELSE CONCAT(
                                a.attribute_name,
                                ': ',
                                COALESCE(
                                    a.value_text,
                                    a.value_number::TEXT,
                                    a.value_boolean::TEXT,
                                    a.value_date::TEXT,
                                    a.value_json::TEXT,
                                    ''
                                ),
                                CASE
                                    WHEN a.unit_code IS NULL OR a.unit_code = '' THEN ''
                                    ELSE CONCAT(' ', a.unit_code)
                                END
                            )
                        END,
                        ' | '
                        ORDER BY a.attribute_group NULLS LAST, a.attribute_name
                    ),
                    ''
                ) AS attributes
                ,
                (
                    SELECT COUNT(*)
                    FROM extracted_specs es
                    WHERE es.entity_type = 'line_item'
                      AND es.entity_id = li.line_item_id::TEXT
                      AND es.validation_status = 'rejected'
                ) AS rejected_specs_count,
                (
                    SELECT COUNT(*)
                    FROM extracted_specs es
                    WHERE es.entity_type = 'line_item'
                      AND es.entity_id = li.line_item_id::TEXT
                      AND es.validation_status = 'needs_review'
                ) AS needs_review_specs_count
            FROM line_items li
            LEFT JOIN document_sections ds ON ds.section_id = li.section_id
            LEFT JOIN attributes a
                ON a.entity_type = 'line_item'
               AND a.entity_id = li.line_item_id
            WHERE li.document_id = ?
            GROUP BY li.line_item_id, ds.section_name
            ORDER BY li.row_no ASC NULLS LAST, li.line_item_id ASC
            LIMIT ? OFFSET ?
            """,
            (document_id, limit, offset),
        ).fetchall()
    lines = _rows_to_dicts(rows)
    flat_lines = []
    for idx, l in enumerate(lines, 1):
        # Parse attributes string into dict
        specs_dict = {}
        if l.get("attributes"):
            for part in l["attributes"].split(" | "):
                if ":" in part:
                    k, v = part.split(":", 1)
                    specs_dict[k.strip().lower()] = v.strip()
        flat_lines.append({
            "file": None,  # Not available at line level
            "doc_type": None,
            "date_document": None,
            "validity_date": None,
            "projet": None,
            "fournisseur": None,
            "client": None,
            "doc_ref": None,
            "line_number": l.get("row_no") or idx,
            "ref_fournisseur": l.get("item_ref") or l.get("numero_ligne"),
            "designation": l.get("description_raw"),
            "brand": l.get("brand"),
            "category": l.get("section_name"),
            "qty": l.get("quantity"),
            "unit": l.get("unit_code"),
            "pu_ht": l.get("unit_price_ht"),
            "total_ht": l.get("line_total_ht"),
            "discount_pct": None,  # Not stored in DB
            "tva_pct": l.get("vat_rate"),
            "total_ttc": None,  # Not stored in DB
            "currency": None,  # Not available at line level
            "specs": {
                "power_kw": specs_dict.get("power_kw") or specs_dict.get("power") or specs_dict.get("puissance") or specs_dict.get("puissance_kw"),
                "dimensions_mm": specs_dict.get("dimensions_mm") or specs_dict.get("dimensions") or specs_dict.get("dim"),
                "flow_rate_m3h": specs_dict.get("flow_rate_m3h") or specs_dict.get("flow_rate") or specs_dict.get("debit") or specs_dict.get("debit_m3h"),
                "pressure_pa": specs_dict.get("pressure_pa") or specs_dict.get("pressure") or specs_dict.get("pression") or specs_dict.get("pression_pa"),
                "all": specs_dict, # For debugging/extensibility
            },
            "doc_total_ht": None,
            "confidence_score": None,
            "parse_warnings": None,
            "rejected_specs_count": l.get("rejected_specs_count") or 0,
            "needs_review_specs_count": l.get("needs_review_specs_count") or 0,
        })
    return flat_lines


def list_attributes(entity_type: str, entity_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM attributes
            WHERE entity_type = ? AND entity_id = ?
            ORDER BY attribute_group NULLS LAST, attribute_name ASC
            """,
            (entity_type, entity_id),
        ).fetchall()
    return _rows_to_dicts(rows)


def list_full_db(
    q: str | None = None,
    project_id: int | None = None,
    anomaly_type: str | None = None,
    limit: int = 300,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = """
        SELECT
            f.original_filename,
            f.ingestion_status,
            d.document_id,
            d.project_id,
            d.document_type,
            d.supplier_name,
            d.client_name,
            d.project_name,
            d.reference_code,
            d.currency_code,
            d.total_ht,
            d.total_ttc,
            ds.section_name,
            li.line_item_id,
            li.line_type,
            li.item_ref,
            li.manufacturer,
            li.brand,
            li.series_name,
            li.model_name,
            li.description_raw,
            li.unit_code,
            li.quantity,
            li.unit_price_ht,
            li.line_total_ht,
            li.has_math_error,
            li.has_price_anomaly,
            COALESCE(
                STRING_AGG(
                    CASE
                        WHEN a.attribute_name IS NULL THEN NULL
                        ELSE CONCAT(
                            a.attribute_name,
                            ': ',
                            COALESCE(
                                a.value_text,
                                a.value_number::TEXT,
                                a.value_boolean::TEXT,
                                a.value_date::TEXT,
                                a.value_json::TEXT,
                                ''
                            ),
                            CASE
                                WHEN a.unit_code IS NULL OR a.unit_code = '' THEN ''
                                ELSE CONCAT(' ', a.unit_code)
                            END
                        )
                    END,
                    ' | '
                    ORDER BY a.attribute_group NULLS LAST, a.attribute_name
                ),
                ''
            ) AS attributes,
            (
                SELECT COUNT(*)
                FROM extracted_specs es
                WHERE es.entity_type = 'line_item'
                  AND es.entity_id = li.line_item_id::TEXT
                  AND es.validation_status = 'rejected'
            ) AS rejected_specs_count,
            (
                SELECT COUNT(*)
                FROM extracted_specs es
                WHERE es.entity_type = 'line_item'
                  AND es.entity_id = li.line_item_id::TEXT
                  AND es.validation_status = 'needs_review'
            ) AS needs_review_specs_count
        FROM documents d
        JOIN files f ON f.file_id = d.file_id
        LEFT JOIN line_items li ON li.document_id = d.document_id
        LEFT JOIN document_sections ds ON ds.section_id = li.section_id
        LEFT JOIN attributes a
            ON a.entity_type = 'line_item'
           AND a.entity_id = li.line_item_id
        WHERE 1=1
    """
    params: list[Any] = []
    if q:
        sql += """
            AND (
                f.original_filename ILIKE ?
                OR d.document_type ILIKE ?
                OR d.supplier_name ILIKE ?
                OR d.client_name ILIKE ?
                OR d.project_name ILIKE ?
                OR d.reference_code ILIKE ?
                OR li.item_ref ILIKE ?
                OR li.brand ILIKE ?
                OR li.description_raw ILIKE ?
                OR a.attribute_name ILIKE ?
                OR a.value_text ILIKE ?
            )
        """
        like = f"%{q}%"
        params += [like] * 11
    if project_id:
        sql += " AND d.project_id = ?"
        params.append(project_id)
    if anomaly_type == "math":
        sql += " AND li.has_math_error = TRUE"
    elif anomaly_type == "anomaly":
        sql += " AND li.has_price_anomaly = TRUE"
    elif anomaly_type == "needs_review":
        sql += """
            AND EXISTS (
                SELECT 1
                FROM extracted_specs es_filter
                WHERE es_filter.entity_type = 'line_item'
                  AND es_filter.entity_id = li.line_item_id::TEXT
                  AND es_filter.validation_status IN ('rejected', 'needs_review')
            )
        """
    sql += """
        GROUP BY
            f.original_filename,
            f.ingestion_status,
            d.document_id,
            d.project_id,
            d.document_type,
            d.supplier_name,
            d.client_name,
            d.project_name,
            d.reference_code,
            d.currency_code,
            d.total_ht,
            d.total_ttc,
            ds.section_name,
            li.line_item_id,
            li.line_type,
            li.item_ref,
            li.manufacturer,
            li.brand,
            li.series_name,
            li.model_name,
            li.description_raw,
            li.unit_code,
            li.quantity,
            li.unit_price_ht,
            li.line_total_ht,
            li.has_math_error,
            li.has_price_anomaly,
            d.created_at,
            li.row_no
        ORDER BY d.created_at DESC, li.row_no ASC NULLS LAST, li.line_item_id ASC NULLS LAST
        LIMIT ? OFFSET ?
    """
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    result = _rows_to_dicts(rows)
    explicit_fournisseurs: dict[str, str] = {}
    with get_connection() as conn:
        supplier_rows = conn.execute("SELECT id, nom FROM fournisseurs").fetchall()
    for supplier_row in supplier_rows:
        norm = normalize_text(str(supplier_row["nom"] or ""))
        if norm:
            explicit_fournisseurs[norm] = str(supplier_row["id"])

    for row in result:
        supplier_name = _clean_str(row.get("supplier_name"))
        if normalize_text(str(supplier_name or "")) in {"", "unknown", "inconnu"}:
            supplier_name = _clean_str(row.get("brand") or row.get("manufacturer"))
        row["effective_supplier_name"] = supplier_name
        supplier_norm = normalize_text(str(supplier_name or ""))
        row["fournisseur_id"] = (
            explicit_fournisseurs.get(supplier_norm)
            if supplier_norm in explicit_fournisseurs
            else (_derived_fournisseur_id(supplier_name) if supplier_name else None)
        )
    return make_jsonable(result)


def count_documents() -> int:
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])


def count_files() -> int:
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])


def count_line_items() -> int:
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM line_items").fetchone()[0])


def count_staged_lines_for_file(file_id: int) -> int:
    _ensure_quality_schema()
    with get_connection() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM line_item_staging WHERE file_id = ?",
                (file_id,),
            ).fetchone()[0]
        )


def count_visible_line_items_for_document(document_id: int) -> int:
    with get_connection() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM line_items WHERE document_id = ?",
                (document_id,),
            ).fetchone()[0]
        )


def count_attributes() -> int:
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM attributes").fetchone()[0])


# ---------------------------------------------------------------------------
# Fournisseurs
# ---------------------------------------------------------------------------


def create_fournisseur(
    *,
    nom: str,
    ref_fournisseur: str | None = None,
    siret: str | None = None,
    adresse: str | None = None,
    ville: str | None = None,
    code_postal: str | None = None,
    telephone: str | None = None,
    email: str | None = None,
    site_web: str | None = None,
    domaines: list[str] | None = None,
    commerciaux: list[dict[str, Any]] | None = None,
    notes: str | None = None,
    source_file: str | None = None,
) -> dict[str, Any]:
    fid = _new_id()
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO fournisseurs
                (id, nom, ref_fournisseur, siret, adresse, ville, code_postal, telephone,
                 email, site_web, domaines, commerciaux, notes, source_file,
                 created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                fid, nom, ref_fournisseur, siret, adresse, ville, code_postal, telephone,
                email, site_web,
                json.dumps(domaines or [], ensure_ascii=False),
                json.dumps(commerciaux or [], ensure_ascii=False),
                notes, source_file, now, now,
            ),
        )
        conn.commit()
    return get_fournisseur(fid) or {}


def get_fournisseur(fid: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM fournisseurs WHERE id = ?", (fid,)
        ).fetchone()
    fournisseur = _row_to_dict(row)
    if is_customer_identity((fournisseur or {}).get("nom")):
        return None
    return fournisseur


def list_fournisseurs(
    q: str | None = None,
    domaine: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM fournisseurs WHERE TRUE"
    params: list[Any] = []
    if q:
        sql += " AND (nom LIKE ? OR email LIKE ? OR ville LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if domaine:
        sql += " AND domaines LIKE ?"
        params.append(f"%{domaine}%")
    sql += " ORDER BY nom ASC LIMIT ? OFFSET ?"
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    fournisseurs = [item for item in _rows_to_dicts(rows) if not is_customer_identity(item.get("nom"))]
    for fournisseur in fournisseurs:
        fournisseur["produit_count"] = _count_fournisseur_products(
            str(fournisseur.get("id") or ""),
            str(fournisseur.get("nom") or ""),
        )
    return fournisseurs


def count_fournisseurs(q: str | None = None, domaine: str | None = None) -> int:
    sql = "SELECT nom FROM fournisseurs WHERE TRUE"
    params: list[Any] = []
    if q:
        sql += " AND (nom LIKE ? OR email LIKE ? OR ville LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if domaine:
        sql += " AND domaines LIKE ?"
        params.append(f"%{domaine}%")
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
        return sum(1 for row in rows if not is_customer_identity(row[0]))


_EXTRACTED_FOURNISSEUR_PREFIX = "extracted-"


def _derived_fournisseur_id(nom: str) -> str:
    norm = normalize_text(nom)
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]
    return f"{_EXTRACTED_FOURNISSEUR_PREFIX}{digest}"


def _extracted_fournisseur_candidates(q: str | None = None) -> list[dict[str, Any]]:
    """Suppliers/manufacturers inferred from imported devis documents.

    The `fournisseurs` table stores explicit catalogue imports. Quote imports also
    extract supplier/brand names, so the UI needs a read-only supplier view for
    those names without pretending they are catalogue-backed rows.
    """
    sql = """
        WITH candidates AS (
            SELECT
                d.supplier_name AS nom,
                COUNT(DISTINCT d.document_id)::BIGINT AS document_count,
                COUNT(li.line_item_id)::BIGINT AS produit_count,
                MIN(f.original_filename) AS source_file
            FROM documents d
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN line_items li ON li.document_id = d.document_id
            WHERE d.supplier_name IS NOT NULL
              AND BTRIM(d.supplier_name) <> ''
              AND LOWER(BTRIM(d.supplier_name)) <> 'unknown'
            GROUP BY d.supplier_name

            UNION ALL

            SELECT
                li.brand AS nom,
                COUNT(DISTINCT d.document_id)::BIGINT AS document_count,
                COUNT(li.line_item_id)::BIGINT AS produit_count,
                MIN(f.original_filename) AS source_file
            FROM line_items li
            JOIN documents d ON d.document_id = li.document_id
            JOIN files f ON f.file_id = d.file_id
            WHERE li.brand IS NOT NULL
              AND BTRIM(li.brand) <> ''
            GROUP BY li.brand
        )
        SELECT
            MIN(nom) AS nom,
            MAX(document_count) AS document_count,
            MAX(produit_count) AS produit_count,
            MIN(source_file) AS source_file
        FROM candidates
    """
    params: list[Any] = []
    if q:
        sql += " WHERE nom ILIKE ?"
        params.append(f"%{q}%")
    sql += " GROUP BY LOWER(BTRIM(nom)) ORDER BY MIN(nom) ASC"

    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    candidates: list[dict[str, Any]] = []
    for row in _rows_to_dicts(rows):
        nom = _clean_str(row.get("nom"))
        norm = normalize_text(nom or "")
        if not nom or not norm or norm in {"unknown", "inconnu"} or is_customer_identity(nom):
            continue
        produit_count = int(row.get("produit_count") or 0)
        document_count = int(row.get("document_count") or 0)
        candidates.append(
            {
                "id": _derived_fournisseur_id(nom),
                "nom": nom,
                "ref_fournisseur": None,
                "siret": None,
                "adresse": None,
                "ville": None,
                "code_postal": None,
                "telephone": None,
                "email": None,
                "site_web": None,
                "domaines": ["Extrait devis"],
                "commerciaux": [],
                "notes": f"{document_count} document(s) extrait(s)",
                "source_file": row.get("source_file"),
                "produit_count": produit_count,
                "created_at": None,
                "updated_at": None,
                "_derived": True,
            }
        )
    return candidates


def list_extracted_fournisseurs(
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
    exclude_norm_names: set[str] | None = None,
) -> list[dict[str, Any]]:
    exclude_norm_names = exclude_norm_names or set()
    candidates = [
        item
        for item in _extracted_fournisseur_candidates(q=q)
        if normalize_text(str(item.get("nom") or "")) not in exclude_norm_names
    ]
    return candidates[offset : offset + limit]


def count_extracted_fournisseurs(
    q: str | None = None,
    exclude_norm_names: set[str] | None = None,
) -> int:
    return len(
        list_extracted_fournisseurs(
            q=q,
            limit=10_000,
            offset=0,
            exclude_norm_names=exclude_norm_names,
        )
    )


def _get_extracted_fournisseur_candidate(fid: str) -> dict[str, Any] | None:
    if not fid.startswith(_EXTRACTED_FOURNISSEUR_PREFIX):
        return None
    for item in _extracted_fournisseur_candidates():
        if item["id"] == fid:
            return item
    return None


def _fournisseur_name_for_products(fid: str) -> str | None:
    candidate = _get_extracted_fournisseur_candidate(fid)
    if candidate is not None:
        return _clean_str(candidate.get("nom"))
    fournisseur = get_fournisseur(fid)
    if fournisseur is None:
        return None
    return _clean_str(fournisseur.get("nom"))


def _count_fournisseur_products(fid: str, nom: str | None = None) -> int:
    catalog_count = 0
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM fournisseur_produits WHERE fournisseur_id = ?",
            (fid,),
        ).fetchone()
        catalog_count = int(row[0] or 0)

    supplier_name = _clean_str(nom) or _fournisseur_name_for_products(fid)
    if not supplier_name:
        return catalog_count
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM line_items li
            JOIN documents d ON d.document_id = li.document_id
            WHERE (
                LOWER(BTRIM(COALESCE(li.brand, ''))) = LOWER(BTRIM(?))
                OR LOWER(BTRIM(COALESCE(d.supplier_name, ''))) = LOWER(BTRIM(?))
            )
            """,
            (supplier_name, supplier_name),
        ).fetchone()
    return catalog_count + int(row[0] or 0)


def list_extracted_fournisseur_produits(
    fournisseur_id: str,
    q: str | None = None,
    categorie: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    nom = _fournisseur_name_for_products(fournisseur_id)
    if not nom:
        return []
    sql = """
        SELECT
            li.line_item_id::TEXT AS id,
            li.item_ref AS reference,
            li.description_raw AS designation,
            COALESCE(li.brand, d.supplier_name) AS marque,
            ds.section_name AS categorie,
            li.unit_code AS unite,
            li.unit_price_ht AS prix_unitaire_ht,
            NULL AS remise_pct,
            COALESCE(li.line_total_ht, li.unit_price_ht) AS prix_net_ht,
            COALESCE(d.currency_code, 'MAD') AS devise,
            f.original_filename AS source_file,
            li.quantity AS quantite,
            '' AS specifications
        FROM line_items li
        JOIN documents d ON d.document_id = li.document_id
        JOIN files f ON f.file_id = d.file_id
        LEFT JOIN document_sections ds ON ds.section_id = li.section_id
        WHERE (
            LOWER(BTRIM(COALESCE(li.brand, ''))) = LOWER(BTRIM(?))
            OR LOWER(BTRIM(COALESCE(d.supplier_name, ''))) = LOWER(BTRIM(?))
        )
    """
    params: list[Any] = [nom, nom]
    if q:
        sql += """
            AND (
                li.description_raw ILIKE ?
                OR li.item_ref ILIKE ?
                OR li.brand ILIKE ?
            )
        """
        like = f"%{q}%"
        params += [like, like, like]
    if categorie:
        sql += " AND ds.section_name ILIKE ?"
        params.append(f"%{categorie}%")
    sql += """
        ORDER BY f.original_filename ASC, li.row_no ASC NULLS LAST, li.line_item_id ASC
        LIMIT ? OFFSET ?
    """
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


def get_extracted_fournisseur_profile(fid: str) -> dict[str, Any] | None:
    candidate = _get_extracted_fournisseur_candidate(fid)
    if candidate is None:
        return None
    produits = list_extracted_fournisseur_produits(fid, limit=500)
    profile = dict(candidate)
    profile["produits"] = produits
    profile["produit_count"] = len(produits)
    return profile


def update_fournisseur(fid: str, **changes: Any) -> dict[str, Any] | None:
    allowed = {
        "nom", "ref_fournisseur", "siret", "adresse", "ville", "code_postal",
        "telephone", "email", "site_web", "domaines", "commerciaux", "notes",
    }
    assignments: list[str] = []
    values: list[Any] = []
    for key, val in changes.items():
        if key not in allowed:
            continue
        if key in ("domaines", "commerciaux") and isinstance(val, list):
            val = json.dumps(val, ensure_ascii=False)
        assignments.append(f"{key} = ?")
        values.append(val)
    if not assignments:
        return get_fournisseur(fid)
    assignments.append("updated_at = ?")
    values.append(_utc_now())
    values.append(fid)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE fournisseurs SET {', '.join(assignments)} WHERE id = ?",
            tuple(values),
        )
        conn.commit()
    return get_fournisseur(fid)


def get_fournisseur_profile(fid: str) -> dict[str, Any] | None:
    """Return fournisseur with its product list in one shot (for the profile page)."""
    f = get_fournisseur(fid)
    if f is None:
        return None
    # Parse JSON arrays stored as text
    for field in ("domaines", "commerciaux"):
        raw = f.get(field)
        if isinstance(raw, str):
            try:
                f[field] = json.loads(raw)
            except Exception:
                f[field] = []
        elif f.get(field) is None:
            f[field] = []
    produits = _merge_product_rows(
        list_fournisseur_produits(fid, limit=500),
        list_extracted_fournisseur_produits(fid, limit=500),
    )
    # Parse specifications JSON in each product
    for p in produits:
        specs = p.get("specifications")
        if isinstance(specs, str) and specs:
            try:
                p["specifications"] = json.loads(specs)
            except Exception:
                p["specifications"] = {}
    f["produits"] = produits
    f["produit_count"] = len(produits)
    return f


def _merge_product_rows(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for group in groups:
        dedupe_against_existing = bool(seen)
        for product in group:
            key = (
                normalize_text(str(product.get("reference") or "")),
                normalize_text(str(product.get("designation") or "")),
                normalize_text(str(product.get("source_file") or "")),
            )
            if dedupe_against_existing and key in seen:
                continue
            seen.add(key)
            merged.append(product)
    return merged


def delete_fournisseur(fid: str) -> int:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM fournisseurs WHERE id = ?", (fid,))
        conn.commit()
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# Fournisseur Produits
# ---------------------------------------------------------------------------


def bulk_create_fournisseur_produits(
    fournisseur_id: str,
    produits: list[dict[str, Any]],
    source_file: str | None = None,
) -> int:
    now = _utc_now()
    rows = []
    audits: list[tuple[str, list[Any]]] = []
    for p in produits:
        product_id = _new_id()
        pu = _safe_float(p.get("prix_unitaire_ht"))
        remise = _safe_float(p.get("remise_pct"))
        net = None
        if pu is not None and remise is not None:
            net = round(pu * (1 - remise / 100), 4)
        elif pu is not None:
            net = pu
        specs = p.get("specifications")
        audited_specs: list[Any] = []
        if isinstance(specs, dict):
            trusted_specs, audited_specs = filter_trusted_spec_dict(
                specs,
                context_text=" ".join(str(part or "") for part in (p.get("designation"), p.get("reference"), p.get("marque"))),
            )
            specs = json.dumps(trusted_specs, ensure_ascii=False) if trusted_specs else None
        details = p.get("details")
        if isinstance(details, (dict, list)):
            details = json.dumps(details, ensure_ascii=False)
        elif details is not None:
            details = str(details)
        audits.append((product_id, audited_specs))
        rows.append((
            product_id,
            fournisseur_id,
            _clean_str(p.get("reference")),
            _clean_str(p.get("designation")) or "—",
            _clean_str(p.get("marque")),
            _clean_str(p.get("categorie")),
            _clean_str(p.get("unite")),
            pu,
            remise,
            net,
            _clean_str(p.get("devise")) or "EUR",
            specs,
            source_file,
            now,
            details,
        ))
    if not rows:
        return 0
    with get_connection() as conn:
        conn.executemany(
            """
            INSERT INTO fournisseur_produits
                (id, fournisseur_id, reference, designation, marque,
                 categorie, unite, prix_unitaire_ht, remise_pct, prix_net_ht,
                 devise, specifications, source_file, created_at, details)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            rows,
        )
        conn.commit()
    for product_id, audited_specs in audits:
        for spec in audited_specs:
            create_extracted_spec(
                entity_type="fournisseur_produit",
                entity_id=product_id,
                spec_type=spec.type,
                value_text=spec.value,
                unit_code=spec.unit,
                raw_match=spec.raw_match,
                normalized_value=spec.normalized_value,
                confidence=spec.confidence,
                source_document=source_file,
                validation_status=spec.validation_status,
                rejection_reason=spec.rejection_reason,
                metadata=spec.to_dict(),
            )
    return len(rows)


def list_fournisseur_produits(
    fournisseur_id: str,
    q: str | None = None,
    categorie: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM fournisseur_produits WHERE fournisseur_id = ?"
    params: list[Any] = [fournisseur_id]
    if q:
        sql += " AND (designation LIKE ? OR reference LIKE ? OR marque LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if categorie:
        sql += " AND categorie = ?"
        params.append(categorie)
    sql += " ORDER BY designation ASC LIMIT ? OFFSET ?"
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


def delete_fournisseur_produits(fournisseur_id: str) -> int:
    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM fournisseur_produits WHERE fournisseur_id = ?",
            (fournisseur_id,),
        )
        conn.commit()
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# Devises (historical quotes)
# ---------------------------------------------------------------------------

PRICING_SCOPES = {
    "historical_quote_ratebook",
    "construction_work_ratebook",
}
PRICING_KINDS = {
    "historical_estimate",
    "installed_work",
    "labor",
}


def _validate_ratebook_source_metadata(row: Any) -> None:
    """Require provenance and currency before a quote enters auto-pricing."""
    if not str(row["source_file"] or "").strip() and not str(row["source_url"] or "").strip():
        raise ValueError("La source du devis doit conserver un fichier ou une URL de provenance.")
    if not str(row["currency_code"] or "").strip():
        raise ValueError("La devise du devis doit être renseignée avant approbation.")


def create_devise(
    *,
    reference: str | None = None,
    intitule: str | None = None,
    client: str | None = None,
    date_devis: str | None = None,
    currency_code: str | None = None,
    source_url: str | None = None,
    validity_date: str | None = None,
    tax_basis: str | None = None,
    pricing_scope: str = "historical_quote_ratebook",
    pricing_kind: str = "historical_estimate",
    pricing_approved: bool = False,
    pricing_approved_by: str | None = None,
    pricing_approved_at: str | None = None,
    pricing_approval_note: str | None = None,
    montant_ht: float | None = None,
    montant_ttc: float | None = None,
    statut: str | None = None,
    lot: str | None = None,
    localisation: str | None = None,
    notes: str | None = None,
    source_file: str | None = None,
) -> dict[str, Any]:
    normalized_scope = str(pricing_scope or "").strip().lower()
    normalized_kind = str(pricing_kind or "").strip().lower()
    if normalized_scope not in PRICING_SCOPES:
        raise ValueError("Unsupported pricing scope")
    if normalized_kind not in PRICING_KINDS:
        raise ValueError("Unsupported pricing kind")
    if normalized_scope == "historical_quote_ratebook" and normalized_kind != "historical_estimate":
        raise ValueError("Historical quote sources must use historical_estimate")
    if normalized_scope == "construction_work_ratebook" and normalized_kind not in {"installed_work", "labor"}:
        raise ValueError("Construction-work sources must be labor or installed_work")
    did = _new_id()
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO devises
                (id, reference, intitule, client, date_devis,
                 currency_code, source_url, validity_date, tax_basis,
                 pricing_scope, pricing_kind,
                 pricing_approved, pricing_approved_by,
                 pricing_approved_at, pricing_approval_note,
                 montant_ht, montant_ttc, statut, lot, localisation,
                 notes, source_file, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                did, reference, intitule, client, date_devis, currency_code,
                source_url, validity_date, tax_basis,
                normalized_scope, normalized_kind,
                bool(pricing_approved), pricing_approved_by, pricing_approved_at,
                pricing_approval_note,
                montant_ht, montant_ttc, statut, lot, localisation,
                notes, source_file, now, now,
            ),
        )
        conn.commit()
    return get_devise(did) or {}


def approve_devise_for_pricing(
    devise_id: str,
    *,
    reviewer_id: str,
    reason: str,
    tax_basis: str = "HT",
    valid_until: str | None = None,
    pricing_scope: str = "historical_quote_ratebook",
    pricing_kind: str = "historical_estimate",
) -> dict[str, Any]:
    """Approve a stored quote as a ratebook source after human review.

    Historical quote rows are never eligible for automatic matching merely
    because they were imported. This explicit source-level approval records
    who accepted the quote, why, and when, and requires at least one positive
    unit price before the source can participate in costing.
    """
    reviewer = str(reviewer_id or "").strip()
    note = str(reason or "").strip()
    if not reviewer:
        raise ValueError("reviewer_id is required")
    if not note:
        raise ValueError("reason is required")
    normalized_tax_basis = str(tax_basis or "").strip().upper()
    if normalized_tax_basis != "HT":
        raise ValueError("Only HT prices can enter the automatic ratebook")
    normalized_scope = str(pricing_scope or "").strip().lower()
    normalized_kind = str(pricing_kind or "").strip().lower()
    if normalized_scope not in PRICING_SCOPES:
        raise ValueError("Unsupported pricing scope")
    if normalized_kind not in PRICING_KINDS:
        raise ValueError("Unsupported pricing kind")
    if normalized_scope == "historical_quote_ratebook" and normalized_kind != "historical_estimate":
        raise ValueError("Historical quote sources must use historical_estimate")
    if normalized_scope == "construction_work_ratebook" and normalized_kind not in {"installed_work", "labor"}:
        raise ValueError("Construction-work sources must be labor or installed_work")
    if valid_until:
        try:
            date.fromisoformat(str(valid_until))
        except ValueError as exc:
            raise ValueError("valid_until must use YYYY-MM-DD") from exc
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT id, source_file, source_url, currency_code
            FROM devises
            WHERE id = ?
            """,
            (devise_id,),
        ).fetchone()
        if row is None:
            raise LookupError("Devis introuvable.")
        _validate_ratebook_source_metadata(row)
        positive_lines = conn.execute(
            """
            SELECT COUNT(*)
            FROM devise_lignes
            WHERE devise_id = ?
              AND prix_unitaire_ht IS NOT NULL
              AND prix_unitaire_ht > 0
            """,
            (devise_id,),
        ).fetchone()[0]
        if not positive_lines:
            raise ValueError("Le devis ne contient aucun prix unitaire positif à approuver.")
        conn.execute(
            """
            UPDATE devises
            SET pricing_approved = TRUE,
                tax_basis = ?,
                pricing_scope = ?,
                pricing_kind = ?,
                validity_date = COALESCE(?, validity_date),
                pricing_approved_by = ?,
                pricing_approved_at = ?,
                pricing_approval_note = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (normalized_tax_basis, normalized_scope, normalized_kind, valid_until, reviewer, now, note, now, devise_id),
        )
        conn.commit()
    return get_devise(devise_id) or {}


def get_devise(did: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM devises WHERE id = ?", (did,)
        ).fetchone()
    return _row_to_dict(row)


def list_devises(
    q: str | None = None,
    statut: str | None = None,
    client: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = """
        SELECT d.*,
               (SELECT COUNT(*) FROM devise_lignes dl
                WHERE dl.devise_id = d.id) AS line_count,
               (SELECT COUNT(*) FROM devise_lignes dl
                WHERE dl.devise_id = d.id
                  AND dl.prix_unitaire_ht IS NOT NULL
                  AND dl.prix_unitaire_ht > 0) AS positive_price_count
        FROM devises d
        WHERE 1=1
    """
    params: list[Any] = []
    if q:
        sql += " AND (intitule LIKE ? OR reference LIKE ? OR client LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if statut:
        sql += " AND statut = ?"
        params.append(statut)
    if client:
        sql += " AND client LIKE ?"
        params.append(f"%{client}%")
    sql += " ORDER BY date_devis DESC, created_at DESC LIMIT ? OFFSET ?"
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


def count_devises(
    q: str | None = None,
    statut: str | None = None,
    client: str | None = None,
) -> int:
    sql = "SELECT COUNT(*) FROM devises WHERE 1=1"
    params: list[Any] = []
    if q:
        sql += " AND (intitule LIKE ? OR reference LIKE ? OR client LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if statut:
        sql += " AND statut = ?"
        params.append(statut)
    if client:
        sql += " AND client LIKE ?"
        params.append(f"%{client}%")
    with get_connection() as conn:
        return int(conn.execute(sql, params).fetchone()[0])


def update_devise(did: str, **changes: Any) -> dict[str, Any] | None:
    allowed = {
        "reference", "intitule", "client", "date_devis", "currency_code",
        "montant_ht", "montant_ttc", "statut", "lot",
        "localisation", "notes",
    }
    assignments: list[str] = []
    values: list[Any] = []
    for key, val in changes.items():
        if key not in allowed:
            continue
        assignments.append(f"{key} = ?")
        values.append(val)
    if not assignments:
        return get_devise(did)
    assignments.append("updated_at = ?")
    values.append(_utc_now())
    values.append(did)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE devises SET {', '.join(assignments)} WHERE id = ?",
            tuple(values),
        )
        conn.commit()
    return get_devise(did)


def delete_devise(did: str) -> int:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM devises WHERE id = ?", (did,))
        conn.commit()
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# Devise Lignes
# ---------------------------------------------------------------------------


def bulk_create_devise_lignes(
    devise_id: str,
    lignes: list[dict[str, Any]],
) -> int:
    now = _utc_now()
    rows = []
    for lg in lignes:
        if not isinstance(lg, dict):
            continue
        classification = classify_line_item(lg)
        if not classification.accepted:
            candidate = dict(classification.line)
            if not is_reviewable_product_line(candidate):
                continue
            classification = classify_line_item(candidate, threshold=decimal.Decimal("0.50"))
        normalized, issues = normalize_line_for_commit(classification.line)
        if _fatal_line_issues(issues, normalized):
            continue
        qte = _safe_float(normalized.get("quantite"))
        pu = _safe_float(normalized.get("prix_unitaire_ht"))
        montant = _safe_float(normalized.get("montant_ht"))
        rows.append((
            _new_id(),
            devise_id,
            _clean_str(normalized.get("numero_ligne") or normalized.get("item_ref") or normalized.get("ref_fournisseur")),
            _clean_str(normalized.get("chapitre") or normalized.get("category")),
            _clean_str(normalized.get("sous_chapitre")),
            _clean_str(normalized.get("designation")),
            _clean_str(normalized.get("marque") or normalized.get("brand")),
            normalized.get("fournisseur_id"),
            _clean_str(normalized.get("unite") or normalized.get("unit")),
            qte,
            pu,
            montant,
            now,
        ))
    if not rows:
        return 0
    with get_connection() as conn:
        conn.executemany(
            """
            INSERT INTO devise_lignes
                (id, devise_id, numero_ligne, chapitre, sous_chapitre,
                 designation, marque, fournisseur_id, unite,
                 quantite, prix_unitaire_ht, montant_ht, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            rows,
        )
        conn.commit()
    return len(rows)


def list_devise_lignes(
    devise_id: str,
    q: str | None = None,
    chapitre: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM devise_lignes WHERE devise_id = ?"
    params: list[Any] = [devise_id]
    if q:
        sql += " AND (designation LIKE ? OR marque LIKE ?)"
        like = f"%{q}%"
        params += [like, like]
    if chapitre:
        sql += " AND chapitre = ?"
        params.append(chapitre)
    sql += " ORDER BY created_at ASC LIMIT ? OFFSET ?"
    params += [limit, offset]
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


# ---------------------------------------------------------------------------
# Database Imports journal
# ---------------------------------------------------------------------------


def create_import(
    import_id: str,
    import_type: str,
    file_name: str,
    relative_path: str | None = None,
    api_key_used: bool = False,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO database_imports
                (id, import_type, file_name, relative_path, status,
                 rows_imported, error_text, api_key_used, created_at, finished_at, payload_json)
            VALUES (?,?,?,?,'queued',NULL,NULL,?,?,NULL,?)
            """,
            (import_id, import_type, file_name, relative_path,
             1 if api_key_used else 0, now, Json(payload or {})),
        )
        conn.commit()
    return get_import(import_id) or {}


def set_import_running(import_id: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE database_imports SET status='running', error_text=NULL WHERE id=?",
            (import_id,),
        )
        conn.commit()


def set_import_success(import_id: str, rows_imported: int) -> None:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE database_imports
            SET status='succeeded', rows_imported=?, error_text=NULL, finished_at=?
            WHERE id=?
            """,
            (rows_imported, now, import_id),
        )
        conn.commit()


def set_import_partial(import_id: str, rows_imported: int, reasons: list[str] | str | None = None) -> None:
    now = _utc_now()
    reason_text = "; ".join(reasons) if isinstance(reasons, list) else (reasons or "Partial import quality.")
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE database_imports
            SET status='partial', rows_imported=?, error_text=?, finished_at=?
            WHERE id=?
            """,
            (rows_imported, reason_text[:4000], now, import_id),
        )
        conn.commit()


def set_import_skipped(import_id: str, rows_imported: int = 0, reason: str | None = None) -> None:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE database_imports
            SET status='skipped', rows_imported=?, error_text=?, finished_at=?
            WHERE id=?
            """,
            (rows_imported, reason, now, import_id),
        )
        conn.commit()


def set_import_failed(import_id: str, error: str) -> None:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE database_imports
            SET status='failed', error_text=?, finished_at=?
            WHERE id=?
            """,
            (error[:4000], now, import_id),
        )
        conn.commit()


def get_import(import_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM database_imports WHERE id=?", (import_id,)
        ).fetchone()
    return _row_to_dict(row)


def list_imports(
    import_type: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM database_imports WHERE 1=1"
    params: list[Any] = []
    if import_type:
        sql += " AND import_type = ?"
        params.append(import_type)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


# ---------------------------------------------------------------------------
# Unified search + cross-reference
# ---------------------------------------------------------------------------


def search_product_candidates(
    q: str,
    *,
    supplier_id: str | None = None,
    limit: int = 120,
    include_line_items: bool = True,
    include_historical_quotes: bool = False,
    include_construction_work_rates: bool = False,
) -> list[dict[str, Any]]:
    terms = [
        part
        for part in re.split(r"\s+", str(q or "").strip())
        if part and re.search(r"[A-Za-z0-9À-ÿ]", part)
    ]
    likes = [f"%{term}%" for term in terms[:5]] or [f"%{q}%"]
    product_where = ["1=1"]
    product_params: list[Any] = []
    if supplier_id:
        product_where.append("fp.fournisseur_id = ?")
        product_params.append(supplier_id)
    if likes:
        text_clauses = []
        for like in likes:
            text_clauses.append(
                """
                (
                    fp.designation ILIKE ? OR fp.reference ILIKE ? OR fp.marque ILIKE ?
                    OR fp.categorie ILIKE ? OR f.nom ILIKE ? OR pe.normalized_text ILIKE ?
                )
                """
            )
            normalized_like = like.lower()
            product_params.extend([like, like, like, like, like, normalized_like])
        product_where.append("(" + " OR ".join(text_clauses) + ")")

    product_sql = f"""
        SELECT
            fp.id AS product_id,
            fp.fournisseur_id AS supplier_id,
            fp.reference,
            fp.designation,
            fp.marque,
            fp.categorie,
            fp.unite,
            fp.prix_unitaire_ht,
            fp.prix_net_ht,
            fp.devise,
            fp.specifications,
            fp.details,
            fp.source_file,
            f.nom AS supplier_name,
            pe.normalized_text,
            0 AS usage_count,
            'supplier_product' AS source_type
        FROM fournisseur_produits fp
        JOIN fournisseurs f ON f.id = fp.fournisseur_id
        LEFT JOIN product_embeddings pe
            ON pe.product_id = fp.id
           AND pe.embedding_model = 'normalized-text-only'
        WHERE {' AND '.join(product_where)}
        ORDER BY fp.designation ASC
        LIMIT ?
    """
    product_params.append(limit)

    with get_connection() as conn:
        rows = conn.execute(product_sql, product_params).fetchall()
    candidates = _rows_to_dicts(rows)

    if include_historical_quotes:
        quote_params: list[Any] = []
        quote_clauses: list[str] = [
            "dl.prix_unitaire_ht IS NOT NULL",
            "dl.prix_unitaire_ht > 0",
            "COALESCE(d.pricing_approved, FALSE) = TRUE",
            "(d.validity_date IS NULL OR d.validity_date >= CURRENT_DATE::TEXT)",
        ]
        if supplier_id:
            quote_clauses.append("dl.fournisseur_id = ?")
            quote_params.append(supplier_id)
        quote_text_clauses: list[str] = []
        for like in likes:
            quote_text_clauses.append(
                """
                (
                    dl.designation ILIKE ? OR dl.numero_ligne ILIKE ?
                    OR dl.chapitre ILIKE ? OR dl.sous_chapitre ILIKE ?
                    OR d.intitule ILIKE ?
                )
                """
            )
            quote_params.extend([like, like, like, like, like])
        if quote_text_clauses:
            quote_clauses.append("(" + " OR ".join(quote_text_clauses) + ")")
        quote_params.append(limit)
        quote_sql = f"""
            SELECT
                CONCAT('historical_quote:', dl.id) AS product_id,
                dl.fournisseur_id AS supplier_id,
                dl.numero_ligne AS reference,
                dl.designation,
                dl.marque,
                dl.chapitre AS categorie,
                dl.unite,
                dl.prix_unitaire_ht,
                NULL::REAL AS prix_net_ht,
                d.currency_code AS devise,
                NULL::TEXT AS specifications,
                dl.details AS details,
                dl.dimensions,
                dl.power,
                dl.pressure,
                dl.temperature,
                d.notes AS source_notes,
                d.source_file,
                d.source_url,
                d.validity_date,
                d.tax_basis,
                d.pricing_scope,
                d.pricing_kind,
                NULL::TEXT AS supplier_name,
                dl.designation AS normalized_text,
                0 AS usage_count,
                'historical_quote' AS source_type,
                'historical_quote_ht' AS price_type,
                dl.id AS historical_quote_line_id,
                d.reference AS devis_reference,
                d.date_devis AS devis_date
            FROM devise_lignes dl
            JOIN devises d ON d.id = dl.devise_id
            WHERE {' AND '.join(quote_clauses)}
            ORDER BY d.date_devis DESC NULLS LAST, dl.created_at DESC
            LIMIT ?
        """
        with get_connection() as conn:
            quote_rows = conn.execute(quote_sql, quote_params).fetchall()
        candidates.extend(_rows_to_dicts(quote_rows))

    if include_construction_work_rates:
        work_params: list[Any] = []
        work_clauses = [
            "cwr.approved = TRUE",
            "cwr.unit_rate_ht > 0",
            "(cwr.valid_until IS NULL OR cwr.valid_until >= CURRENT_DATE::TEXT)",
        ]
        work_text_clauses: list[str] = []
        for like in likes:
            work_text_clauses.append(
                "(cwr.designation ILIKE ? OR cwr.code ILIKE ? OR cwr.normalized_text ILIKE ?)"
            )
            work_params.extend([like, like, like])
        if work_text_clauses:
            work_clauses.append("(" + " OR ".join(work_text_clauses) + ")")
        work_params.append(limit)
        work_sql = f"""
            SELECT
                cwr.work_rate_id AS product_id,
                NULL::TEXT AS supplier_id,
                cwr.code AS reference,
                cwr.designation,
                NULL::TEXT AS marque,
                'construction_work' AS categorie,
                cwr.unit_code AS unite,
                cwr.unit_rate_ht AS prix_unitaire_ht,
                NULL::REAL AS prix_net_ht,
                cwr.currency_code AS devise,
                NULL::TEXT AS specifications,
                cwr.work_rate_components AS details,
                cwr.source_file,
                cwr.source_url,
                cwr.source_page,
                cwr.source_row,
                cwr.valid_until AS validity_date,
                cwr.source_basis AS price_type,
                'construction_work_ratebook' AS pricing_scope,
                cwr.pricing_kind,
                cwr.work_rate_components,
                cwr.designation AS normalized_text,
                0 AS usage_count,
                'construction_work_rate' AS source_type
            FROM construction_work_rates cwr
            WHERE {' AND '.join(work_clauses)}
            ORDER BY cwr.designation ASC
            LIMIT ?
        """
        with get_connection() as conn:
            work_rows = conn.execute(work_sql, work_params).fetchall()
        candidates.extend(_rows_to_dicts(work_rows))

    if not supplier_id and include_line_items:
        line_params: list[Any] = []
        line_clauses = []
        for like in likes:
            line_clauses.append(
                """
                (
                    li.description_raw ILIKE ? OR li.item_ref ILIKE ? OR li.brand ILIKE ?
                    OR ds.section_name ILIKE ? OR d.supplier_name ILIKE ?
                )
                """
            )
            line_params.extend([like, like, like, like, like])
        line_sql = f"""
            SELECT
                NULL::TEXT AS product_id,
                NULL::TEXT AS supplier_id,
                li.line_item_id,
                li.item_ref AS reference,
                li.description_raw AS designation,
                li.brand AS marque,
                ds.section_name AS categorie,
                li.unit_code AS unite,
                li.unit_price_ht AS prix_unitaire_ht,
                NULL::REAL AS prix_net_ht,
                d.currency_code AS devise,
                NULL::TEXT AS specifications,
                d.raw_summary AS details,
                f.original_filename AS source_file,
                d.supplier_name AS supplier_name,
                li.description_norm AS normalized_text,
                1 AS usage_count,
                'line_item' AS source_type
            FROM line_items li
            JOIN documents d ON d.document_id = li.document_id
            JOIN files f ON f.file_id = d.file_id
            LEFT JOIN document_sections ds ON ds.section_id = li.section_id
            WHERE d.document_type IS DISTINCT FROM 'catalog'
              AND ({' OR '.join(line_clauses) if line_clauses else '1=1'})
            ORDER BY li.line_item_id DESC
            LIMIT ?
        """
        line_params.append(max(20, limit // 2))
        with get_connection() as conn:
            line_rows = conn.execute(line_sql, line_params).fetchall()
        candidates.extend(_rows_to_dicts(line_rows))

    if not candidates:
        fallback_params: list[Any] = []
        fallback_where = "1=1"
        if supplier_id:
            fallback_where = "fp.fournisseur_id = ?"
            fallback_params.append(supplier_id)
        fallback_params.append(min(limit, 300))
        with get_connection() as conn:
            fallback_rows = conn.execute(
                f"""
                SELECT
                    fp.id AS product_id,
                    fp.fournisseur_id AS supplier_id,
                    fp.reference,
                    fp.designation,
                    fp.marque,
                    fp.categorie,
                    fp.unite,
                    fp.prix_unitaire_ht,
                    fp.prix_net_ht,
                    fp.devise,
                    fp.specifications,
                    fp.details,
                    fp.source_file,
                    f.nom AS supplier_name,
                    pe.normalized_text,
                    0 AS usage_count,
                    'supplier_product' AS source_type
                FROM fournisseur_produits fp
                JOIN fournisseurs f ON f.id = fp.fournisseur_id
                LEFT JOIN product_embeddings pe
                    ON pe.product_id = fp.id
                   AND pe.embedding_model = 'normalized-text-only'
                WHERE {fallback_where}
                ORDER BY fp.created_at DESC
                LIMIT ?
                """,
                fallback_params,
            ).fetchall()
        candidates.extend(_rows_to_dicts(fallback_rows))

    return candidates


def search_produits_fournisseurs(
    q: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Hybrid search wrapper preserving the legacy product-row shape."""
    try:
        from .search.product_search import search_products

        results = search_products(
            q,
            limit=limit,
            supplier_only=True,
            include_historical_quotes=False,
        )
        rows: list[dict[str, Any]] = []
        for result in results:
            raw = dict(result.raw)
            raw.setdefault("id", result.product_id)
            raw.setdefault("fournisseur_id", result.supplier_id)
            raw.setdefault("fournisseur_nom", result.supplier_name)
            raw["search_score"] = result.score
            raw["match_reasons"] = result.match_reasons
            rows.append(raw)
        return rows
    except Exception:
        return _legacy_search_produits_fournisseurs(q, limit=limit)


def _legacy_search_produits_fournisseurs(
    q: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Previous SQL ILIKE fallback across supplier products."""
    like = f"%{q}%"
    sql = """
        SELECT fp.*, f.nom AS fournisseur_nom
        FROM fournisseur_produits fp
        JOIN fournisseurs f ON f.id = fp.fournisseur_id
        WHERE fp.designation ILIKE ?
           OR fp.reference   ILIKE ?
           OR fp.marque      ILIKE ?
           OR f.nom          ILIKE ?
        ORDER BY fp.designation ASC
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, [like, like, like, like, limit]).fetchall()
    return _rows_to_dicts(rows)


def search_devise_lignes(
    q: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Full-text search across historical quote lines, enriched with
    devis metadata."""
    like = f"%{q}%"
    sql = """
        SELECT dl.*, d.reference AS devis_reference,
               d.intitule AS devis_intitule, d.client AS devis_client,
               d.date_devis
        FROM devise_lignes dl
        JOIN devises d ON d.id = dl.devise_id
        WHERE dl.designation LIKE ?
           OR dl.marque      LIKE ?
           OR dl.chapitre    LIKE ?
        ORDER BY dl.designation ASC
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, [like, like, like, limit]).fetchall()
    return _rows_to_dicts(rows)


def prix_reference_pour_designation(designation: str) -> dict[str, Any]:
    """Return historical pricing stats (avg, min, max count) for a
    given product designation across all historical quotes."""
    like = f"%{designation}%"
    sql = """
        SELECT
            COUNT(*)               AS nb_occurrences,
            AVG(prix_unitaire_ht)  AS prix_moyen_ht,
            MIN(prix_unitaire_ht)  AS prix_min_ht,
            MAX(prix_unitaire_ht)  AS prix_max_ht
        FROM devise_lignes
        WHERE designation LIKE ?
          AND prix_unitaire_ht IS NOT NULL
          AND prix_unitaire_ht > 0
    """
    with get_connection() as conn:
        row = conn.execute(sql, [like]).fetchone()
    if row is None:
        return {"nb_occurrences": 0}
    return {
        "nb_occurrences": int(row[0]),
        "prix_moyen_ht": round(float(row[1]), 4) if row[1] else None,
        "prix_min_ht": round(float(row[2]), 4) if row[2] else None,
        "prix_max_ht": round(float(row[3]), 4) if row[3] else None,
    }


def fournisseurs_pour_produit(designation: str, limit: int = 10) -> list[dict[str, Any]]:
    """Find suppliers that carry a product matching the designation."""
    like = f"%{designation}%"
    sql = """
        SELECT f.id, f.nom, f.email, f.telephone, f.ville,
               fp.designation, fp.marque, fp.prix_net_ht, fp.unite,
               fp.reference
        FROM fournisseur_produits fp
        JOIN fournisseurs f ON f.id = fp.fournisseur_id
        WHERE fp.designation LIKE ?
           OR fp.marque LIKE ?
        ORDER BY fp.prix_net_ht ASC NULLS LAST
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, [like, like, limit]).fetchall()
    return _rows_to_dicts(rows)


# ---------------------------------------------------------------------------
# Intelligent search persistence
# ---------------------------------------------------------------------------


def get_product_for_search(product_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT
                fp.id AS product_id,
                fp.*,
                f.nom AS supplier_name
            FROM fournisseur_produits fp
            JOIN fournisseurs f ON f.id = fp.fournisseur_id
            WHERE fp.id = ?
            """,
            (product_id,),
        ).fetchone()
    return _row_to_dict(row)


def list_products_for_indexing(limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                fp.id AS product_id,
                fp.*,
                f.nom AS supplier_name
            FROM fournisseur_produits fp
            JOIN fournisseurs f ON f.id = fp.fournisseur_id
            ORDER BY fp.created_at DESC, fp.id ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
    return _rows_to_dicts(rows)


def upsert_product_embedding(
    *,
    product_id: str,
    embedding_model: str,
    normalized_text: str,
    source_text: str,
    embedding: list[float] | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    embedding_id = _new_id()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO product_embeddings
                (id, product_id, embedding_json, embedding_model, normalized_text,
                 source_text, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (product_id, embedding_model) DO UPDATE SET
                embedding_json = EXCLUDED.embedding_json,
                normalized_text = EXCLUDED.normalized_text,
                source_text = EXCLUDED.source_text,
                updated_at = EXCLUDED.updated_at
            RETURNING *
            """,
            (
                embedding_id,
                product_id,
                Json(embedding) if embedding is not None else None,
                embedding_model,
                normalized_text,
                source_text,
                now,
                now,
            ),
        ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def list_search_aliases(
    *,
    normalized_failed_query: str,
    user_id: str | None = None,
    session_id: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    sql = """
        SELECT *
        FROM search_aliases
        WHERE normalized_failed_query = ?
          AND (user_id IS NULL OR user_id = ?)
          AND (session_id IS NULL OR session_id = ?)
        ORDER BY hit_count DESC, updated_at DESC
        LIMIT ?
    """
    with get_connection() as conn:
        rows = conn.execute(sql, (normalized_failed_query, user_id, session_id, limit)).fetchall()
    return _rows_to_dicts(rows)


def upsert_search_alias(
    *,
    failed_query: str,
    successful_query: str,
    normalized_failed_query: str,
    normalized_successful_query: str,
    product_id: str | None = None,
    supplier_id: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    with get_connection() as conn:
        existing = conn.execute(
            """
            SELECT *
            FROM search_aliases
            WHERE COALESCE(user_id, '') = COALESCE(?, '')
              AND COALESCE(session_id, '') = COALESCE(?, '')
              AND normalized_failed_query = ?
              AND normalized_successful_query = ?
              AND COALESCE(product_id, '') = COALESCE(?, '')
              AND COALESCE(supplier_id, '') = COALESCE(?, '')
            LIMIT 1
            """,
            (
                user_id,
                session_id,
                normalized_failed_query,
                normalized_successful_query,
                product_id,
                supplier_id,
            ),
        ).fetchone()
        if existing is not None:
            alias_id = str(existing["id"])
            row = conn.execute(
                """
                UPDATE search_aliases
                SET hit_count = hit_count + 1,
                    failed_query = ?,
                    successful_query = ?,
                    updated_at = ?
                WHERE id = ?
                RETURNING *
                """,
                (failed_query, successful_query, now, alias_id),
            ).fetchone()
        else:
            alias_id = _new_id()
            row = conn.execute(
                """
                INSERT INTO search_aliases
                    (id, user_id, session_id, failed_query, successful_query,
                     normalized_failed_query, normalized_successful_query,
                     product_id, supplier_id, hit_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                RETURNING *
                """,
                (
                    alias_id,
                    user_id,
                    session_id,
                    failed_query,
                    successful_query,
                    normalized_failed_query,
                    normalized_successful_query,
                    product_id,
                    supplier_id,
                    now,
                    now,
                ),
            ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def create_chat_session(
    *,
    session_id: str | None = None,
    user_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    sid = session_id or _new_id()
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO chat_sessions (id, user_id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                user_id = COALESCE(chat_sessions.user_id, EXCLUDED.user_id),
                title = COALESCE(chat_sessions.title, EXCLUDED.title),
                updated_at = EXCLUDED.updated_at
            RETURNING *
            """,
            (sid, user_id, title, now, now),
        ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def add_chat_message(
    *,
    session_id: str,
    role: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    message_id = _new_id()
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO chat_messages (id, session_id, role, content, metadata, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (message_id, session_id, role, content, Json(metadata or {}) if metadata is not None else None, now),
        ).fetchone()
        conn.execute("UPDATE chat_sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        conn.commit()
    return _row_to_dict(row) or {}


def list_chat_messages(session_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM chat_messages
            WHERE session_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
    return list(reversed(_rows_to_dicts(rows)))


def create_cps_requirement(
    *,
    designation: str,
    normalized_designation: str,
    document_id: int | None = None,
    dossier_id: str | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    location: str | None = None,
    confidence: float | None = None,
    source_span_id: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    requirement_id = _new_id()
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO cps_requirements
                (id, document_id, dossier_id, designation, normalized_designation,
                 quantity, unit, location, confidence, source_span_id, metadata,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (
                requirement_id,
                document_id,
                dossier_id,
                designation,
                normalized_designation,
                quantity,
                unit,
                location,
                confidence,
                source_span_id,
                Json(metadata or {}) if metadata is not None else None,
                now,
                now,
            ),
        ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def update_project_requirement(
    project_id: int,
    requirement_id: str,
    *,
    reviewer_id: str,
    action: str,
    changes: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Apply a source-grounded requirement review for one project.

    Corrections are kept separate from the extracted source evidence through
    an append-only review event. A line item is updated only when its source
    row is unambiguous; otherwise the requirement remains review-only and no
    downstream value is silently changed.
    """
    _ensure_quality_schema()
    reviewer = str(reviewer_id or "").strip()
    normalized_action = str(action or "").strip().lower()
    if not reviewer:
        raise ValueError("reviewer_id is required")
    if normalized_action not in {"correct", "approve", "reject", "needs_correction"}:
        raise ValueError("Unsupported requirement review action")

    allowed_fields = {"designation", "quantity", "unit", "location"}
    provided = dict(changes or {})
    unknown = set(provided) - allowed_fields
    if unknown:
        raise ValueError(f"Unsupported requirement fields: {', '.join(sorted(unknown))}")

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT cr.*, d.project_id, d.document_id, f.original_filename
            FROM cps_requirements cr
            JOIN documents d ON d.document_id = cr.document_id
            JOIN files f ON f.file_id = d.file_id
            WHERE cr.id = ? AND d.project_id = ?
            """,
            (requirement_id, project_id),
        ).fetchone()
        if row is None:
            raise LookupError("Requirement not found for project")

        metadata = row["metadata"] or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (TypeError, ValueError, json.JSONDecodeError):
                metadata = {}
        metadata = dict(metadata) if isinstance(metadata, dict) else {}

        designation = provided.get("designation", row["designation"])
        designation = str(designation or "").strip()
        if not designation:
            raise ValueError("designation cannot be empty")
        quantity = provided.get("quantity", row["quantity"])
        if quantity is not None:
            try:
                quantity = decimal.Decimal(str(quantity))
            except (decimal.InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError("quantity must be numeric") from exc
            if quantity < 0:
                raise ValueError("quantity cannot be negative")
        unit = provided.get("unit", row["unit"])
        unit = str(unit).strip() if unit is not None and str(unit).strip() else None
        location = provided.get("location", row["location"])
        location = str(location).strip() if location is not None and str(location).strip() else None

        previous_values = {
            "designation": row["designation"],
            "quantity": row["quantity"],
            "unit": row["unit"],
            "location": row["location"],
            "metadata": metadata,
        }
        status = {
            "correct": "needs_correction",
            "needs_correction": "needs_correction",
            "approve": "approved",
            "reject": "rejected",
        }[normalized_action]
        reviewed_at = _utc_now()
        metadata.update(
            {
                "review_status": status,
                "reviewed_by": reviewer,
                "reviewed_at": reviewed_at,
            }
        )
        if reason and str(reason).strip():
            metadata["review_note"] = str(reason).strip()

        updated = conn.execute(
            """
            UPDATE cps_requirements
            SET designation = ?, normalized_designation = ?, quantity = ?, unit = ?,
                location = ?, metadata = ?, updated_at = ?
            WHERE id = ?
            RETURNING *
            """,
            (
                designation,
                normalize_search_text(designation),
                quantity,
                unit,
                location,
                Json(metadata),
                reviewed_at,
                requirement_id,
            ),
        ).fetchone()

        propagated_line_item_id: int | None = None
        line_previous: dict[str, Any] | None = None
        price_selection_reset = False
        line_metadata_id = metadata.get("line_item_id")
        line_row_no = metadata.get("row_no") or metadata.get("source_row")
        line_row = None
        if normalized_action != "reject":
            if line_metadata_id not in (None, ""):
                line_row = conn.execute(
                    "SELECT * FROM line_items WHERE line_item_id = ? AND document_id = ?",
                    (line_metadata_id, row["document_id"]),
                ).fetchone()
            elif line_row_no not in (None, ""):
                try:
                    line_row = conn.execute(
                        """
                        SELECT * FROM line_items
                        WHERE document_id = ? AND row_no = ?
                        ORDER BY line_item_id ASC LIMIT 1
                        """,
                        (row["document_id"], int(line_row_no)),
                    ).fetchone()
                except (TypeError, ValueError):
                    line_row = None

            if line_row is not None:
                propagated_line_item_id = int(line_row["line_item_id"])
                line_previous = {
                    "description_raw": line_row["description_raw"],
                    "quantity": line_row["quantity"],
                    "unit_code": line_row["unit_code"],
                    "selected_product_id": line_row["selected_product_id"],
                    "selected_supplier_id": line_row["selected_supplier_id"],
                }
                price_selection_reset = bool(
                    line_row["selected_product_id"]
                    and (
                        normalize_search_text(str(line_row["description_raw"] or ""))
                        != normalize_search_text(designation)
                        or normalize_search_text(str(line_row["unit_code"] or ""))
                        != normalize_search_text(str(unit or ""))
                    )
                )
                if price_selection_reset:
                    conn.execute(
                        """
                        UPDATE line_items
                        SET description_raw = ?, description_norm = ?, quantity = ?, unit_code = ?,
                            selected_product_id = NULL, selected_supplier_id = NULL,
                            price_source = NULL, price_provenance = NULL
                        WHERE line_item_id = ?
                        """,
                        (
                            designation,
                            normalize_text(designation),
                            quantity,
                            unit,
                            propagated_line_item_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE line_items
                        SET description_raw = ?, description_norm = ?, quantity = ?, unit_code = ?
                        WHERE line_item_id = ?
                        """,
                        (
                            designation,
                            normalize_text(designation),
                            quantity,
                            unit,
                            propagated_line_item_id,
                        ),
                    )
                conn.execute(
                    """
                    INSERT INTO line_item_review_events
                        (line_item_id, project_id, reviewer_id, action,
                         previous_values, new_values, reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        propagated_line_item_id,
                        project_id,
                        reviewer,
                        "requirement_propagation",
                        Json(make_jsonable(line_previous)),
                        Json(make_jsonable({"description_raw": designation, "quantity": quantity, "unit_code": unit, "price_selection_reset": price_selection_reset})),
                        reason,
                    ),
                )

        conn.execute(
            "DELETE FROM requirement_matches WHERE requirement_id = ?",
            (requirement_id,),
        )
        new_values = {
            "designation": designation,
            "quantity": quantity,
            "unit": unit,
            "location": location,
            "metadata": metadata,
        }
        conn.execute(
            """
            INSERT INTO requirement_review_events
                (requirement_id, project_id, reviewer_id, action,
                 previous_values, new_values, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                requirement_id,
                project_id,
                reviewer,
                normalized_action,
                Json(make_jsonable(previous_values)),
                Json(make_jsonable(new_values)),
                reason,
            ),
        )
        conn.commit()

    match_count = 0
    if metadata.get("matchable", True) is not False and normalized_action != "reject":
        from .search.product_search import match_requirement

        requirement_for_match = {
            "designation": designation,
            "quantity": quantity,
            "unit": unit,
        }
        for result_item in match_requirement(requirement_for_match, limit=5):
            create_requirement_match(
                requirement_id=requirement_id,
                product_id=result_item.product_id,
                supplier_id=result_item.supplier_id,
                line_item_id=result_item.line_item_id,
                score=result_item.score,
                match_type=result_item.source_type,
                explanation=", ".join(result_item.match_reasons),
                metadata=result_item.model_dump(),
            )
            match_count += 1

    result = _row_to_dict(updated) or {}
    result.update(
        {
            "project_id": int(project_id),
            "document_id": int(row["document_id"]),
            "document_filename": row["original_filename"],
            "review_status": status,
            "match_count": match_count,
            "propagated_line_item_id": propagated_line_item_id,
            "estimate_refresh_required": propagated_line_item_id is not None,
            "price_selection_reset": price_selection_reset,
        }
    )
    return result


def create_requirement_match(
    *,
    requirement_id: str,
    score: float,
    match_type: str,
    product_id: str | None = None,
    supplier_id: str | None = None,
    line_item_id: int | None = None,
    explanation: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    match_id = _new_id()
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO requirement_matches
                (id, requirement_id, product_id, supplier_id, line_item_id,
                 score, match_type, explanation, metadata, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (
                match_id,
                requirement_id,
                product_id,
                supplier_id,
                line_item_id,
                score,
                match_type,
                explanation,
                Json(metadata or {}) if metadata is not None else None,
                now,
            ),
        ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def create_extracted_spec(
    *,
    entity_type: str,
    entity_id: Any,
    spec_type: str,
    validation_status: str,
    attribute_id: int | None = None,
    value_text: str | None = None,
    unit_code: str | None = None,
    raw_match: str | None = None,
    normalized_value: Any = None,
    confidence: float | None = None,
    source_document: str | None = None,
    source_page: int | None = None,
    source_row: int | None = None,
    source_span_id: int | None = None,
    rejection_reason: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec_id = _new_id()
    now = _utc_now()
    normalized_text = None if normalized_value is None else str(normalized_value)
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO extracted_specs
                (id, entity_type, entity_id, attribute_id, spec_type, value_text,
                 unit_code, raw_match, normalized_value, confidence, source_document,
                 source_page, source_row, source_span_id, validation_status,
                 rejection_reason, metadata, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (
                spec_id,
                entity_type,
                str(entity_id),
                attribute_id,
                spec_type,
                value_text,
                unit_code,
                raw_match,
                normalized_text,
                confidence,
                source_document,
                source_page,
                source_row,
                source_span_id,
                validation_status,
                rejection_reason,
                Json(metadata or {}) if metadata is not None else None,
                now,
            ),
        ).fetchone()
        conn.commit()
    return _row_to_dict(row) or {}


def count_extracted_specs(
    *,
    validation_status: str | None = None,
    entity_type: str | None = None,
    entity_id: Any | None = None,
) -> int:
    sql = "SELECT COUNT(*) FROM extracted_specs WHERE 1=1"
    params: list[Any] = []
    if validation_status:
        sql += " AND validation_status = ?"
        params.append(validation_status)
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    if entity_id is not None:
        sql += " AND entity_id = ?"
        params.append(str(entity_id))
    with get_connection() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row[0] if row else 0)


def count_extracted_specs_for_document(
    document_id: int,
    *,
    statuses: list[str] | None = None,
) -> int:
    params: list[Any] = [document_id]
    status_sql = ""
    if statuses:
        placeholders = ", ".join("?" for _ in statuses)
        status_sql = f" AND es.validation_status IN ({placeholders})"
        params.extend(statuses)
    with get_connection() as conn:
        row = conn.execute(
            f"""
            SELECT COUNT(*)
            FROM extracted_specs es
            JOIN line_items li
              ON es.entity_type = 'line_item'
             AND es.entity_id = li.line_item_id::TEXT
            WHERE li.document_id = ?
            {status_sql}
            """,
            params,
        ).fetchone()
    return int(row[0] if row else 0)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _hash_file(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_file(file_path: Path) -> str:
    return _hash_file(file_path)


def hash_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _count_pages_and_sheets(file_path: Path) -> tuple[int | None, int | None]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            return len(PdfReader(str(file_path), strict=False).pages), None
        except Exception:
            return None, None
    if suffix in {".xlsx", ".xlsm"}:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            count = len(wb.sheetnames)
            wb.close()
            return None, count
        except Exception:
            return None, None
    return None, None


def _safe_date(value: Any) -> str | None:
    text = _clean_str(value)
    if not text:
        return None
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", text)
    if iso:
        year_i, month_i, day_i = (int(part) for part in iso.groups())
        if 1900 <= year_i <= 2100 and 1 <= month_i <= 12 and 1 <= day_i <= 31:
            return text
        return None
    european = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$", text)
    if european:
        day, month, year = european.groups()
        if len(year) == 2:
            year = f"20{year}"
        year_i, month_i, day_i = int(year), int(month), int(day)
        if 1900 <= year_i <= 2100 and 1 <= month_i <= 12 and 1 <= day_i <= 31:
            return f"{year_i:04d}-{month_i:02d}-{day_i:02d}"
        return None
    return None


def _infer_document_type(raw_devis: dict[str, Any], lignes: list[dict[str, Any]]) -> str:
    # A source filename supplied by the corpus/importer is stronger evidence
    # than generic words inside the document body. RC/CCTP/CPS files often
    # mention reports, products or equipment and were previously classified as
    # ``study_report``/``product_sheet`` before the dossier marker was checked.
    filename_marker_text = _document_search_text(
        normalize_text(str(raw_devis.get("source_file") or ""))
    )
    for marker in ("dpgf", "bpu", "cctp", "cps", "rc"):
        if _contains_document_marker(filename_marker_text, marker):
            return marker

    joined = normalize_text(
        " ".join(
            str(value or "")
            for value in [
                raw_devis.get("intitule"),
                raw_devis.get("reference"),
                raw_devis.get("notes"),
                raw_devis.get("raw_text_excerpt"),
                raw_devis.get("source_file") or raw_devis.get("file"),
                *(line.get("chapitre") for line in lignes[:5]),
            ]
        )
    )
    if (
        "fiche technique" in joined
        or "fiche tech" in joined
        or "product sheet" in joined
        or joined.startswith("ft ")
        or " ft " in joined
        or "brochure" in joined
        or "poteau" in joined
        or "extincteur" in joined
        or "coffret" in joined
        or "bac a sable" in joined
        or "pelle" in joined
        or "co2" in joined
        or "ria" in joined
    ):
        return "product_sheet"
    if "selection" in joined or "sélection" in joined or "study" in joined or "rapport" in joined or "performance" in joined:
        return "study_report"
    # Prefer the dossier's canonical type over the generic BOQ bucket.  Keep
    # generic BOQ for files that do not identify themselves as DPGF/BPU.
    marker_text = _document_search_text(joined)
    if _contains_document_marker(marker_text, "dpgf"):
        return "dpgf"
    if (
        _contains_document_marker(marker_text, "bpu")
        or "bordereau de prix" in marker_text
        or "bordereau des prix" in marker_text
        or "brd des prix" in marker_text
        or "brd prix" in marker_text
    ):
        return "bpu"
    if _contains_document_marker(marker_text, "cctp"):
        return "cctp"
    if _contains_document_marker(marker_text, "cps"):
        return "cps"
    if _contains_document_marker(marker_text, "rc"):
        return "rc"
    if "boq" in marker_text or "quantitatif" in marker_text:
        return "boq"
    if "catalog" in joined or "catalogue" in joined:
        return "catalog"
    if lignes:
        return "quote"
    return "unknown"


def _contains_document_marker(value: str, marker: str) -> bool:
    """Match dossier acronyms and their common long-form filenames safely."""
    if re.search(rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])", value) is not None:
        return True
    if marker == "bpu" and re.search(r"(?<![a-z0-9])bpde?(?![a-z0-9])", value) is not None:
        return True
    if marker == "rc":
        return re.search(
            r"\breglement(?:ation)?(?:\s+de|\s+des)?\s+consultation\b",
            value,
        ) is not None
    return False


def _document_search_text(value: str) -> str:
    """Make common filename separators behave like word boundaries."""
    return re.sub(r"[_./-]+", " ", value)


def _canonical_dossier_type(document_type: Any, filename: Any = None) -> str:
    """Return the canonical dossier type used by project-level automation."""
    raw_type = normalize_text(str(document_type or ""))
    filename_text = normalize_text(str(filename or ""))
    haystack = _document_search_text(f"{filename_text} {raw_type}".strip())
    if _contains_document_marker(haystack, "dpgf"):
        return "DPGF"
    if (
        _contains_document_marker(haystack, "bpu")
        or "bordereau de prix" in haystack
        or "bordereau des prix" in haystack
        or "brd des prix" in haystack
        or "brd prix" in haystack
    ):
        return "BPU"
    if _contains_document_marker(haystack, "cctp"):
        return "CCTP"
    if _contains_document_marker(haystack, "ccap"):
        return "CCAP"
    if _contains_document_marker(haystack, "cps"):
        return "CPS"
    if _contains_document_marker(haystack, "rc"):
        return "RC"
    return raw_type.upper()


def _infer_currency(raw_devis: dict[str, Any], lignes: list[dict[str, Any]]) -> str | None:
    haystack = normalize_text(
        " ".join(
            [
                str(raw_devis.get("notes") or ""),
                str(raw_devis.get("devise") or ""),
                str(raw_devis.get("currency") or ""),
                " ".join(str(line.get("devise") or "") for line in lignes[:10]),
                " ".join(str(line.get("currency") or "") for line in lignes[:10]),
            ]
        )
    )
    if "mad" in haystack or "dh" in haystack or "dirham" in haystack:
        return "MAD"
    if "eur" in haystack or "euro" in haystack:
        return "EUR"
    return _clean_str(raw_devis.get("currency_code") or raw_devis.get("currency"))


def _create_document_attributes(document_id: int, raw_devis: dict[str, Any]) -> None:
    mappings = {
        "statut": ("commercial", "status"),
        "lot": ("project", "lot"),
        "localisation": ("project", "location"),
        "payment_terms": ("commercial", "payment_terms"),
        "delivery_terms": ("commercial", "delivery_terms"),
        "incoterms": ("commercial", "incoterms"),
        "supplier_contact_person": ("supplier", "contact_person"),
        "supplier_role_title": ("supplier", "contact_role"),
        "supplier_email": ("supplier", "email"),
        "supplier_phone": ("supplier", "phone"),
        "supplier_fax": ("supplier", "fax"),
        "supplier_website": ("supplier", "website"),
        "supplier_detection_note": ("supplier", "detection_note"),
        "supplier_contact_note": ("supplier", "contact_note"),
        "extraction_method": ("ingestion", "extraction_method"),
        "parse_warnings": ("ingestion", "parse_warnings"),
    }
    for raw_name, (group, name) in mappings.items():
        value = _clean_str(raw_devis.get(raw_name))
        if value:
            _create_attribute(
                entity_type="document",
                entity_id=document_id,
                attribute_group=group,
                attribute_name=name,
                attribute_name_raw=raw_name,
                value_text=value,
            )


def _create_sections(
    document_id: int,
    lignes: list[dict[str, Any]],
) -> dict[tuple[str | None, str | None], int]:
    section_map: dict[tuple[str | None, str | None], int] = {}
    sort_order = 1
    with get_connection() as conn:
        for line in lignes:
            chapter = _clean_str(line.get("chapitre") or line.get("category"))
            subchapter = _clean_str(line.get("sous_chapitre"))
            parent_id = None

            if chapter and (chapter, None) not in section_map:
                row = conn.execute(
                    """
                    INSERT INTO document_sections
                        (document_id, section_name, sort_order)
                    VALUES (?, ?, ?)
                    RETURNING section_id
                    """,
                    (document_id, chapter, sort_order),
                ).fetchone()
                parent_id = int(row["section_id"])
                section_map[(chapter, None)] = parent_id
                sort_order += 1
            elif chapter:
                parent_id = section_map[(chapter, None)]

            if subchapter and (chapter, subchapter) not in section_map:
                row = conn.execute(
                    """
                    INSERT INTO document_sections
                        (document_id, parent_section_id, section_name, sort_order)
                    VALUES (?, ?, ?, ?)
                    RETURNING section_id
                    """,
                    (document_id, parent_id, subchapter, sort_order),
                ).fetchone()
                section_map[(chapter, subchapter)] = int(row["section_id"])
                sort_order += 1
        conn.commit()
    return section_map


def _create_line_items(
    file_id: int,
    document_id: int,
    section_map: dict[tuple[str | None, str | None], int],
    lignes: list[dict[str, Any]],
) -> int:
    count = 0
    for idx, line in enumerate(lignes, start=1):
        classification = classify_line_item(line)
        if not classification.accepted:
            candidate = dict(classification.line)
            if not is_reviewable_product_line(candidate):
                _stage_rejected_line(
                    file_id=file_id,
                    document_id=document_id,
                    source_file=str(document_id),
                    raw_line=line,
                    row_no=idx,
                    reasons=classification.reasons,
                    confidence=float(classification.confidence),
                )
                continue
            classification = classify_line_item(candidate, threshold=decimal.Decimal("0.50"))
        line, issues = normalize_line_for_commit(classification.line)
        fatal = _fatal_line_issues(issues, line)
        if fatal:
            _stage_rejected_line(
                file_id=file_id,
                document_id=document_id,
                source_file=str(document_id),
                raw_line=line,
                row_no=idx,
                reasons=fatal,
                confidence=float(classification.confidence),
            )
            continue
        brand_name = _clean_str(line.get("marque") or line.get("brand"))
        if brand_name:
            upsert_brand(brand_name)
        designation = _clip_text(line.get("designation"), 1400)
        if not designation:
            continue
        chapter = _clean_str(line.get("chapitre") or line.get("category"))
        subchapter = _clean_str(line.get("sous_chapitre"))
        section_id = section_map.get((chapter, subchapter)) or section_map.get((chapter, None))
        qte = _safe_float(line.get("quantite"))
        pu = _safe_float(line.get("prix_unitaire_ht"))
        total = _safe_float(line.get("montant_ht"))
        raw_extracted_total = _safe_float(line.get("raw_extracted_total"))
        has_math_error = bool(line.get("math_mismatch_note"))
        price_issues = [
            issue for issue in issues
            if issue.startswith(("BAD_PRICE", "BAD_TOTAL")) or issue.startswith("MATH_MISMATCH")
        ]
        name_issues = [
            *classification.reasons,
            *(issue for issue in issues if issue.startswith(("SHORT_NAME", "BAD_NAME_CHARACTERS"))),
        ]

        with get_connection() as conn:
            row = conn.execute(
                """
                INSERT INTO line_items
                    (document_id, section_id, line_type, item_ref,
                     manufacturer, brand, series_name, model_name,
                     description_raw, description_norm, unit_code,
                     quantity, unit_price_ht, line_total_ht, vat_rate,
                     page_no, row_no, is_optional, is_variant,
                     has_math_error, has_price_anomaly, raw_extracted_total,
                     price_flag, price_note, math_note, name_flag, name_note,
                     parent_line_item_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                RETURNING line_item_id
                """,
                (
                    document_id,
                    section_id,
                    _infer_line_type(line),
                    _clean_str(line.get("numero_ligne") or line.get("item_ref") or line.get("ref_fournisseur")),
                    _clean_str(line.get("manufacturer")),
                    _clean_str(line.get("marque") or line.get("brand")),
                    _clean_str(line.get("series_name")),
                    _clean_str(line.get("model_name")),
                    designation,
                    normalize_text(designation)[:1000],
                    _clean_str(line.get("unite") or line.get("unit_code") or line.get("unit")),
                    qte,
                    pu,
                    total,
                    _safe_float(line.get("vat_rate") or line.get("tva_pct")),
                    _safe_int(line.get("page_no")),
                    _safe_int(line.get("row_no")) or idx,
                    _is_optional_line(line),
                    bool(line.get("is_variant") or False),
                    has_math_error,
                    bool(price_issues),
                    raw_extracted_total,
                    "NEEDS_REVIEW" if price_issues else None,
                    "; ".join(price_issues) if price_issues else None,
                    line.get("math_mismatch_note"),
                    "NEEDS_REVIEW" if name_issues else None,
                    "; ".join(name_issues) if name_issues else None,
                    _safe_int(line.get("parent_line_item_id")),
                ),
            ).fetchone()
            conn.commit()

        line_item_id = int(row["line_item_id"])
        source_span_id = _create_source_span(
            entity_type="line_item",
            entity_id=line_item_id,
            file_id=file_id,
            page_no=_safe_int(line.get("page_no")),
            sheet_name=_clean_str(line.get("sheet_name")),
            cell_range=_clean_str(line.get("cell_range")),
            text_snippet=designation,
        )
        attrs = _merge_attribute_lists(
            _normalize_attribute_list(line.get("attributes") or line.get("specs")),
            _normalize_attribute_list(extract_inline_attributes(designation)),
        )
        for attr in attrs:
            validated = validate_attribute_spec(
                attr,
                context_text=designation,
                source_document=str(line.get("source_file") or line.get("file") or ""),
                source_page=_safe_int(line.get("page_no")),
                source_row=_safe_int(line.get("row_no")) or idx,
                source_span_id=source_span_id,
            )
            attribute_id: int | None = None
            if validated.validation_status == "valid":
                trusted_attr = attribute_from_validated(validated)
                attribute_id = _create_attribute(entity_type="line_item", entity_id=line_item_id, **trusted_attr)
            create_extracted_spec(
                entity_type="line_item",
                entity_id=line_item_id,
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
        count += 1
    return count


def _create_attribute(
    *,
    entity_type: str,
    entity_id: int,
    attribute_name: str,
    attribute_group: str | None = None,
    attribute_name_raw: str | None = None,
    value_text: str | None = None,
    value_number: float | None = None,
    value_boolean: bool | None = None,
    value_date: str | None = None,
    unit_code: str | None = None,
    value_json: Any = None,
    source_page: int | None = None,
    source_excerpt: str | None = None,
) -> int:
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO attributes
                (entity_type, entity_id, attribute_group, attribute_name,
                 attribute_name_raw, value_text, value_number, value_boolean,
                 value_date, unit_code, value_json, source_page, source_excerpt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING attribute_id
            """,
            (
                entity_type,
                entity_id,
                attribute_group,
                attribute_name,
                attribute_name_raw,
                value_text,
                value_number,
                value_boolean,
                _safe_date(value_date),
                unit_code,
                Json(value_json) if value_json is not None else None,
                source_page,
                source_excerpt,
            ),
        ).fetchone()
        conn.commit()
    return int(row["attribute_id"])


def _create_source_span(
    *,
    entity_type: str,
    entity_id: int,
    file_id: int,
    page_no: int | None = None,
    sheet_name: str | None = None,
    cell_range: str | None = None,
    text_snippet: str | None = None,
    bbox_json: Any = None,
) -> int:
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO source_spans
                (entity_type, entity_id, file_id, page_no, sheet_name,
                 cell_range, text_snippet, bbox_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING span_id
            """,
            (
                entity_type,
                entity_id,
                file_id,
                page_no,
                sheet_name,
                cell_range,
                text_snippet,
                Json(bbox_json) if bbox_json is not None else None,
            ),
        ).fetchone()
        conn.commit()
    return int(row["span_id"])


def _infer_line_type(line: dict[str, Any]) -> str:
    explicit = _clean_str(line.get("line_type"))
    if explicit:
        return explicit
    norm = normalize_text(str(line.get("designation") or ""))
    if norm.startswith(("total", "sous total", "sous-total")):
        return "subtotal"
    if line.get("montant_ht") is None and line.get("prix_unitaire_ht") is None and line.get("quantite") is None:
        unit = _clean_str(line.get("unite") or line.get("unit_code") or line.get("unit"))
        context = normalize_text(
            " ".join(
                str(value or "")
                for value in (
                    line.get("file"),
                    line.get("source_file"),
                    line.get("doc_type"),
                    line.get("category"),
                )
            )
        )
        if unit and len(norm) >= 8 and any(
            marker in context
            for marker in ("dpgf", "bpu", "bpde", "boq", "bordereau", "quantitatif")
        ):
            # A pricing schedule row can be a valid product/work line even
            # when take-off and prices are blank. Preserve it for estimation
            # review; the estimator will report missing quantity/price.
            return "product"
        return "note"
    return "product"


def _check_math_error(qte: float | None, pu: float | None, total: float | None) -> bool:
    if qte is None or pu is None or total is None:
        return False
    expected = round(qte * pu, 2)
    # Allow 1 cent difference for rounding
    return abs(expected - total) > 0.02


def upsert_brand(brand_name: str) -> int:
    norm = normalize_text(brand_name)
    if not norm:
        return 0
    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO brands (name, norm_name)
            VALUES (?, ?)
            ON CONFLICT (norm_name) DO UPDATE SET
                name = EXCLUDED.name
            RETURNING brand_id
            """,
            (brand_name, norm),
        ).fetchone()
        conn.commit()
    return int(row["brand_id"])


def check_price_anomalies(document_id: int) -> int:
    """Flag items in a document that are more than 10x the historical median for the same normalized item."""
    count = 0
    with get_connection() as conn:
        items = conn.execute(
            """
            SELECT line_item_id, description_norm, unit_price_ht
            FROM line_items
            WHERE document_id = ? AND unit_price_ht > 0
            """,
            (document_id,),
        ).fetchall()

        for item in items:
            li_id = item["line_item_id"]
            desc = item["description_norm"]
            price = item["unit_price_ht"]

            stats = conn.execute(
                """
                SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY unit_price_ht) AS median_price
                FROM line_items
                WHERE description_norm = ? 
                  AND document_id != ? 
                  AND unit_price_ht > 0
                """,
                (desc, document_id),
            ).fetchone()

            if stats and stats["median_price"]:
                median = decimal.Decimal(str(stats["median_price"]))
                price_dec = decimal.Decimal(str(price))
                if price_dec > (median * decimal.Decimal("10")):
                    conn.execute(
                        """
                        UPDATE line_items
                        SET has_price_anomaly = TRUE,
                            price_flag = 'NEEDS_REVIEW',
                            price_note = 'Unit price is more than 10x historical median for this normalized product.'
                        WHERE line_item_id = ?
                        """,
                        (li_id,),
                    )
                    count += 1
        conn.commit()
    return count


def _is_optional_line(line: dict[str, Any]) -> bool:
    if line.get("is_optional") is not None:
        return bool(line.get("is_optional"))
    norm = normalize_text(" ".join(str(line.get(key) or "") for key in ("numero_ligne", "designation")))
    return norm.startswith("opt") or " option" in f" {norm} "


def _normalize_attribute_list(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, dict):
        value = _specs_to_attributes(value)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return []
    if not isinstance(value, list):
        return []

    attrs: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        name = _clean_str(item.get("attribute_name") or item.get("name"))
        if not name:
            continue
        number = _safe_float(item.get("value_number"))
        attrs.append(
            {
                "attribute_group": _clean_str(item.get("attribute_group") or item.get("group")),
                "attribute_name": normalize_text(name).replace(" ", "_"),
                "attribute_name_raw": _clean_str(item.get("attribute_name_raw") or item.get("raw_name") or name),
                "value_text": _clean_str(item.get("value_text") or item.get("text") or item.get("value")),
                "value_number": number,
                "value_boolean": item.get("value_boolean"),
                "value_date": item.get("value_date"),
                "unit_code": _clean_str(item.get("unit_code") or item.get("unit")),
                "value_json": item.get("value_json"),
                "source_page": _safe_int(item.get("source_page")),
                "source_excerpt": _clean_str(item.get("source_excerpt") or item.get("raw_match")),
            }
        )
    return attrs


def _merge_attribute_lists(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str | None, str | None]] = set()
    for group in groups:
        for attr in group:
            key = (
                _clean_str(attr.get("attribute_name")),
                _clean_str(attr.get("value_text")),
                _clean_str(attr.get("unit_code")),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(attr)
    return merged


def _specs_to_attributes(specs: Any) -> list[dict[str, Any]]:
    if isinstance(specs, str):
        try:
            specs = json.loads(specs)
        except Exception:
            return []
    if not isinstance(specs, dict):
        return []
    return [
        {
            "attribute_group": "technical",
            "attribute_name": normalize_text(str(key)).replace(" ", "_"),
            "attribute_name_raw": str(key),
            "value_text": str(value),
        }
        for key, value in specs.items()
        if value is not None and str(value).strip()
    ]


def _safe_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _clean_str(value: Any) -> str | None:
    return sanitize_text(value)


def _clip_text(value: Any, limit: int) -> str | None:
    text = sanitize_text(value)
    if text is None or len(text) <= limit:
        return text
    return text[: max(0, limit - 4)].rstrip() + " ..."


def _safe_float(value: Any) -> float | None:
    parsed = parse_numeric_value(value, allow_zero=True)
    return float(parsed.value) if parsed.value is not None else None
