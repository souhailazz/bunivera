"""Operator-run REST/SQL connector with transient environment credentials."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.connectors.rest_readonly import RestReadOnlyConnector  # noqa: E402
from app.connectors.sql_readonly import SqlReadOnlyConnector  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("connector", choices=["rest", "sql"])
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--kind", choices=["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"])
    parser.add_argument("--field-map", required=True, help="JSON mapping of canonical fields to source columns")
    parser.add_argument("--cursor", help="Cursor from the previous successful sync")
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    try:
        mapping = json.loads(args.field_map)
        if not isinstance(mapping, dict):
            raise ValueError("Invalid field map")
        if args.connector == "rest":
            connector = RestReadOnlyConnector(os.environ["EXTERNAL_REST_ENDPOINT"], os.environ.get("EXTERNAL_REST_BEARER_TOKEN"))
        else:
            connector = SqlReadOnlyConnector(
                os.environ["EXTERNAL_SQL_DSN"], os.environ["EXTERNAL_SQL_VIEW"],
                field_map=mapping,
                updated_at_column=os.environ["EXTERNAL_SQL_UPDATED_COLUMN"],
                primary_key_column=os.environ["EXTERNAL_SQL_ID_COLUMN"],
            )
        if args.test:
            result = connector.test_connection()
        else:
            tenant_id = os.environ.get("CUSTOMER_TENANT_ID")
            if not tenant_id or not args.kind:
                parser.error("CUSTOMER_TENANT_ID and --kind are required for sync")
            if args.connector == "rest":
                result = connector.sync(tenant_id, field_map=mapping, kind=args.kind, modified_after=args.cursor)
            else:
                result = connector.sync(tenant_id, kind=args.kind, cursor=args.cursor, limit=args.limit)
    except Exception:
        raise SystemExit("Connector test/sync failed; check allowlist, read-only access and field map")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
