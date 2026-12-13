from __future__ import annotations

import argparse
import json

from ..db import get_pool, init_db
from ..db_unified import init_db_unified
from ..search.maintenance import revalidate_existing_specs


def main() -> None:
    parser = argparse.ArgumentParser(description="Revalidate legacy specs and quarantine rejected values.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Write trusted replacements and audit rows.")
    mode.add_argument("--dry-run", action="store_true", help="Inspect only; do not write changes.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max products/attributes to scan.")
    args = parser.parse_args()

    try:
        init_db()
        init_db_unified()
        result = revalidate_existing_specs(dry_run=not args.apply, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        get_pool().close()


if __name__ == "__main__":
    main()
