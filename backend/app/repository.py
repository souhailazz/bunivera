from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .db import get_connection

UNSET = object()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def create_dossier(dossier_id: str, storage_relpath: str) -> dict[str, Any]:
    created_at = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO dossiers(id, created_at, storage_relpath) VALUES (?, ?, ?)",
            (dossier_id, created_at, storage_relpath),
        )
        conn.commit()
    return {
        "id": dossier_id,
        "created_at": created_at,
        "storage_relpath": storage_relpath,
    }


def replace_dossier_files(dossier_id: str, files: list[dict[str, Any]]) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM dossier_files WHERE dossier_id = ?", (dossier_id,))
        conn.executemany(
            (
                "INSERT INTO dossier_files(id, dossier_id, file_name, relative_path, size_bytes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)"
            ),
            [
                (
                    file_info["id"],
                    dossier_id,
                    file_info["file_name"],
                    file_info["relative_path"],
                    int(file_info["size_bytes"]),
                    file_info["created_at"],
                )
                for file_info in files
            ],
        )
        conn.commit()


def get_dossier(dossier_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM dossiers WHERE id = ?", (dossier_id,)).fetchone()
    return _row_to_dict(row)


def list_dossiers(limit: int = 20) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM dossiers ORDER BY created_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def list_dossiers_with_archived(limit: int = 20, include_archived: bool = True) -> list[dict[str, Any]]:
    with get_connection() as conn:
        if include_archived:
            rows = conn.execute(
                "SELECT * FROM dossiers ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM dossiers WHERE is_archived = 0 ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def get_dossiers_by_ids(dossier_ids: list[str]) -> list[dict[str, Any]]:
    if not dossier_ids:
        return []
    placeholders = ", ".join("?" for _ in dossier_ids)
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM dossiers WHERE id IN ({placeholders})",
            tuple(dossier_ids),
        ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def update_dossier_metadata(
    dossier_id: str,
    *,
    title_override: Any = UNSET,
    is_favorite: Any = UNSET,
    is_archived: Any = UNSET,
) -> dict[str, Any] | None:
    assignments: list[str] = []
    values: list[Any] = []

    if title_override is not UNSET:
        cleaned = str(title_override).strip() if title_override is not None else ""
        assignments.append("title_override = ?")
        values.append(cleaned or None)
    if is_favorite is not UNSET:
        assignments.append("is_favorite = ?")
        values.append(1 if bool(is_favorite) else 0)
    if is_archived is not UNSET:
        assignments.append("is_archived = ?")
        values.append(1 if bool(is_archived) else 0)

    if not assignments:
        return get_dossier(dossier_id)

    values.append(dossier_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE dossiers SET {', '.join(assignments)} WHERE id = ?",
            tuple(values),
        )
        conn.commit()
    return get_dossier(dossier_id)


def bulk_update_dossiers(
    dossier_ids: list[str],
    *,
    title_override: Any = UNSET,
    is_favorite: Any = UNSET,
    is_archived: Any = UNSET,
) -> int:
    if not dossier_ids:
        return 0

    assignments: list[str] = []
    values: list[Any] = []

    if title_override is not UNSET:
        cleaned = str(title_override).strip() if title_override is not None else ""
        assignments.append("title_override = ?")
        values.append(cleaned or None)
    if is_favorite is not UNSET:
        assignments.append("is_favorite = ?")
        values.append(1 if bool(is_favorite) else 0)
    if is_archived is not UNSET:
        assignments.append("is_archived = ?")
        values.append(1 if bool(is_archived) else 0)

    if not assignments:
        return 0

    placeholders = ", ".join("?" for _ in dossier_ids)
    values.extend(dossier_ids)
    with get_connection() as conn:
        cursor = conn.execute(
            f"UPDATE dossiers SET {', '.join(assignments)} WHERE id IN ({placeholders})",
            tuple(values),
        )
        conn.commit()
        return int(cursor.rowcount or 0)


def delete_dossiers(dossier_ids: list[str]) -> int:
    if not dossier_ids:
        return 0
    placeholders = ", ".join("?" for _ in dossier_ids)
    with get_connection() as conn:
        cursor = conn.execute(
            f"DELETE FROM dossiers WHERE id IN ({placeholders})",
            tuple(dossier_ids),
        )
        conn.commit()
        return int(cursor.rowcount or 0)


def list_dossier_files(dossier_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM dossier_files WHERE dossier_id = ? ORDER BY file_name ASC",
            (dossier_id,),
        ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def create_job(job_id: str, dossier_id: str, job_type: str, payload: dict[str, Any], arq_job_id: str | None = None) -> dict[str, Any]:
    timestamp = utc_now_iso()
    payload_json = json.dumps(payload, ensure_ascii=True)
    with get_connection() as conn:
        conn.execute(
            (
                "INSERT INTO jobs(id, dossier_id, job_type, status, payload_json, result_json, error_text, arq_job_id, "
                "created_at, updated_at, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, NULL, NULL)"
            ),
            (job_id, dossier_id, job_type, "queued", payload_json, arq_job_id, timestamp, timestamp),
        )
        conn.commit()
    return get_job(job_id) or {}


def get_job(job_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_dict(row)


def list_jobs(dossier_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        if dossier_id:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE dossier_id = ? ORDER BY updated_at DESC LIMIT ?",
                (dossier_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def set_job_running(job_id: str) -> None:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, started_at = ?, updated_at = ?, error_text = NULL WHERE id = ?",
            ("running", now, now, job_id),
        )
        conn.commit()


def set_job_success(job_id: str, result: dict[str, Any]) -> None:
    now = utc_now_iso()
    result_json = json.dumps(result, ensure_ascii=True, default=str)
    with get_connection() as conn:
        conn.execute(
            (
                "UPDATE jobs SET status = ?, result_json = ?, error_text = NULL, finished_at = ?, updated_at = ? "
                "WHERE id = ?"
            ),
            ("succeeded", result_json, now, now, job_id),
        )
        conn.commit()


def set_job_failed(job_id: str, error_text: str) -> None:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            (
                "UPDATE jobs SET status = ?, error_text = ?, finished_at = ?, updated_at = ? "
                "WHERE id = ?"
            ),
            ("failed", error_text.strip()[:8000], now, now, job_id),
        )
        conn.commit()


def create_artifact(
    artifact_id: str,
    job_id: str,
    dossier_id: str,
    kind: str,
    file_name: str,
    mime_type: str,
    relative_path: str,
    size_bytes: int,
) -> dict[str, Any]:
    created_at = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            (
                "INSERT INTO artifacts(id, job_id, dossier_id, kind, file_name, mime_type, relative_path, size_bytes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                artifact_id,
                job_id,
                dossier_id,
                kind,
                file_name,
                mime_type,
                relative_path,
                int(size_bytes),
                created_at,
            ),
        )
        conn.commit()
    return get_artifact(artifact_id) or {}


def get_artifact(artifact_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    return _row_to_dict(row)


def list_job_artifacts(job_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM artifacts WHERE job_id = ? ORDER BY created_at ASC",
            (job_id,),
        ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]
