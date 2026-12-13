from __future__ import annotations

import decimal
import json
import re
from typing import Any

from .. import repo_unified
from ..pipeline.spec_validation import filter_trusted_spec_dict
from . import alias_memory
from .normalizer import normalize_search_text, search_tokens
from .ranking import rank_candidates
from .schemas import ProductSearchResult


def search_products(
    query: str,
    *,
    supplier_id: str | None = None,
    limit: int = 20,
    user_id: str | None = None,
    session_id: str | None = None,
    supplier_only: bool = False,
    include_supplier_signal: bool = True,
    include_historical_quotes: bool = False,
    include_construction_work_rates: bool = False,
) -> list[ProductSearchResult]:
    normalized_query = normalize_search_text(query)
    if not normalized_query:
        return []

    aliases = alias_memory.get_aliases(query, user_id=user_id, session_id=session_id, limit=10)
    boosts = alias_memory.alias_boosts(aliases)

    candidate_rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    candidate_queries = [query, *(str(alias.get("successful_query") or "") for alias in aliases)]
    for candidate_query in candidate_queries:
        if not candidate_query.strip():
            continue
        for row in repo_unified.search_product_candidates(
            candidate_query,
            supplier_id=supplier_id,
            limit=max(limit * 8, 80),
            include_line_items=not supplier_only,
            include_historical_quotes=include_historical_quotes,
            include_construction_work_rates=include_construction_work_rates,
        ):
            key = _candidate_key(row)
            if key in seen:
                continue
            seen.add(key)
            candidate_rows.append(row)

    if len(candidate_rows) < limit:
        for token in _broadening_tokens(normalized_query):
            for row in repo_unified.search_product_candidates(
                token,
                supplier_id=supplier_id,
                limit=max(limit * 4, 40),
                include_line_items=not supplier_only,
                include_historical_quotes=include_historical_quotes,
                include_construction_work_rates=include_construction_work_rates,
            ):
                key = _candidate_key(row)
                if key in seen:
                    continue
                seen.add(key)
                candidate_rows.append(row)

    ranked = rank_candidates(
        query,
        candidate_rows,
        alias_boosts=boosts,
        include_supplier_signal=include_supplier_signal,
    )
    return [_result_from_ranked(item.row, item.score, item.match_reasons) for item in ranked[:limit] if item.score > 0]


def match_requirement(
    requirement: dict[str, Any],
    *,
    limit: int = 5,
    user_id: str | None = None,
    session_id: str | None = None,
    supplier_only: bool = False,
    include_unit: bool = True,
    include_historical_quotes: bool = False,
    include_construction_work_rates: bool = False,
) -> list[ProductSearchResult]:
    designation = str(requirement.get("designation") or "").strip()
    query_parts = [designation, requirement.get("location")]
    if include_unit:
        query_parts.insert(1, requirement.get("unit"))
    query = " ".join(str(part) for part in query_parts if part)

    # BOQ descriptions often prefix the actual product with a work-package,
    # room or equipment location (for example: ``PRECABLAGE ... .
    # Connecteur RJ45 CAT6A``). Search the full requirement first, then search
    # a technically specific suffix and retain the best score per product. This
    # improves retrieval without lowering the estimator's confidence or
    # compatibility gates.
    focus = _technical_focus_segment(designation)
    full_results = search_products(
        query,
        limit=limit,
        user_id=user_id,
        session_id=session_id,
        supplier_only=supplier_only,
        include_supplier_signal=not supplier_only,
        include_historical_quotes=include_historical_quotes,
        include_construction_work_rates=include_construction_work_rates,
    )
    if focus and normalize_search_text(focus) != normalize_search_text(query):
        # A dossier prefix can contain a different product family (for
        # example ``RJ45 VDI . Tube rigide isolant``). Once a meaningful
        # product suffix is identified, do not let the prefix outrank it and
        # turn a related-but-wrong catalogue row into a review suggestion.
        focused_results = search_products(
            focus,
            limit=limit,
            user_id=user_id,
            session_id=session_id,
            supplier_only=supplier_only,
            include_supplier_signal=not supplier_only,
            include_historical_quotes=include_historical_quotes,
            include_construction_work_rates=include_construction_work_rates,
        )
        if focused_results:
            return sorted(focused_results, key=lambda item: item.score, reverse=True)[:limit]
        return sorted(full_results, key=lambda item: item.score, reverse=True)[:limit]

    queries = [query]

    merged: dict[tuple[str, str], ProductSearchResult] = {}
    for candidate_query in queries:
        if candidate_query == query:
            initial_results = full_results
        else:
            initial_results = search_products(
                candidate_query,
                limit=limit,
                user_id=user_id,
                session_id=session_id,
                supplier_only=supplier_only,
                include_supplier_signal=not supplier_only,
                include_historical_quotes=include_historical_quotes,
                include_construction_work_rates=include_construction_work_rates,
            )
        for result in initial_results:
            key = (
                result.source_type,
                str(result.product_id or result.line_item_id or normalize_search_text(result.designation)),
            )
            current = merged.get(key)
            if current is None or result.score > current.score:
                merged[key] = result

    return sorted(merged.values(), key=lambda item: item.score, reverse=True)[:limit]


