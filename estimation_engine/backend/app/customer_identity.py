"""Customer identity matching configured by each Bunivera deployment."""

from __future__ import annotations

import os
import re
import unicodedata


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"\s+", " ", value).strip()


def configured_customer_markers() -> tuple[str, ...]:
    """Return customer names, domains, or contact markers supplied by the tenant."""
    raw = os.environ.get("CUSTOMER_IDENTITY_MARKERS", "")
    return tuple(dict.fromkeys(marker for part in raw.split(",") if (marker := _normalize(part))))


def is_customer_identity(value: object) -> bool:
    normalized = _normalize(str(value or ""))
    return bool(normalized and any(marker in normalized for marker in configured_customer_markers()))
