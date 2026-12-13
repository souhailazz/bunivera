from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from .normalizer import normalize_search_text, token_set
from .product_index import build_product_search_text


@dataclass
class RankedProduct:
    row: dict[str, Any]
    score: float
    match_reasons: list[str]


_TECHNICAL_MARKERS = {
    "cat6",
    "cat6a",
    "cat7",
    "rj45",
    "ftp",
    "utp",
    "ip44",
    "ip55",
    "ip65",
    "ohm",
    "ohms",
}
_MILLIMETRE_RE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*mm\b", re.IGNORECASE)

# These tokens occur in almost every French BOQ description and are not
# product evidence. Counting them as lexical overlap caused unrelated
# catalogue rows (for example sanitary ware for a PPR requirement) to appear
# as alternatives merely because both descriptions contained ``de`` or ``en``.
_MATCH_STOPWORDS = {
    "a", "au", "aux", "avec", "ce", "ces", "dans", "de", "des", "du",
    "en", "et", "la", "le", "les", "pour", "sur", "tout", "toute",
    "toutes", "tous", "un", "une", "y",
}


def rank_candidates(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    alias_boosts: dict[str, float] | None = None,
    embedding_scores: dict[str, float] | None = None,
    include_supplier_signal: bool = True,
) -> list[RankedProduct]:
    query_norm = normalize_search_text(query)
    query_tokens = token_set(query_norm)
    alias_boosts = alias_boosts or {}
    embedding_scores = embedding_scores or {}

    ranked: list[RankedProduct] = []
    for row in candidates:
        ranked.append(
            _rank_candidate(
                row,
                query_norm=query_norm,
                query_tokens=query_tokens,
                alias_boosts=alias_boosts,
                embedding_scores=embedding_scores,
                include_supplier_signal=include_supplier_signal,
            )
        )

    ranked.sort(key=lambda item: item.score, reverse=True)
    return ranked


def has_specific_designation_phrase(query: str, designation: str) -> bool:
    """Whether a complete, specific catalogue designation occurs in a longer BOQ label."""
    query_norm = normalize_search_text(query)
    designation_norm = normalize_search_text(designation)
    if not query_norm or not designation_norm:
        return False
    if query_norm == designation_norm:
        return True
    if f" {designation_norm} " not in f" {query_norm} ":
        return False
    informative_tokens = _content_tokens(token_set(designation_norm))
    has_numeric_spec = any(any(character.isdigit() for character in token) for token in informative_tokens)
    return len(informative_tokens) >= 3 or (len(informative_tokens) >= 2 and has_numeric_spec)


def _rank_candidate(
    row: dict[str, Any],
    *,
    query_norm: str,
    query_tokens: set[str],
    alias_boosts: dict[str, float],
    embedding_scores: dict[str, float],
    include_supplier_signal: bool,
) -> RankedProduct:
    source_text = normalize_search_text(build_product_search_text(row)) or str(row.get("normalized_text") or "")
    designation_norm = normalize_search_text(row.get("designation") or row.get("description_raw") or "")
    reference_norm = normalize_search_text(row.get("reference") or row.get("item_ref") or "")
    supplier_norm = normalize_search_text(row.get("supplier_name") or row.get("fournisseur_nom") or "")

    source_tokens = token_set(source_text)
    score = 0.0
    reasons: list[str] = []

    if query_norm and (query_norm == designation_norm or query_norm == reference_norm):
        score += 42.0
        reasons.append("exact normalized match")
    elif designation_norm and has_specific_designation_phrase(query_norm, designation_norm):
        score += 42.0
        reasons.append("specific catalogue designation in BOQ description")
    elif query_norm and query_norm in source_text:
        score += 31.0
        reasons.append("exact normalized phrase match")

    if reference_norm and query_tokens and reference_norm in query_tokens:
        score += 28.0
        reasons.append("reference match")

    if include_supplier_signal and supplier_norm and query_tokens.intersection(token_set(supplier_norm)):
        score += 8.0
        reasons.append("supplier match")

    content_query_tokens = _content_tokens(query_tokens)
    content_source_tokens = _content_tokens(source_tokens)
    if content_query_tokens:
        overlap = content_query_tokens.intersection(content_source_tokens)
        overlap_ratio = len(overlap) / max(len(content_query_tokens), 1)
        if overlap_ratio:
            score += overlap_ratio * 30.0
            reasons.append("normalized token match")

    technical_overlap = _technical_markers(query_norm).intersection(_technical_markers(source_text))
    technical_query = _technical_markers(query_norm)
    if technical_overlap and technical_query:
        score += min(24.0, 24.0 * len(technical_overlap) / len(technical_query))
        reasons.append("technical token match")

    dimension_overlap = _millimetre_markers(query_norm).intersection(_millimetre_markers(source_text))
    if dimension_overlap:
        # Exact dimensions are useful retrieval evidence, but compatibility is
        # still adjudicated by the estimator's stricter technical guard.
        score += min(16.0, 16.0 * len(dimension_overlap))
        reasons.append("dimension match")

        # Construction BOQ descriptions often carry a work-package prefix
        # (for example ``C-ETANCHEITE``). When the exact thickness is shared
        # and both sides explicitly describe an autoproteged membrane system,
        # reward that specification cluster so the real catalogue candidate is
        # not buried below the automatic-estimate threshold. This is retrieval
        # evidence only; the estimator still requires supplier provenance,
        # currency, unit/pack evidence and technical compatibility.
        query_tokens_lower = {token.lower() for token in query_tokens}
        source_tokens_lower = {token.lower() for token in source_tokens}
        if (
            _has_token_prefix(query_tokens_lower, "etanche")
            and _has_token_prefix(source_tokens_lower, "etanche")
            and _has_token_prefix(query_tokens_lower, "autoproteg")
            and _has_token_prefix(source_tokens_lower, "autoproteg")
        ):
            score += 14.0
            reasons.append("construction specification cluster match")

    specification_overlap = _technical_specifications(query_norm).intersection(
        _technical_specifications(source_text)
    )
    if specification_overlap:
        score += min(18.0, 6.0 * len(specification_overlap))
        reasons.append("technical specification match")

    contradictory_specifications = _contradictory_specifications(query_norm, source_text)
    if contradictory_specifications:
        # Keep the row available for review, but push a candidate with an
        # explicit conflicting rating/size/standard below a compatible row.
        score -= min(24.0, 8.0 * len(contradictory_specifications))
        reasons.append("technical specification conflict")

    if query_norm:
        fuzzy_designation = SequenceMatcher(None, query_norm, designation_norm).ratio() if designation_norm else 0.0
        fuzzy_source = SequenceMatcher(None, query_norm, source_text[: max(len(query_norm) * 3, 80)]).ratio()
        fuzzy = max(fuzzy_designation, fuzzy_source)
        if fuzzy >= 0.58:
            score += fuzzy * 22.0
            reasons.append("fuzzy designation match")

    product_id = row.get("product_id") or row.get("id")
    supplier_id = row.get("supplier_id") or row.get("fournisseur_id")
    for key in (f"product:{product_id}" if product_id else None, f"supplier:{supplier_id}" if supplier_id else None):
        if key and key in alias_boosts:
            score += alias_boosts[key]
            reasons.append("alias memory boost")

    embedding_key = str(product_id or row.get("line_item_id") or "")
    if embedding_key and embedding_key in embedding_scores:
        score += max(0.0, min(1.0, embedding_scores[embedding_key])) * 16.0
        reasons.append("embedding similarity")

    usage_count = row.get("usage_count")
    try:
        usage = int(usage_count or 0)
    except (TypeError, ValueError):
        usage = 0
    if usage > 0:
        score += min(math.log1p(usage) * 2.5, 8.0)
        reasons.append("historical usage boost")

    return RankedProduct(row=row, score=round(score, 4), match_reasons=_dedupe_reasons(reasons))


