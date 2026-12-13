"""Extract fournisseur + product catalogue rows from Excel / CSV files.

Supports:
  - Excel files (.xlsx, .xls, .xlsm) with one or more sheets
  - CSV files (auto-detected encoding + delimiter)
  - Mixed files: if a sheet looks like contact info, extract fournisseur
    metadata; if it looks like a product list, extract produits.

Returns a structured dict ready for repo_unified.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

import openpyxl

from .normalizer import (
    clean_str,
    detect_category,
    map_columns,
    normalize_text,
    normalize_unit,
    parse_float,
)

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_fournisseur_excel(
    file_path: Path,
) -> dict[str, Any]:
    """Parse an Excel/CSV catalogue and return:
    {
        "fournisseur": { nom, siret, adresse, ... },
        "produits": [ { designation, reference, prix_unitaire_ht, ... }, ... ]
    }
    """
    suffix = file_path.suffix.lower()
    if suffix in {".xls", ".xlsx", ".xlsm"}:
        return _parse_workbook(file_path)
    if suffix == ".csv":
        return _parse_csv(file_path)
    raise ValueError(f"Format de fichier non supporté: {suffix}")


# ---------------------------------------------------------------------------
# Excel workbook
# ---------------------------------------------------------------------------

_CONTACT_FIELDS = {
    "ref_fournisseur": ("ref fournisseur", "référence fournisseur", "reference fournisseur",
                        "code fournisseur", "n° fournisseur", "num fournisseur",
                        "vendor code", "code vendeur", "identifiant fournisseur",
                        "ref. catalogue", "réf. catalogue", "numero fournisseur"),
    "siret": ("siret", "siren", "n° siret"),
    "adresse": ("adresse", "adresse postale", "rue"),
    "ville": ("ville", "commune"),
    "code_postal": ("code postal", "cp"),
    "telephone": ("telephone", "téléphone", "tel", "tél"),
    "email": ("email", "e-mail", "mail", "courriel"),
    "site_web": ("site", "site web", "url", "www"),
    "domaines": ("activite", "activité", "domaine", "specialite", "spécialité"),
}


def _extract_workbook_metadata(wb: openpyxl.Workbook) -> dict[str, Any]:
    """Read openpyxl workbook properties for supplier reference and identity fields.

    Excel files frequently store the catalog reference / supplier code in the
    document properties (Title, Subject, Keywords, Description) rather than
    in any cell — which is why it was never found by cell scanning alone.
    """
    meta: dict[str, Any] = {}
    props = getattr(wb, "properties", None)
    if props is None:
        return meta

    title = clean_str(getattr(props, "title", None))
    subject = clean_str(getattr(props, "subject", None))
    keywords = clean_str(getattr(props, "keywords", None))
    description = clean_str(getattr(props, "description", None))
    creator = clean_str(getattr(props, "creator", None))
    company = clean_str(getattr(props, "company", None))

    # Supplier name: prefer company, fall back to creator / title
    if company:
        meta["nom"] = company
    elif title:
        meta["nom"] = title

    # ref_fournisseur: look in keywords, subject, description for a ref-like pattern
    ref_candidates = " | ".join(filter(None, [keywords, subject, description]))
    if ref_candidates:
        # Try to find an explicit ref pattern (e.g. "REF: CF-001", "N°: 12345")
        ref_match = re.search(
            r"(?:ref(?:érence)?|réf\.?|code|n°|id|vendor)\s*[:\-–]?\s*([A-Z0-9][A-Z0-9\-_./]{1,30})",
            ref_candidates,
            re.IGNORECASE,
        )
        if ref_match:
            meta["ref_fournisseur"] = ref_match.group(1).strip()
        else:
            # Fall back: store the whole keywords/subject string as ref hint
            meta["ref_fournisseur"] = ref_candidates[:120]

    return meta


def _parse_workbook(file_path: Path) -> dict[str, Any]:
    wb = openpyxl.load_workbook(file_path, read_only=False, data_only=True)
    fournisseur: dict[str, Any] = {}
    all_produits: list[dict[str, Any]] = []

    # Extract document-level metadata first — this is where ref_fournisseur hides
    doc_meta = _extract_workbook_metadata(wb)
    fournisseur.update({k: v for k, v in doc_meta.items() if v is not None})

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue

        # Try to detect if this sheet contains fournisseur contact info
        contact = _try_extract_contact(rows)
        if contact:
            fournisseur.update({k: v for k, v in contact.items() if v is not None})

        # Try to detect a product table
        produits = _try_extract_products(rows)
        all_produits.extend(produits)

    wb.close()

    warnings = []
    if not fournisseur.get("nom"):
        fournisseur["nom"] = None
        warnings.append("Supplier name not found")
    if not fournisseur.get("ref_fournisseur"):
        warnings.append("ref_fournisseur not found in workbook metadata or cell content")

    for field in ["nom", "ref_fournisseur", "siret", "adresse", "ville", "code_postal",
                  "telephone", "email", "site_web", "domaines"]:
        if field not in fournisseur:
            fournisseur[field] = None if field != "domaines" else []

    fournisseur["parse_warnings"] = "; ".join(warnings)
    return {"fournisseur": fournisseur, "produits": all_produits}


def _try_extract_contact(rows: list[tuple]) -> dict[str, Any] | None:
    """Look for key:value pairs in the first ~30 rows."""
    contact: dict[str, Any] = {}
    for row in rows[:30]:
        cells = [clean_str(c) for c in row if clean_str(c)]
        if len(cells) < 2:
            continue
        key_raw = cells[0]
        value_raw = " ".join(cells[1:])
        norm_key = normalize_text(key_raw)
        for field, hints in _CONTACT_FIELDS.items():
            if any(h in norm_key for h in hints):
                contact[field] = value_raw
                break
        # Also try to catch company name in first cell if it looks like a header
        if "nom" not in contact and any(
            kw in norm_key for kw in ("raison sociale", "societe", "société", "entreprise", "fournisseur", "company")
        ):
            contact["nom"] = value_raw
        # Catch ref_fournisseur when it appears inline in the sheet body
        if "ref_fournisseur" not in contact and any(
            kw in norm_key for kw in ("ref fournisseur", "reference fournisseur", "code fournisseur",
                                       "n° fournisseur", "vendor code", "identifiant fournisseur",
                                       "ref. catalogue", "numero fournisseur")
        ):
            contact["ref_fournisseur"] = value_raw
    return contact if contact else None


def _try_extract_products(rows: list[tuple]) -> list[dict[str, Any]]:
    """Detect a header row and extract product rows below it."""
    header_idx = _find_header_row(rows)
    if header_idx is None:
        return []

    headers = [str(c or "").strip() for c in rows[header_idx]]
    col_map = map_columns(headers)

    if "designation" not in col_map:
        return []

    produits: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        cells = list(row)
        if all(c is None or str(c).strip() == "" for c in cells):
            continue
        designation = clean_str(_cell(cells, col_map.get("designation")))
        if not designation:
            continue
        # Skip rows that look like totals or section headers
        if _is_section_header(designation):
            continue

        pu = parse_float(_cell(cells, col_map.get("prix_unitaire_ht")))
        remise = parse_float(_cell(cells, col_map.get("remise_pct")))
        unite = normalize_unit(clean_str(_cell(cells, col_map.get("unite"))))
        devise = clean_str(_cell(cells, col_map.get("devise")))
        price_type = clean_str(_cell(cells, col_map.get("price_type")))
        source_url = clean_str(_cell(cells, col_map.get("source_url")))
        categorie = clean_str(_cell(cells, col_map.get("categorie"))) or detect_category(designation)
        specifications = _parse_specifications(_cell(cells, col_map.get("specifications")))

        details = {"source_url": source_url} if source_url else None

        produits.append({
            "reference": clean_str(_cell(cells, col_map.get("reference"))),
            "designation": designation,
            "marque": clean_str(_cell(cells, col_map.get("marque"))),
            "categorie": categorie,
            "unite": unite,
            "prix_unitaire_ht": pu,
            "remise_pct": remise,
            "devise": devise,
            "price_type": price_type,
            "specifications": specifications,
            "details": details,
        })
    return produits


def _parse_specifications(value: Any) -> dict[str, Any] | None:
    """Parse an optional catalogue specification cell without inventing fields.

    Seed/catalogue CSVs use JSON objects so technical evidence survives import
    into the product catalogue. A small ``key=value; ...`` fallback is useful
    for human-maintained spreadsheets; unparseable free text is deliberately
    ignored rather than treated as structured evidence.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        return value or None
    text = clean_str(value)
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed or None

    pairs: dict[str, str] = {}
    for part in re.split(r"\s*[;|]\s*", text):
        if "=" not in part:
            continue
        key, raw_value = (piece.strip() for piece in part.split("=", 1))
        if key and raw_value:
            pairs[key] = raw_value
    return pairs or None


