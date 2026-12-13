"""Shared field mapping and bounded import for customer-owned connectors."""
from __future__ import annotations

import csv
import io
import os
import time
from collections.abc import Callable
from urllib.parse import urlparse

from ..customer_knowledge import ALIASES, import_tabular


def bounded_read_retry(
    operation: Callable[[], object],
    *,
    retryable: Callable[[Exception], bool],
    retry_after: Callable[[Exception], float | None] | None = None,
    attempts: int = 3,
    max_delay_seconds: float = 2.0,
):
    """Retry idempotent connector reads a bounded number of times."""
    for attempt in range(attempts):
        try:
            return operation()
        except Exception as exc:
            if attempt + 1 >= attempts or not retryable(exc):
                raise
            close = getattr(exc, "close", None)
            if callable(close):
                close()
            requested = retry_after(exc) if retry_after else None
            delay = requested if requested is not None else min(0.25 * (2 ** attempt), max_delay_seconds)
            time.sleep(max(0.0, min(float(delay), max_delay_seconds)))
    raise RuntimeError("Unreachable read retry state")


def allowed_host(host: str) -> bool:
    allowlist = {value.strip().lower() for value in os.environ.get("CUSTOMER_CONNECTOR_ALLOWLIST", "").split(",") if value.strip()}
    return host.lower() in allowlist


def validate_https_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Connector URL must be HTTPS without embedded credentials")
    if not allowed_host(parsed.netloc):
        raise ValueError("Connector host is not operator allowlisted")
    return value


def import_mapped_records(
    tenant_id: str,
    records: list[dict],
    *,
    field_map: dict[str, str],
    kind: str,
    source_name: str,
    source_url: str,
    connector_type: str,
    connector_key: str | None = None,
) -> dict:
    if not records:
        return {"status": "no_changes", "rows_imported": 0}
    if len(records) > 1000 or not field_map or any(key not in ALIASES for key in field_map):
        raise ValueError("Invalid connector record count or field mapping")
    if "designation" not in field_map:
        raise ValueError("Designation mapping is required")
    headers = list(dict.fromkeys(field_map.values()))
    if any(not isinstance(header, str) or not header for header in headers):
        raise ValueError("Invalid connector column name")
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for record in records:
        writer.writerow({header: record.get(header) for header in headers})
    result = import_tabular(
        tenant_id, source_name, stream.getvalue().encode("utf-8"),
        kind=kind, field_map=field_map,
        source_url=source_url, connector_type=connector_type, connector_key=connector_key,
    )
    return result