def _technical_markers(value: str) -> set[str]:
    normalized = normalize_search_text(value)
    tokens = set(normalized.split())
    compact = normalized.replace(" ", "")
    markers = tokens.intersection(_TECHNICAL_MARKERS)
    for marker in ("cat6a", "cat6", "cat7", "rj45", "ip44", "ip55", "ip65"):
        if marker in compact:
            markers.add(marker)
    return markers


def _millimetre_markers(value: str) -> set[str]:
    markers: set[str] = set()
    for match in _MILLIMETRE_RE.finditer(normalize_search_text(value)):
        number = match.group(1).replace(",", ".")
        number = number.rstrip("0").rstrip(".") if "." in number else number
        markers.add(f"{number}mm")
    return markers


def _technical_specifications(value: str) -> set[str]:
    """Extract comparable explicit specs used only for ranking evidence."""
    normalized = normalize_search_text(value)
    specifications: set[str] = set()
    specifications.update(
        match.replace(" ", "")
        for match in re.findall(
            r"\b(?:dn|pn|ip|cat)\s*\d+[a-z0-9./-]*",
            normalized,
            re.IGNORECASE,
        )
    )
    specifications.update(
        f"{number.replace(',', '.')}:{unit.lower()}"
        for number, unit in re.findall(
            r"\b(\d+(?:[.,]\d+)?)\s*(mm|cm|kw|kv|v|a|bar|ohm|ohms|°c|%)\b",
            normalized,
            re.IGNORECASE,
        )
    )
    specifications.update(
        match.replace(" ", "")
        for match in re.findall(
            r"\b(?:nf\s*(?:en\s*)?\d[\w./-]*|iso\s*\d[\w./-]*|dtu\s*\d[\w./-]*)",
            normalized,
            re.IGNORECASE,
        )
    )
    return specifications


def _specification_family(specification: str) -> str:
    if specification.startswith(("dn", "pn", "ip", "cat", "nf", "iso", "dtu")):
        return specification.rstrip("0123456789abcdefghijklmnopqrstuvwxyz./-")
    return specification.split(":", 1)[-1]


def _contradictory_specifications(query: str, source: str) -> set[str]:
    query_specs = _technical_specifications(query)
    source_specs = _technical_specifications(source)
    conflicts: set[str] = set()
    for query_spec in query_specs:
        family = _specification_family(query_spec)
        source_same_family = {
            item for item in source_specs if _specification_family(item) == family
        }
        if source_same_family and query_spec not in source_same_family:
            conflicts.add(family)
    return conflicts


def _has_token_prefix(tokens: set[str], prefix: str) -> bool:
    return any(token.startswith(prefix) for token in tokens)


def _content_tokens(tokens: set[str]) -> set[str]:
    return {token for token in tokens if token not in _MATCH_STOPWORDS}


def _dedupe_reasons(reasons: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for reason in reasons:
        if reason in seen:
            continue
        seen.add(reason)
        result.append(reason)
    return result