def _find_header_row(rows: list[tuple]) -> int | None:
    """Return index of the row that best looks like a column header."""
    best_score = 0
    best_idx: int | None = None
    header_keywords = {
        "designation", "désignation", "reference", "réf", "prix",
        "marque", "unite", "unité", "quantite", "montant",
        "description", "libellé", "libelle", "article",
    }
    for i, row in enumerate(rows[:30]):
        cells = [normalize_text(str(c)) for c in row if c is not None and str(c).strip()]
        score = sum(1 for c in cells if any(kw in c for kw in header_keywords))
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx if best_score >= 2 else None


def _cell(cells: list[Any], idx: int | None) -> Any:
    if idx is None or idx >= len(cells):
        return None
    return cells[idx]


def _is_section_header(text: str) -> bool:
    norm = normalize_text(text)
    markers = (
        "total", "sous-total", "sous total", "montant total",
        "tva", "ht", "ttc", "net à payer",
        "chapitre", "section", "lot ",
    )
    return any(norm.startswith(m) or norm == m for m in markers) and len(norm) < 40


def _guess_name_from_path(path: Path) -> str:
    stem = path.stem
    # Remove common suffixes like _catalogue, _tarif, _2024
    stem = re.sub(r"[_\-](catalogue|tarif|prix|tarifs|\d{4}).*", "", stem, flags=re.IGNORECASE)
    return re.sub(r"[_\-]+", " ", stem).strip().title()


# ---------------------------------------------------------------------------
# CSV files
# ---------------------------------------------------------------------------

_ENCODINGS = ("utf-8-sig", "utf-8", "latin-1", "cp1252")


def _parse_csv(file_path: Path) -> dict[str, Any]:
    raw = file_path.read_bytes()
    text = None
    for enc in _ENCODINGS:
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Impossible de décoder le fichier CSV (encodages testés: utf-8, latin-1, cp1252).")

    # Detect delimiter
    sample = text[:4096]
    delimiters = [";", ",", "\t", "|"]
    delimiter = max(delimiters, key=lambda d: sample.count(d))

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [tuple(row) for row in reader]

    fournisseur: dict[str, Any] = {"nom": _guess_name_from_path(file_path)}
    produits = _try_extract_products(rows)
    return {"fournisseur": fournisseur, "produits": produits}
