from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import psycopg

from .config import settings
from psycopg_pool import ConnectionPool


def _translate_placeholders(sql: str) -> str:
    """Keep the existing sqlite-style repository code working on Postgres."""
    return sql.replace("?", "%s")


def _split_script(script: str) -> list[str]:
    return [statement.strip() for statement in script.split(";") if statement.strip()]


def _column_name(column: Any) -> str:
    name = getattr(column, "name", None)
    if name is not None:
        return str(name)
    return str(column[0])


@dataclass(frozen=True)
class CompatRow:
    values: tuple[Any, ...]
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "_index", {name: idx for idx, name in enumerate(self.columns)})

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self.values[key]
        return self.values[self._index[key]]

    def get(self, key: str, default: Any = None) -> Any:
        idx = self._index.get(key)
        if idx is None:
            return default
        return self.values[idx]

    def keys(self) -> tuple[str, ...]:
        return self.columns


class CompatCursor:
    def __init__(self, cursor: psycopg.Cursor[Any]) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self) -> CompatRow | None:
        row = self._cursor.fetchone()
        if row is None:
            return None
        return self._wrap_row(tuple(row))

    def fetchall(self) -> list[CompatRow]:
        return [self._wrap_row(tuple(row)) for row in self._cursor.fetchall()]

    def _wrap_row(self, row: tuple[Any, ...]) -> CompatRow:
        columns = tuple(_column_name(column) for column in (self._cursor.description or ()))
        return CompatRow(row, columns)


class DatabaseConnection:
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> CompatCursor:
        cursor = self._conn.cursor()
        cursor.execute(_translate_placeholders(sql), params)
        return CompatCursor(cursor)

    def executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]) -> CompatCursor:
        cursor = self._conn.cursor()
        cursor.executemany(_translate_placeholders(sql), params_seq)
        return CompatCursor(cursor)

    def executescript(self, script: str) -> None:
        for statement in _split_script(script):
            self.execute(statement)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


_pool: ConnectionPool | None = None

def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(conninfo=settings.database_url, min_size=2, max_size=20)
    return _pool

def get_connection():
    """Return a DatabaseConnection context manager directly from the pool."""
    return _PooledConnectionCtx()


class _PooledConnectionCtx:
    """Manually acquires/returns a pool connection — avoids @contextmanager, Python 3.13 safe."""

    def __enter__(self) -> DatabaseConnection:
        self._raw_conn = get_pool().getconn()
        self._wrapped = DatabaseConnection(self._raw_conn)
        return self._wrapped

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is not None:
                try:
                    self._raw_conn.rollback()
                except Exception:
                    pass
            else:
                try:
                    self._raw_conn.commit()
                except Exception:
                    pass
        finally:
            get_pool().putconn(self._raw_conn)
        return False


def _column_exists(conn: DatabaseConnection, table_name: str, column_name: str) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = ?
          AND column_name = ?
        """,
        (table_name, column_name),
    ).fetchone()
    return row is not None


def init_db() -> None:
    settings.storage_root.mkdir(parents=True, exist_ok=True)

    with get_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(482219904213)")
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

        if not _column_exists(conn, "dossiers", "title_override"):
            conn.execute("ALTER TABLE dossiers ADD COLUMN title_override TEXT")
        if not _column_exists(conn, "dossiers", "is_favorite"):
            conn.execute("ALTER TABLE dossiers ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
        if not _column_exists(conn, "dossiers", "is_archived"):
            conn.execute("ALTER TABLE dossiers ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")

        conn.commit()