def _technical_focus_segment(designation: str) -> str | None:
    """Return a product-focused suffix when a BOQ prefix obscures it."""
    segments = [part.strip(" -:,") for part in re.split(r"[\n.;|]+", designation) if part.strip()]
    if len(segments) < 2:
        return None
    focus = segments[-1]
    normalized = normalize_search_text(focus)
    compact = normalized.replace(" ", "")
    if len(normalized) < 8:
        return None
    focus_markers = (
        "rj45", "cat6", "cat7", "ip20", "ip44", "ip55", "ip65", "u1000",
        "tube", "cable", "prise", "connecteur", "robinet", "vanne",
        "membrane", "extincteur", "wc", "lavabo", "porte", "fenetre",
        "carreau", "peinture", "beton", "chape", "agglo", "panneau",
        "plafond", "caniveau", "bordure", "dallage", "enduit",
    )
    if not (any(marker in compact for marker in focus_markers) or re.search(r"\d", normalized)):
        return None
    return focus


def _broadening_tokens(normalized_query: str) -> list[str]:
    tokens = [token for token in search_tokens(normalized_query) if len(token) >= 3]
    tokens.sort(key=len, reverse=True)
    compact = normalized_query.replace(" ", "")
    technical = [
        marker
        for marker in ("cat6a", "cat6", "cat7", "rj45", "ip44", "ip55", "ip65")
        if marker in compact
    ]
    result: list[str] = []
    for token in [*technical, *tokens]:
        if token not in result:
            result.append(token)
    return result[:8]


def _candidate_key(row: dict[str, Any]) -> tuple[str, str]:
    source = str(row.get("source_type") or "supplier_product")
    identifier = str(row.get("product_id") or row.get("id") or row.get("line_item_id") or row.get("designation") or "")
    return source, identifier


def _result_from_ranked(row: dict[str, Any], score: float, reasons: list[str]) -> ProductSearchResult:
    price = row.get("prix_net_ht")
    if price is None:
        price = row.get("prix_unitaire_ht") or row.get("unit_price_ht")
    try:
        price_float = float(price) if price not in (None, "") else None
    except (TypeError, ValueError):
        price_float = None

    line_item_id = row.get("line_item_id")
    try:
        line_item_id_int = int(line_item_id) if line_item_id not in (None, "") else None
    except (TypeError, ValueError):
        line_item_id_int = None

    supplier_id = row.get("supplier_id") or row.get("fournisseur_id")
    return ProductSearchResult(
        product_id=str(row.get("product_id") or row.get("id")) if row.get("product_id") or row.get("id") else None,
        supplier_id=str(supplier_id) if supplier_id else None,
        line_item_id=line_item_id_int,
        designation=str(row.get("designation") or row.get("description_raw") or ""),
        reference=row.get("reference") or row.get("item_ref"),
        supplier_name=row.get("supplier_name") or row.get("fournisseur_nom"),
        brand=row.get("marque") or row.get("brand"),
        category=row.get("categorie") or row.get("category") or row.get("section_name"),
        unit=row.get("unite") or row.get("unit") or row.get("unit_code"),
        price=price_float,
        currency=row.get("devise") or row.get("currency_code"),
        availability=row.get("availability") or row.get("stock"),
        score=score,
        match_reasons=reasons,
        source_type=str(row.get("source_type") or "supplier_product"),
        raw=_trusted_raw(row),
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _trusted_raw(row: dict[str, Any]) -> dict[str, Any]:
    raw = {key: _jsonable(value) for key, value in row.items() if key != "specifications"}
    specs = row.get("specifications")
    parsed_specs: Any = specs
    if isinstance(specs, str) and specs.strip():
        try:
            parsed_specs = json.loads(specs)
        except Exception:
            parsed_specs = {"specifications": specs}
    if isinstance(parsed_specs, dict):
        context = " ".join(str(row.get(key) or "") for key in ("designation", "reference", "supplier_name", "marque"))
        trusted, _ = filter_trusted_spec_dict(parsed_specs, context_text=context)
        if trusted:
            raw["specifications"] = trusted
    return raw
