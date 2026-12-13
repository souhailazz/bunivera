"""Read-only PostgreSQL view connector with bounded keyset synchronization."""
from __future__ import annotations

import json
import re

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from .common import allowed_host, bounded_read_retry, import_mapped_records

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError("SQL connector accepts simple schema, view and column identifiers only")
    return value


class SqlReadOnlyConnector:
    def __init__(
        self, dsn: str, view: str, *, field_map: dict[str, str],
        updated_at_column: str, primary_key_column: str,
        connection_factory=psycopg.connect,
    ):
        options = conninfo_to_dict(dsn)
        host = str(options.get("host") or "")
        port = str(options.get("port") or "5432")
        if not host or "," in host or not allowed_host(host + ":" + port):
            raise ValueError("SQL connector host is not operator allowlisted")
        if options.get("sslmode") != "verify-full":
            raise ValueError("SQL connector requires sslmode=verify-full")
        parts = view.split(".")
        if len(parts) != 2:
            raise ValueError("SQL source must be a schema-qualified read-only view")
        self._schema, self._view = (_identifier(part) for part in parts)
        self._updated = _identifier(updated_at_column)
        self._primary = _identifier(primary_key_column)
        self.field_map = {key: _identifier(value) for key, value in field_map.items()}
        self.field_map.setdefault("external_ref", self._primary)
        self._dsn = dsn
        self._connect = connection_factory
        self.source_url = f"postgresql://{host}:{port}/{options.get('dbname') or ''}/{view}"

    def fetch(self, *, cursor: str | None = None, limit: int = 500) -> tuple[list[dict], str | None]:
        if limit < 1 or limit > 1000:
            raise ValueError("SQL sync limit must be 1..1000")
        fields = list(dict.fromkeys([*self.field_map.values(), self._updated, self._primary]))
        query = sql.SQL("SELECT {} FROM {}.{}").format(
            sql.SQL(", ").join(sql.Identifier(field) for field in fields),
            sql.Identifier(self._schema), sql.Identifier(self._view),
        )
        params = []
        if cursor:
            state = json.loads(cursor)
            if not isinstance(state, dict) or set(state) != {"updated_at", "id"}:
                raise ValueError("Invalid SQL cursor")
            query += sql.SQL(" WHERE ({0} > %s OR ({0} = %s AND {1} > %s))").format(
                sql.Identifier(self._updated), sql.Identifier(self._primary),
            )
            params.extend([state["updated_at"], state["updated_at"], state["id"]])
        query += sql.SQL(" ORDER BY {} ASC, {} ASC LIMIT %s").format(
            sql.Identifier(self._updated), sql.Identifier(self._primary),
        )
        params.append(limit)
        def read_rows():
            with self._connect(self._dsn, row_factory=dict_row, connect_timeout=10) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '10000ms'")
                return conn.execute(query, params).fetchall()

        records = bounded_read_retry(
            read_rows,
            retryable=lambda exc: isinstance(exc, psycopg.OperationalError)
            and getattr(exc, "sqlstate", None) != "57014",
        )
        result = [dict(record) for record in records]
        last = result[-1] if result else None
        next_cursor = json.dumps({"updated_at": str(last[self._updated]), "id": last[self._primary]}, default=str) if last else cursor
        return result, next_cursor

    def test_connection(self) -> dict:
        records, _ = self.fetch(limit=1)
        return {"status": "connected", "read_only": True, "sample_count": len(records)}

    def sync(self, tenant_id: str, *, kind: str, cursor: str | None = None, limit: int = 500, connector_key: str | None = None) -> dict:
        records, next_cursor = self.fetch(cursor=cursor, limit=limit)
        result = import_mapped_records(
            tenant_id, records, field_map=self.field_map, kind=kind,
            source_name="sql-knowledge.csv", source_url=self.source_url,
            connector_type="sql", connector_key=connector_key,
        )
        result["next_cursor"] = next_cursor
        return result
