
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any


FUSION_FIELDS = ("projet", "client", "fournisseur", "doc_ref", "date_document", "doc_total_ht", "currency")


def fuse_documents(docs: list[dict[str, Any]]) -> dict[str, Any]:
    if not docs:
        return {"devis": {}, "lignes": [], "sources": []}

    fused_doc: dict[str, Any] = {}
    conflicts: dict[str, list[Any]] = {}
    for field in FUSION_FIELDS:
        candidates = []
        for idx, doc in enumerate(docs):
            devis = doc.get("devis") or {}
            value = devis.get(field)
            if value in (None, ""):
                continue
            candidates.append(
                {
                    "value": value,
                    "confidence": float(devis.get("field_confidence") or doc.get("confidence") or 0.5),
                    "source_index": idx,
                }
            )
        if candidates:
            fused_doc[field], field_conflicts = _choose_value(candidates)
            if field_conflicts:
                conflicts[field] = field_conflicts

    lines: list[dict[str, Any]] = []
    for doc_idx, doc in enumerate(docs):
        for line in doc.get("lignes") or []:
            enriched = dict(line)
            enriched["source_document_index"] = doc_idx
            if doc.get("document_id") is not None:
                enriched["source_document_id"] = doc["document_id"]
            lines.append(enriched)

    return {
        "devis": fused_doc,
        "lignes": _dedupe_lines(lines),
        "sources": [
            {
                "index": idx,
                "document_id": doc.get("document_id"),
                "file": (doc.get("devis") or {}).get("file"),
                "confidence": doc.get("confidence"),
                "extractor": doc.get("extractor"),
            }
            for idx, doc in enumerate(docs)
        ],
        "conflicts": conflicts,
    }


def _choose_value(candidates: list[dict[str, Any]]) -> tuple[Any, list[Any]]:
    candidates = sorted(candidates, key=lambda item: item["confidence"], reverse=True)
    winner = candidates[0]
    conflicts = []
    for candidate in candidates[1:]:
        if not _roughly_same(winner["value"], candidate["value"]):
            conflicts.append(candidate)
    return winner["value"], conflicts


def _roughly_same(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) <= max(1.0, abs(float(left)) * 0.02)
    left_s = str(left).strip().lower()
    right_s = str(right).strip().lower()
    return SequenceMatcher(None, left_s, right_s).ratio() >= 0.86


def _dedupe_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    for line in lines:
        designation = str(line.get("designation") or "").strip().lower()
        amount = line.get("montant_ht")
        quantity = line.get("quantity")
        unit = str(line.get("unit") or "").strip().lower()
        if any(
            _roughly_same(designation, str(existing.get("designation") or "").lower())
            and existing.get("montant_ht") == amount
            and _roughly_same_number(existing.get("quantity"), quantity)
            and str(existing.get("unit") or "").strip().lower() == unit
            for existing in unique
        ):
            continue
        unique.append(line)
    return unique


def _roughly_same_number(left: Any, right: Any) -> bool:
    if left in (None, "") or right in (None, ""):
        return left in (None, "") and right in (None, "")
    try:
        return abs(float(left) - float(right)) <= max(1.0, abs(float(left)) * 0.02)
    except (TypeError, ValueError):
        return str(left).strip() == str(right).strip()
