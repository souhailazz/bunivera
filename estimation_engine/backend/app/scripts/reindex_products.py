from __future__ import annotations

import argparse
import json

from ..db import get_pool, init_db
from ..db_unified import init_db_unified
from ..search.maintenance import purge_or_replace_polluted_embeddings, rebuild_product_search_index


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild product search rows from trusted product data.")
    parser.add_argument("--apply", action="store_true", help="Write product_embeddings rows.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect only; do not write changes.")
    parser.add_argument("--clear-existing", action="store_true", help="Delete old product_embeddings before rebuilding.")
    parser.add_argument("--skip-revalidation", action="store_true", help="Only rebuild the index; do not revalidate specs first.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max products/attributes to scan.")
    args = parser.parse_args()

    try:
        init_db()
        init_db_unified()
        dry_run = not args.apply
        if args.skip_revalidation:
            result = rebuild_product_search_index(
                dry_run=dry_run,
                clear_existing=args.clear_existing,
                limit=args.limit,
            )
        else:
            result = purge_or_replace_polluted_embeddings(
                dry_run=dry_run,
                clear_existing=args.clear_existing,
                limit=args.limit,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        get_pool().close()


if __name__ == "__main__":
    main()
