"""Public material-price references with explicit non-automatic semantics."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from psycopg.types.json import Json

from ..db import get_connection
from ..search.normalizer import normalize_search_text


SOURCE_DATASET = "CITURBAREA Morocco construction-material price references"
SOURCE_URL = "https://citurbarea.com/donnees/prix-materiaux-maroc.json"
SOURCE_PAGE = "https://citurbarea.com/donnees/prix-materiaux-maroc"
LICENSE_NAME = "CC BY 4.0"
ATTRIBUTION = "CITURBAREA (citurbarea.com)"

REFERENCE_STOPWORDS = {
    "avec", "dans", "pour", "sera", "sont", "doit", "de", "des", "du",
    "une", "un", "les", "la", "le", "et", "en", "au", "aux", "sur",
    "par", "ou", "a", "d", "y", "compris", "tout", "toute", "toutes",
    "tous", "prix", "construction", "fourniture", "pose", "type", "m",
    "mm", "m2", "m3", "unite", "unites", "epaisseur", "dimension",
    "dimensions", "precise", "precisee", "non", "forme", "formes", "form",
    "dallage", "dallages", "dallag", "sol", "sols",
}


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _record_id(source_version: str, reference_code: str) -> str:
    safe_version = re.sub(r"[^a-zA-Z0-9._-]+", "-", source_version or "unknown")
    safe_reference = re.sub(r"[^a-zA-Z0-9._-]+", "-", reference_code)
    return f"citurbarea:{safe_version}:{safe_reference}"[:240]


def _reference_tokens(value: Any) -> set[str]:
    return {
        token
        for token in normalize_search_text(value).split()
        if len(token) >= 3
        and token not in REFERENCE_STOPWORDS
        and re.fullmatch(r"\d+(?:\.\d+)?", token) is None
    }


def parse_payload(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Validate the published JSON while preserving evidence tiers."""
    if not isinstance(payload, dict):
        raise ValueError("public material payload must be an object")
    license_info = payload.get("licence")
    license_name = str(license_info.get("nom") if isinstance(license_info, dict) else "")
    if "CC BY 4.0" not in license_name.upper():
        raise ValueError("public material payload does not declare the expected CC BY 4.0 licence")
    version = _text(payload.get("version")) or "unknown"
    references = payload.get("references")
    if not isinstance(references, list):
        raise ValueError("public material payload has no references array")

    rows: list[dict[str, Any]] = []
    for raw in references:
        if not isinstance(raw, dict):
            continue
        reference = _text(raw.get("reference"))
        name = _text(raw.get("nom"))
        evidence = (_text(raw.get("niveau_preuve")) or "unknown").lower()
        median = _decimal(raw.get("prix_ht_median"))
        if not reference or not name or median is None or median <= 0:
            continue
        if evidence not in {"observe", "observé", "indicatif", "estime", "estimé", "unknown"}:
            evidence = "unknown"
        normalized_evidence = {
            "observé": "observed",
            "observe": "observed",
            "estimé": "estimated",
            "estime": "estimated",
        }.get(evidence, evidence)
        rows.append(
            {
                "material_id": _record_id(version, reference),
                "source_version": version,
                "reference_code": reference,
                "name": name,
                "normalized_name": normalize_search_text(f"{name} {_text(raw.get('famille')) or ''}"),
                "family": _text(raw.get("famille")),
                "sales_unit": _text(raw.get("unite_vente")),
                "reference_unit": _text(raw.get("unite_reference")),
                "quantity_per_sale_unit": _decimal(raw.get("quantite_par_unite_vente")),
                "price_ht_min": _decimal(raw.get("prix_ht_min")),
                "price_ht_median": median,
                "price_ht_max": _decimal(raw.get("prix_ht_max")),
                "currency": _text(raw.get("devise")) or "MAD",
                "zone_base": _text(raw.get("zone_base")),
                "evidence_level": normalized_evidence,
                "reliability": _text(raw.get("fiabilite")),
                "methodology": _text(raw.get("methode")),
                "observation_count": raw.get("nombre_observations"),
                "supplier_count": raw.get("nombre_fournisseurs"),
                "date_data": _text(raw.get("date_donnee")),
                "date_nature": _text(raw.get("nature_date")),
                "detail_url": _text(raw.get("url_fiche")),
                "raw_record": raw,
            }
        )
    return version, rows


