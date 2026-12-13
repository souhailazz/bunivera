from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .config import settings


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.database_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    settings.storage_root.mkdir(parents=True, exist_ok=True)
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)

    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS dossiers (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                storage_relpath TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dossier_files (
                id TEXT PRIMARY KEY,
                dossier_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(dossier_id) REFERENCES dossiers(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                dossier_id TEXT NOT NULL,
                job_type TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                result_json TEXT,
                error_text TEXT,
                arq_job_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                FOREIGN KEY(dossier_id) REFERENCES dossiers(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                dossier_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                file_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE,
                FOREIGN KEY(dossier_id) REFERENCES dossiers(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_dossier_files_dossier_id ON dossier_files(dossier_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_dossier_id ON jobs(dossier_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            CREATE INDEX IF NOT EXISTS idx_artifacts_job_id ON artifacts(job_id);
            """
        )

        dossier_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(dossiers)").fetchall()
        }
        if "title_override" not in dossier_columns:
            conn.execute("ALTER TABLE dossiers ADD COLUMN title_override TEXT")
        if "is_favorite" not in dossier_columns:
            conn.execute("ALTER TABLE dossiers ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
        if "is_archived" not in dossier_columns:
            conn.execute("ALTER TABLE dossiers ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")

        conn.commit()
