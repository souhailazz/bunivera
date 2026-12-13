from __future__ import annotations

from typing import Any

from .. import repo_unified
from ..pipeline.spec_validation import clean_ocr_noise, validate_attribute_spec
from .normalizer import normalize_search_text

import re


_PHONE_RE = re.compile(r"(?:\+212\s*)?(?:0|\(0\))?[1-9](?:[\s.\-]?\d{2}){4}")
_BAD_SUPPLIER_RE = re.compile(r"\b(?:copie|page|total|signature|cachet)\b", re.IGNORECASE)


def get_aliases(
    query: str,
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    normalized = normalize_search_text(query)
    if not normalized:
        return []
    return repo_unified.list_search_aliases(
        normalized_failed_query=normalized,
        user_id=user_id,
        session_id=session_id,
        limit=limit,
    )


def record_alias(
    *,
    failed_query: str,
    successful_query: str,
    product_id: str | None = None,
    supplier_id: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    ok, reason = is_safe_alias(
        failed_query=failed_query,
        successful_query=successful_query,
        product_id=product_id,
        supplier_id=supplier_id,
    )
    if not ok:
        raise ValueError(f"Alias rejected: {reason}")
    return repo_unified.upsert_search_alias(
        failed_query=failed_query,
        successful_query=successful_query,
        normalized_failed_query=normalize_search_text(failed_query),
        normalized_successful_query=normalize_search_text(successful_query),
        product_id=product_id,
        supplier_id=supplier_id,
        user_id=user_id,
        session_id=session_id,
    )


def is_safe_alias(
    *,
    failed_query: str,
    successful_query: str,
    product_id: str | None = None,
    supplier_id: str | None = None,
) -> tuple[bool, str | None]:
    failed = clean_ocr_noise(failed_query) or ""
    successful = clean_ocr_noise(successful_query) or ""
    combined = f"{failed} {successful}"
    if _PHONE_RE.search(combined):
        return False, "phone number text"
    if _looks_like_rejected_spec(failed) or _looks_like_rejected_spec(successful):
        return False, "rejected or noisy spec text"
    if _BAD_SUPPLIER_RE.search(successful):
        return False, "header/footer/noise token"
    if not re.search(r"[A-Za-zÀ-ÿ]", successful):
        return False, "no alphabetic product or supplier signal"
    if normalize_search_text(successful) in {"copie", "page", "total", "pos"}:
        return False, "low-quality alias target"
    if not (product_id or supplier_id) and len(normalize_search_text(successful).split()) < 2:
        return False, "unanchored alias is too weak"
    return True, None


def _looks_like_rejected_spec(text: str) -> bool:
    normalized = normalize_search_text(text)
    if not normalized:
        return False
    has_temperature_marker = bool(re.search(r"(?:°\s*c|\bo\s*c\b|\bdeg\s*c\b|\bdegres?\s*c\b|\btemp)", text, re.IGNORECASE))
    if has_temperature_marker:
        spec = validate_attribute_spec(
            {
                "attribute_name": "temperature",
                "value_text": text,
                "raw_match": text,
                "unit_code": "°C",
            },
            context_text=text,
        )
        return spec.validation_status != "valid"
    return False


def alias_boosts(aliases: list[dict[str, Any]]) -> dict[str, float]:
    boosts: dict[str, float] = {}
    for alias in aliases:
        product_id = alias.get("product_id")
        supplier_id = alias.get("supplier_id")
        hit_count = int(alias.get("hit_count") or 1)
        boost = 14.0 + min(hit_count, 10) * 1.2
        if product_id:
            boosts[f"product:{product_id}"] = max(boosts.get(f"product:{product_id}", 0.0), boost)
        if supplier_id:
            boosts[f"supplier:{supplier_id}"] = max(boosts.get(f"supplier:{supplier_id}", 0.0), boost * 0.45)
    return boosts