def import_payload(payload: dict[str, Any]) -> dict[str, Any]:
    version, rows = parse_payload(payload)
    with get_connection() as conn:
        for row in rows:
            conn.execute(
                """
                INSERT INTO public_material_benchmarks
                    (material_id, source_dataset, source_url, source_version,
                     license_name, attribution, reference_code, name,
                     normalized_name, family, sales_unit, reference_unit,
                     quantity_per_sale_unit, price_ht_min, price_ht_median,
                     price_ht_max, currency, zone_base, evidence_level,
                     reliability, methodology, observation_count,
                     supplier_count, date_data, date_nature, detail_url,
                     raw_record)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (source_url, source_version, reference_code)
                DO UPDATE SET
                    name = EXCLUDED.name,
                    normalized_name = EXCLUDED.normalized_name,
                    family = EXCLUDED.family,
                    sales_unit = EXCLUDED.sales_unit,
                    reference_unit = EXCLUDED.reference_unit,
                    quantity_per_sale_unit = EXCLUDED.quantity_per_sale_unit,
                    price_ht_min = EXCLUDED.price_ht_min,
                    price_ht_median = EXCLUDED.price_ht_median,
                    price_ht_max = EXCLUDED.price_ht_max,
                    currency = EXCLUDED.currency,
                    zone_base = EXCLUDED.zone_base,
                    evidence_level = EXCLUDED.evidence_level,
                    reliability = EXCLUDED.reliability,
                    methodology = EXCLUDED.methodology,
                    observation_count = EXCLUDED.observation_count,
                    supplier_count = EXCLUDED.supplier_count,
                    date_data = EXCLUDED.date_data,
                    date_nature = EXCLUDED.date_nature,
                    detail_url = EXCLUDED.detail_url,
                    raw_record = EXCLUDED.raw_record,
                    imported_at = NOW()
                """,
                (
                    row["material_id"], SOURCE_DATASET, SOURCE_URL, row["source_version"],
                    LICENSE_NAME, ATTRIBUTION, row["reference_code"], row["name"],
                    row["normalized_name"], row["family"], row["sales_unit"],
                    row["reference_unit"], row["quantity_per_sale_unit"],
                    row["price_ht_min"], row["price_ht_median"], row["price_ht_max"],
                    row["currency"], row["zone_base"], row["evidence_level"],
                    row["reliability"], row["methodology"], row["observation_count"],
                    row["supplier_count"], row["date_data"], row["date_nature"],
                    row["detail_url"], Json(row["raw_record"]),
                ),
            )
        conn.commit()
    return {
        "source_dataset": SOURCE_DATASET,
        "source_url": SOURCE_URL,
        "source_version": version,
        "license": LICENSE_NAME,
        "attribution": ATTRIBUTION,
        "rows_seen": len(payload.get("references") or []),
        "rows_imported": len(rows),
        "automatic_estimator_eligible": False,
        "pricing_role": "public_material_reference_only",
    }


def count_materials() -> int:
    with get_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM public_material_benchmarks").fetchone()[0])


def _evidence_rank(value: str) -> int:
    return {"observed": 3, "indicatif": 2, "estimated": 1}.get(value, 0)


def search_materials(query: str, *, limit: int = 5) -> list[dict[str, Any]]:
    normalized_query = normalize_search_text(query)
    query_tokens = _reference_tokens(normalized_query)
    if not query_tokens:
        return []
    search_tokens = sorted(query_tokens, key=lambda token: (-len(token), token))[:8]
    token_clauses: list[str] = []
    params: list[str] = []
    for token in search_tokens:
        token_clauses.append(
            "(normalized_name ILIKE ? OR family ILIKE ? OR reference_code ILIKE ?)"
        )
        like = f"%{token}%"
        params.extend([like, like, like])
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM public_material_benchmarks WHERE {' OR '.join(token_clauses)} LIMIT 200",
            params,
        ).fetchall()
    candidates: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        item = {key: row[key] for key in row.keys()}
        source_tokens = _reference_tokens(item.get("normalized_name") or "")
        shared = query_tokens & source_tokens
        if not shared:
            family_tokens = _reference_tokens(item.get("family") or "")
            shared = query_tokens & family_tokens
        if not shared:
            continue
        score = len(shared) / max(1, min(len(query_tokens), len(source_tokens)))
        score += _evidence_rank(str(item.get("evidence_level") or "")) * 0.01
        item["score"] = round(score, 4)
        item["pricing_role"] = "public_material_reference_only"
        item["automatic_estimator_eligible"] = False
        item["source_page"] = SOURCE_PAGE
        candidates.append((score, item))
    candidates.sort(key=lambda pair: (-pair[0], str(pair[1].get("name") or "")))
    output: list[dict[str, Any]] = []
    for _, item in candidates[:limit]:
        item.pop("raw_record", None)
        for key in ("price_ht_min", "price_ht_median", "price_ht_max", "quantity_per_sale_unit", "score"):
            if isinstance(item.get(key), Decimal):
                item[key] = float(item[key])
        if hasattr(item.get("imported_at"), "isoformat"):
            item["imported_at"] = item["imported_at"].isoformat()
        output.append(item)
    return output
