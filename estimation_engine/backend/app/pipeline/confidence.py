
from __future__ import annotations

from typing import Any


CRITICAL_DOCUMENT_FIELDS = ("projet", "client", "doc_ref", "doc_total_ht")
CRITICAL_LINE_FIELDS = ("designation",)


def score_confidence(extracted: dict[str, Any], threshold: float = 0.72) -> dict[str, Any]:
    document = dict(extracted.get("devis") or {})
    lines = [dict(line) for line in (extracted.get("lignes") or [])]
    warnings: list[str] = []

    doc_score = _score_mapping(document, CRITICAL_DOCUMENT_FIELDS)
    line_scores = []
    for line in lines:
        score = _score_mapping(line, CRITICAL_LINE_FIELDS)
        if line.get("quantite") is not None:
            score += 0.08
        if line.get("prix_unitaire_ht") is not None or line.get("montant_ht") is not None:
            score += 0.08
        if line.get("bbox"):
            score += 0.04
        score = min(1.0, round(score, 4))
        line["field_confidence"] = score
        if score < threshold:
            line["review_required"] = True
            warnings.append(f"Low confidence line {line.get('line_number') or len(line_scores) + 1}")
        line_scores.append(score)

    line_avg = sum(line_scores) / len(line_scores) if line_scores else 0.35
    global_score = round((doc_score * 0.45) + (line_avg * 0.55), 4)
    document["field_confidence"] = round(doc_score, 4)
    document["review_required"] = global_score < threshold

    result = dict(extracted)
    result["devis"] = document
    result["lignes"] = lines
    result["confidence"] = global_score
    result["confidence_threshold"] = threshold
    result["review_required"] = global_score < threshold or any(line.get("review_required") for line in lines)
    result["confidence_warnings"] = warnings
    return result


def _score_mapping(value: dict[str, Any], critical_fields: tuple[str, ...]) -> float:
    if not critical_fields:
        return 1.0
    present = sum(1 for field in critical_fields if value.get(field) not in (None, ""))
    return max(0.2, present / len(critical_fields))
