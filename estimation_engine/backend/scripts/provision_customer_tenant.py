"""Operator-only local tenant credential provisioning.

Store the key in an approved secret manager; it is shown only once here.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.customer_knowledge import new_tenant  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="Customer organization name")
    parser.add_argument("--owner-email", required=True, help="Owner's organization email")
    parser.add_argument("--owner-name", required=True, help="Owner's display name")
    args = parser.parse_args()
    tenant_id, key = new_tenant(args.name, owner_email=args.owner_email, owner_name=args.owner_name)
    print(f"tenant_id={tenant_id}\ncustomer_key={key}")
    print("Store customer_key securely now; only its SHA-256 hash was saved.", file=sys.stderr)


if __name__ == "__main__":
    main()
