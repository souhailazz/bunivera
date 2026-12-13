"""Operator-run Odoo vendor-price synchronization; secrets stay in process env.

Required: CUSTOMER_CONNECTOR_ALLOWLIST, CUSTOMER_TENANT_ID,
ODOO_URL, ODOO_DB, ODOO_USERNAME, ODOO_API_KEY.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.connectors.odoo_readonly import OdooReadOnlyConnector  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="Authenticate and verify product read access only")
    parser.add_argument("--cursor", help="Compound write_date/id cursor returned by the prior sync")
    parser.add_argument("--modified-after", help="Legacy timestamp-only cursor")
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    required = ("ODOO_URL", "ODOO_DB", "ODOO_USERNAME", "ODOO_API_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        parser.error("Missing environment variables: " + ", ".join(missing))
    connector = OdooReadOnlyConnector(
        os.environ["ODOO_URL"], os.environ["ODOO_DB"],
        os.environ["ODOO_USERNAME"], os.environ["ODOO_API_KEY"],
    )
    try:
        if args.test:
            result = connector.test_connection()
        else:
            tenant_id = os.environ.get("CUSTOMER_TENANT_ID")
            if not tenant_id:
                parser.error("CUSTOMER_TENANT_ID is required for sync")
            result = connector.sync_vendor_prices(tenant_id, cursor=args.cursor, modified_after=args.modified_after, limit=args.limit)
    except Exception:
        # XML-RPC faults can contain remote content. Keep secrets and source
        # records out of stdout/stderr; diagnose privately on the Odoo side.
        raise SystemExit("Odoo connection or sync failed; check allowlist, access rights and field mapping")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
