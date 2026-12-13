"""Deterministic, reviewable relationships between narrative requirements and BOQ lines."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


STOPWORDS = {
    "avec", "dans", "pour", "sera", "sont", "doit", "devra", "tous", "toute",
    "toutes", "les", "des", "une", "aux", "sur", "par", "pas", "qui", "que",
    "this", "that", "shall", "must", "the", "and", "with", "from", "page",
}

GENERIC_RELATION_TOKENS = {
    "conforme", "conformite", "prescriptions", "prescription", "fourniture",
    "fournitures", "travaux", "ouvrage", "ouvrages", "essais", "documents",
    "document", "courants", "generales", "general", "technique", "techniques",
    "materiaux", "produits", "fabrication", "execution", "mise", "oeuvre",
}

HIGH_SIGNAL_ANCHORS = {
    "rj45", "cat6a", "cat6", "cat7", "fftp", "u1000", "ro2v", "ip20",
    "ip44", "ip55", "ip65", "ip66", "ip67", "ip68", "100ohms",
    "fermeporte", "climaplus", "dorma", "ts59",
}


def _normalise(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).lower()
    return "".join(char for char in text if not unicodedata.combining(char))


def _technical_tokens(value: Any) -> set[str]:
    text = _normalise(value)
    tokens = set(re.findall(r"[a-z0-9]+(?:[/.-][a-z0-9]+)*", text))
    return {
        token
        for token in tokens
        if len(token) >= 3 and token not in STOPWORDS and not token.isdigit()
    }


def _anchors(value: Any) -> set[str]:
    """Return high-signal technical tokens that are safe to associate."""
    normalised = _normalise(value)
    text = normalised.replace(" ", "")
    markers = (
        "rj45", "cat6a", "cat6", "cat7", "f/ftp", "ftp", "u1000", "ro2v",
        "ip20", "ip44", "ip55", "ip65", "ip66", "ip67", "ip68", "beton", "etanche", "dtu", "nf",
        "100ohms", "aluminium", "alu", "acier", "pvc", "porte", "fenetre",
        "vitrage", "menuiserie", "serrure", "quincaillerie", "charniere",
        "fermeporte", "climaplus", "dorma", "ts59", "cablage", "cable", "plomberie", "electricite",
        "caniveau", "bordure", "membrane", "peinture",
    )
    anchors = {
        marker for marker in markers
        if len(marker) >= 4 and marker.replace("/", "") in text
    }
    # A bare "NF", "ISO" or "IEC" is not identifying evidence. Require the
    # standard family plus a numeric code before using it as an anchor.
    anchors.update(
        match.replace(" ", "")
        for match in re.findall(
            r"\b(?:nf\s*(?:en\s*)?\d[\w./-]*|iso\s*\d[\w./-]*|iec\s*\d[\w./-]*|dtu\s*\d[\w./-]*)",
            normalised,
        )
    )
    return anchors


def _normalise_unit(value: Any) -> str | None:
    text = _normalise(value).replace(" ", "").replace("²", "2").replace("³", "3")
    return {
        "un": "u", "unit": "u", "unite": "u", "piece": "u", "pcs": "u",
        "ml": "m", "m.l": "m", "m²": "m2", "m³": "m3", "ft": "forfait",
    }.get(text, text or None)


def _technical_attributes(value: Any, metadata: dict[str, Any] | None = None) -> set[str]:
    """Return explicit, comparable technical evidence without inferring values."""
    attrs: set[str] = set()
    for key in ("standards", "dimensions_or_limits", "materials", "technical_terms"):
        values = (metadata or {}).get("technical_attributes", {}).get(key, [])
        if isinstance(values, (list, tuple, set)):
            attrs.update(_normalise(item).replace(" ", "") for item in values if str(item).strip())
    normalized = _normalise(value)
    attrs.update(
        match.replace(" ", "")
        for match in re.findall(
            r"\b(?:nf\s*(?:en\s*)?\d[\w./-]*|iso\s*\d[\w./-]*|dtu\s*\d[\w./-]*|dn\s*\d+|pn\s*\d+|ip\s*\d+)\b",
            normalized,
            re.IGNORECASE,
        )
    )
    attrs.update(
        number.replace(",", ".") + unit.lower()
        for number, unit in re.findall(
            r"\b(\d+(?:[.,]\d+)?)\s*(mm|cm|kw|kv|v|a|bar|°c|%)\b",
            normalized,
            re.IGNORECASE,
        )
    )
    return {item for item in attrs if item}


def build_candidate_requirement_links(
    requirements: list[dict[str, Any]],
    lines: list[dict[str, Any]],
    *,
    limit_per_requirement: int = 5,
) -> list[dict[str, Any]]:
    """Link narrative requirements to likely BOQ lines without asserting truth.

    Links are deliberately labelled as candidates and require review. They do
    not alter quantities, units, pricing or source evidence.
    """
    boq_lines = [
        line for line in lines
        if str(line.get("document_type") or "").upper() in {"DPGF", "BPU", "BOQ"}
    ]
    output: list[dict[str, Any]] = []
    for requirement in requirements:
        metadata = requirement.get("metadata") or {}
        if metadata.get("source") != "narrative_text":
            continue
        # RC obligations (visits, deadlines, submission documents, validity)
        # are dossier-level administrative evidence, not technical BOQ
        # requirements. Linking a generic word such as "planning" to a BOQ
        # row creates a misleading relationship and can distract review.
        if str(metadata.get("requirement_type") or "").lower() == "administrative":
            continue
        req_tokens = _technical_tokens(requirement.get("designation"))
        req_anchors = _anchors(requirement.get("designation"))
        req_attributes = _technical_attributes(requirement.get("designation"), metadata)
        if not req_tokens and not req_anchors and not req_attributes:
            continue
        candidates: list[dict[str, Any]] = []
        for line in boq_lines:
            line_text = line.get("description_raw") or line.get("description_norm") or ""
            line_tokens = _technical_tokens(line_text)
            line_anchors = _anchors(line_text)
            shared_tokens = req_tokens & line_tokens
            shared_anchors = req_anchors & line_anchors
            shared_attributes = req_attributes & _technical_attributes(line_text)
            meaningful_shared_tokens = shared_tokens - GENERIC_RELATION_TOKENS
            high_signal = {
                anchor for anchor in shared_anchors
                if anchor in HIGH_SIGNAL_ANCHORS or any(char.isdigit() for char in anchor)
            }
            if not high_signal and len(shared_anchors) < 2 and not shared_attributes:
                continue
            if not shared_tokens and not shared_anchors and not shared_attributes:
                continue
            requirement_unit = _normalise_unit(requirement.get("unit"))
            line_unit = _normalise_unit(line.get("unit_code") or line.get("unit") or line.get("unite"))
            if requirement_unit and line_unit and requirement_unit != line_unit:
                continue
            token_score = len(meaningful_shared_tokens) / max(1, min(len(req_tokens), len(line_tokens)))
            anchor_score = min(1.0, 0.5 * len(shared_anchors))
            attribute_score = min(1.0, 0.45 * len(shared_attributes))
            # An explicit value plus one meaningful domain token is enough to
            # surface a review candidate; it is not an assertion of identity.
            if shared_attributes and meaningful_shared_tokens:
                attribute_score = max(attribute_score, 0.55)
            score = round(min(1.0, max(token_score, anchor_score, attribute_score)), 3)
            if score < 0.35:
                continue
            candidates.append(
                {
                    "requirement_id": requirement.get("id") or requirement.get("requirement_id"),
                    "line_item_id": line.get("line_item_id"),
                    "document_id": line.get("document_id"),
                    "score": score,
                    "shared_tokens": sorted(shared_tokens),
                    "shared_technical_anchors": sorted(shared_anchors),
                    "shared_technical_attributes": sorted(shared_attributes),
                    "relation": "candidate_technical_overlap",
                    "requires_review": True,
                    "requirement_source": {
                        "source_file": metadata.get("source_file"),
                        "source_page": metadata.get("source_page"),
                        "evidence_text": metadata.get("evidence_text") or requirement.get("designation"),
                    },
                    "line_source": {
                        "source_file": line.get("original_filename") or line.get("source_file"),
                        "source_page": line.get("page_no"),
                        "source_row": line.get("row_no"),
                        "source_evidence": line.get("source_evidence"),
                    },
                }
            )
        candidates.sort(key=lambda item: (-item["score"], str(item.get("line_item_id") or "")))
        output.extend(candidates[:limit_per_requirement])
    return output
