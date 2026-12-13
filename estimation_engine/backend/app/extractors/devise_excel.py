"""Extract devis (historical quote) header + line items from Excel files.

Re-uses the existing bordereau_extractor module when the Excel looks like
a bordereau / DPGF, and falls back to a generic column-detection approach
for plain quote formats.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import openpyxl

from .normalizer import (
    clean_str,
    map_columns,
    normalize_text,
    normalize_unit,
    parse_float,
    extract_inline_attributes,
)
from ..pipeline.quality import (
    classify_line_item,
    is_reviewable_product_line,
    normalize_line_for_commit,
    sanitize_text,
)

# Inject the excel extract module on path
_resolved = Path(__file__).resolve()
_parents = _resolved.parents
try:
    _ROOT = _parents[4]
except IndexError:
    _ROOT = _parents[-1]  # fallback to the highest available parent
_EXCEL_MODULE_ROOT = _ROOT / "excel extract"
if str(_EXCEL_MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(_EXCEL_MODULE_ROOT))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_devise_excel(file_path: Path) -> dict[str, Any]:
    """Parse an Excel devis/DPGF/BPU file.

    Returns:
        {
          "devis": { reference, intitule, client, date_devis, montant_ht,
                     montant_ttc, statut, lot, localisation },
          "lignes": [ { numero_ligne, chapitre, sous_chapitre,
                        designation, marque, unite,
                        quantite, prix_unitaire_ht, montant_ht, tva_pct, remise_pct }, ... ]
        }
    """
    warnings = []
    confidence = 1.0
    extraction_method = None

    try:
        result = _extract_via_bordereau_extractor(file_path)
        extraction_method = "bordereau"
    except Exception as e:
        warnings.append(f"bordereau_extractor failed: {e}")
        result = _extract_generic_excel(file_path)
        extraction_method = "generic"
    else:
        try:
            generic_result = _extract_generic_excel(file_path)
            if len(generic_result.get("lignes") or []) > len(result.get("lignes") or []):
                warnings.append(
                    "generic Excel parser found more product rows "
                    f"({len(generic_result.get('lignes') or [])}) than bordereau parser "
                    f"({len(result.get('lignes') or [])})"
                )
                result = generic_result
                extraction_method = "generic_fallback"
        except Exception as e:
            warnings.append(f"generic Excel fallback failed: {e}")

    devis = result["devis"]
    lignes = result["lignes"]

    # Confidence: penalize for missing critical fields
    critical_fields = ["reference", "intitule", "client", "date_devis", "montant_ht"]
    missing = [f for f in critical_fields if not devis.get(f)]
    if missing:
        confidence -= 0.2 * len(missing)
        warnings.append(f"Missing fields: {', '.join(missing)}")

    # Add parse_warnings and confidence_score
    devis["parse_warnings"] = "; ".join(warnings)
    devis["confidence_score"] = max(0.0, round(confidence, 2))
    devis["extraction_method"] = extraction_method

    # Build flat schema for each line
    file_name = str(file_path.name)
    doc_type = "quote"  # Could be inferred more precisely if needed
    doc_ref = devis.get("reference")
    doc_total_ht = devis.get("montant_ht")
    currency = devis.get("devise") or "MAD"
    date_document = devis.get("date_devis")
    validity_date = devis.get("validity_date")
    projet = devis.get("intitule")
    fournisseur = devis.get("fournisseur") or "Unknown"
    client = devis.get("client")
    confidence_score = devis.get("confidence_score")
    parse_warnings = devis.get("parse_warnings")
    tva_pct = devis.get("tva_pct")
    total_ttc = devis.get("montant_ttc")

    # Compose flat lines
    flat_lines = []
    for idx, lg in enumerate(lignes, 1):
        specs = lg.get("attributes") or []
        specs_dict = {a.get("attribute_name"): a.get("value_number") or a.get("value_text") for a in specs if a.get("attribute_name")}
        flat_lines.append({
            "file": file_name,
            "doc_type": doc_type,
            "date_document": date_document,
            "validity_date": validity_date,
            "projet": projet,
            "fournisseur": fournisseur,
            "client": client,
            "doc_ref": doc_ref,
            "line_number": idx,
            "sheet_name": lg.get("sheet_name"),
            "row_no": lg.get("row_no"),
            "cell_range": lg.get("cell_range"),
            "ref_fournisseur": lg.get("numero_ligne"),
            "designation": lg.get("designation"),
            "brand": lg.get("marque"),
            "category": lg.get("chapitre"),
            "quantite": lg.get("quantite"),
            "unite": lg.get("unite"),
            "prix_unitaire_ht": lg.get("prix_unitaire_ht"),
            "montant_ht": lg.get("montant_ht"),
            "discount_pct": lg.get("remise_pct"),
            "vat_rate": lg.get("vat_rate") or tva_pct,
            "total_ttc": lg.get("montant_ttc") or total_ttc,
            "currency": currency,
            "specs": {
                "power_kw": specs_dict.get("power") or specs_dict.get("power_kw"),
                "dimensions_mm": specs_dict.get("dimensions") or specs_dict.get("dimensions_mm"),
                "flow_rate_m3h": specs_dict.get("flow_rate") or specs_dict.get("flow_rate_m3h"),
                "pressure_pa": specs_dict.get("pressure") or specs_dict.get("pressure_pa"),
            },
            "doc_total_ht": doc_total_ht,
            "confidence_score": confidence_score,
            "parse_warnings": parse_warnings,
        })

    # Compose flat document
    flat_doc = {
        "file": file_name,
        "doc_type": doc_type,
        "date_document": date_document,
        "validity_date": validity_date,
        "projet": projet,
        "fournisseur": fournisseur,
        "client": client,
        "doc_ref": doc_ref,
        "doc_total_ht": doc_total_ht,
        "currency": currency,
        "confidence_score": confidence_score,
        "parse_warnings": parse_warnings,
    }
    return {"devis": flat_doc, "lignes": flat_lines}


# ---------------------------------------------------------------------------
# Strategy 1 — bordereau_extractor (existing module)
# ---------------------------------------------------------------------------


def _extract_via_bordereau_extractor(file_path: Path) -> dict[str, Any]:
    from bordereau_extractor.extractor import extract_workbook  # type: ignore[import]

    result = extract_workbook(input_path=file_path, all_sheets=True, debug=False)

    devis_meta = _guess_devis_meta_from_path(file_path)

    # Compute total from items
    total_ht = 0.0
    lignes: list[dict[str, Any]] = []
    for item in result.items:
        d = item.to_dict()
        if d.get("line_type") != "item":
            continue
        designation = clean_str(d.get("designation"))
        if not designation:
            continue
        qte = parse_float(d.get("quantite"))
        pu = parse_float(d.get("prix_unitaire"))
        montant = parse_float(d.get("montant"))
        if montant is None and qte is not None and pu is not None:
            montant = round(qte * pu, 4)
        if montant:
            total_ht += montant

        row_no = _safe_excel_row_number(d.get("row_index"))
        raw_row = d.get("raw_row") or {}
        lignes.append({
            "sheet_name": clean_str(d.get("sheet_name")),
            "row_no": row_no,
            "cell_range": _row_cell_range(row_no=row_no, cells=[None] * len(raw_row)) if row_no else None,
            "numero_ligne": clean_str(d.get("code_article")),
            "chapitre": clean_str(d.get("chapter")),
            "sous_chapitre": clean_str(d.get("subchapter")),
            "designation": designation,
            "marque": None,
            "unite": normalize_unit(clean_str(d.get("unite"))),
            "quantite": qte,
            "prix_unitaire_ht": pu,
            "montant_ht": montant,
        })

    devis_meta["montant_ht"] = round(total_ht, 2) if total_ht else None
    return {"devis": devis_meta, "lignes": lignes}


# ---------------------------------------------------------------------------
# Strategy 2 — generic column detection
# ---------------------------------------------------------------------------

_HEADER_KEYWORDS_DEVIS = {
    "reference", "réf", "n° devis", "numéro", "objet", "intitulé",
    "client", "maitre", "date", "montant", "total",
}

_CONTACT_HINTS_DEVIS = {
    "client": ("client", "maitre d'ouvrage", "maitre ouvrage", "moa"),
    "intitule": ("objet", "intitulé", "intitule", "projet", "designation du marche"),
    "reference": ("n° devis", "réf devis", "ref devis", "numéro devis", "reference"),
    "lot": ("lot", "lot n°", "tranche"),
    "localisation": ("localisation", "adresse du chantier", "site", "commune"),
    "date_devis": ("date", "date devis", "établi le", "emis le"),
    "fournisseur": ("fournisseur", "vendeur", "supplier", "prestataire", "société", "societe"),
}


def _extract_generic_excel(file_path: Path) -> dict[str, Any]:
    devis_meta = _guess_devis_meta_from_path(file_path)
    all_lignes: list[dict[str, Any]] = []

    suffix = file_path.suffix.lower()
    if suffix == ".xls":
        # openpyxl deliberately rejects legacy BIFF workbooks. xlrd is already
        # a worker dependency and gives the generic parser the same row shape
        # without requiring a conversion step or losing the original file.
        import xlrd

        legacy_wb = xlrd.open_workbook(file_path, on_demand=True)
        sheet_rows = (
            (
                sheet.name,
                [
                    tuple(sheet.row_values(row_idx))
                    for row_idx in range(sheet.nrows)
                ],
            )
            for sheet in legacy_wb.sheets()
        )
    else:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        sheet_rows = (
            (sheet_name, list(wb[sheet_name].iter_rows(values_only=True)))
            for sheet_name in wb.sheetnames
        )

    for sheet_name, rows in sheet_rows:
        if not rows:
            continue

        # Scrape metadata from first 30 rows
        meta = _scrape_metadata(rows[:30])
        for k, v in meta.items():
            if v and not devis_meta.get(k):
                devis_meta[k] = v

        # Detect product table
        lignes = _extract_lignes_from_rows(
            rows,
            source_file=file_path.name,
            sheet_name=sheet_name,
        )
        all_lignes.extend(lignes)

    if suffix == ".xls":
        legacy_wb.release_resources()
    else:
        wb.close()

    # Compute total if not found
    if not devis_meta.get("montant_ht"):
        total = sum(
            lg["montant_ht"]
            for lg in all_lignes
            if lg.get("montant_ht") is not None
        )
        if total:
            devis_meta["montant_ht"] = round(total, 2)

    return {"devis": devis_meta, "lignes": all_lignes}


def _scrape_metadata(rows: list[tuple]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for row in rows:
        cells = [clean_str(c) for c in row if clean_str(c)]
        if len(cells) < 2:
            continue
        key_norm = normalize_text(cells[0])
        value = " ".join(cells[1:])
        for field, hints in _CONTACT_HINTS_DEVIS.items():
            if any(h in key_norm for h in hints) and field not in meta:
                meta[field] = value
                break
    return meta


def _extract_lignes_from_rows(
    rows: list[tuple],
    *,
    source_file: str | None = None,
    sheet_name: str | None = None,
) -> list[dict[str, Any]]:
    header_idx = _find_product_header(rows)
    if header_idx is None:
        return _extract_numeric_tail_rows(
            rows,
            source_file=source_file,
            sheet_name=sheet_name,
        )

    headers = [str(c or "").strip() for c in rows[header_idx]]
    col_map = map_columns(headers)
    if "designation" not in col_map:
        # Some DPGF/BPU workbooks leave the description header blank while
        # retaining explicit unit/quantity/price/total headers. In that
        # layout the description is the column immediately before the first
        # quantitative column; do not discard otherwise valid work rows.
        quantitative_indices = [
            index
            for key in ("unite", "quantite", "prix_unitaire_ht", "montant_ht")
            if (index := col_map.get(key)) is not None
        ]
        if quantitative_indices:
            col_map["designation"] = max(0, min(quantitative_indices) - 1)
        else:
            return _extract_numeric_tail_rows(
                rows,
                source_file=source_file,
                sheet_name=sheet_name,
            )

    # Identify "extra" columns that might be technical attributes
    known_indices = set(col_map.values())
    extra_cols = []
    for i, h in enumerate(headers):
        if i not in known_indices and h.strip():
            extra_cols.append((i, h.strip()))

    lignes: list[dict[str, Any]] = []
    current_chapitre = None
    current_sous_chapitre = None
    last_extra_designation = ""
    schedule_context = normalize_text(
        " ".join(str(value or "") for value in (source_file, sheet_name))
    )
    schedule_markers = (
        "dpgf",
        "bpu",
        "bpde",
        "boq",
        "bordereau",
        "brd des prix",
        "brd_prix",
        "quantitatif",
    )
    for row_idx, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        cells = list(row)
        if all(c is None or str(c).strip() == "" for c in cells):
            continue

        designation = clean_str(_cell(cells, col_map.get("designation")))
        norm = normalize_text(designation or "")

        # Detect chapter / subchapter headers
        if designation and _is_chapter_header(norm, cells, col_map):
            current_chapitre = designation
            current_sous_chapitre = None
            last_extra_designation = ""
            continue
        if designation and _is_subchapter_header(norm, cells, col_map):
            current_sous_chapitre = designation
            last_extra_designation = ""
            continue
        
        # Skip financial totals
        if norm and _is_financial_total(norm):
            continue

        qte = parse_float(_cell(cells, col_map.get("quantite")))
        pu = parse_float(_cell(cells, col_map.get("prix_unitaire_ht")))
        montant = parse_float(_cell(cells, col_map.get("montant_ht")))
        unit_value = normalize_unit(clean_str(_cell(cells, col_map.get("unite"))))
        blank_schedule_row = bool(
            designation
            and unit_value
            and len(designation) >= 8
            and any(marker in schedule_context for marker in schedule_markers)
            and all(value is None or value == 0 for value in (qte, pu, montant))
        )

        # If we have a designation but NO numbers (or zeros), it's either a header 
        # or extra description for the next row. A schedule row with a real
        # unit but blank take-off/price cells is still useful evidence and must
        # reach the quality gate as an explicit review exception.
        if designation and not (qte or pu or montant) and not blank_schedule_row:
            if last_extra_designation:
                last_extra_designation += " " + designation
            else:
                last_extra_designation = designation
            continue

        # If we have numbers (non-zero), or a blank priced-schedule row with a
        # usable unit, process the line.
        if qte or pu or montant or blank_schedule_row:
            full_designation = designation or ""
            if last_extra_designation:
                # If current designation is generic (e.g. "unité", "ml"), replace it or prefix it
                if not full_designation or len(full_designation) < 15:
                    full_designation = last_extra_designation + (" - " + full_designation if full_designation else "")
                else:
                    full_designation = last_extra_designation + " " + full_designation
                last_extra_designation = "" # Reset

            full_designation = sanitize_text(full_designation)
            if not full_designation:
                last_extra_designation = ""
                continue

            # Math verification
            if qte is not None and pu is not None:
                expected = round(qte * pu, 4)
                if montant is None:
                    montant = expected
                elif abs(montant - qte) < 0.001 and abs(pu - 1.0) > 0.01:
                    montant = expected

            # Attributes
            attributes = []
            for col_idx, attr_name in extra_cols:
                val = clean_str(_cell(cells, col_idx))
                if val:
                    attributes.append({
                        "attribute_name": attr_name,
                        "value_text": val,
                    })
            
            # Inline attributes from designation
            inline_attrs = extract_inline_attributes(full_designation)
            attributes.extend(inline_attrs)

            candidate = {
                "file": source_file,
                "sheet_name": sheet_name,
                "row_no": row_idx,
                "cell_range": _row_cell_range(row_no=row_idx, cells=cells),
                "numero_ligne": clean_str(_cell(cells, col_map.get("reference"))),
                "chapitre": current_chapitre,
                "sous_chapitre": current_sous_chapitre,
                "designation": full_designation,
                "marque": clean_str(_cell(cells, col_map.get("marque"))),
                "unite": unit_value,
                "quantite": qte,
                "prix_unitaire_ht": pu,
                "montant_ht": montant,
                "vat_rate": parse_float(_cell(cells, col_map.get("tva_pct") or col_map.get("tva"))),
                "remise_pct": parse_float(_cell(cells, col_map.get("remise_pct") or col_map.get("remise"))),
                "attributes": attributes,
            }
            classification = classify_line_item(candidate)
            if not classification.accepted and not is_reviewable_product_line(classification.line):
                continue
            normalized, issues = normalize_line_for_commit(classification.line)
            if any(issue.startswith(("SHORT_NAME", "BAD_NAME_CHARACTERS")) for issue in issues):
                continue
            lignes.append(normalized)
    fallback_lignes = _extract_numeric_tail_rows(
        rows,
        source_file=source_file,
        sheet_name=sheet_name,
    )
    if len(fallback_lignes) > len(lignes):
        return fallback_lignes
    if fallback_lignes:
        seen = {
            (
                normalize_text(str(line.get("designation") or "")),
                str(line.get("quantite")),
                str(line.get("prix_unitaire_ht")),
                str(line.get("montant_ht")),
            )
            for line in lignes
        }
        for line in fallback_lignes:
            key = (
                normalize_text(str(line.get("designation") or "")),
                str(line.get("quantite")),
                str(line.get("prix_unitaire_ht")),
                str(line.get("montant_ht")),
            )
            if key not in seen:
                lignes.append(line)
                seen.add(key)
    return lignes


_NUMERIC_PIECE_RE = re.compile(r"^\d+(?:[.,]\d+)?$")


def _numeric_piece(value: str) -> bool:
    return bool(_NUMERIC_PIECE_RE.match(value.replace("\u00a0", " ")))


def _parse_grouped_number(parts: list[str]) -> float | None:
    if not parts or not all(_numeric_piece(part) for part in parts):
        return None
    return parse_float(" ".join(parts))


def _best_tail_price_split(numeric_tail: list[str]) -> tuple[float, float, float] | None:
    best: tuple[float, float, float, float] | None = None
    tail = numeric_tail[-8:]
    for qty_end in range(1, min(3, len(tail) - 1) + 1):
        qty = _parse_grouped_number(tail[:qty_end])
        if qty is None or qty <= 0 or qty > 10000:
            continue
        for pu_end in range(qty_end + 1, len(tail)):
            pu = _parse_grouped_number(tail[qty_end:pu_end])
            total = _parse_grouped_number(tail[pu_end:])
            if pu is None or total is None or pu < 0 or total < 0:
                continue
            error = abs(qty * pu - total)
            if error <= max(5.0, abs(total) * 0.03):
                candidate = (error, qty, pu, total)
                if best is None or candidate < best:
                    best = candidate
    if best is None:
        return None
    _, qty, pu, total = best
    return qty, pu, total


def _looks_like_product_text(value: str) -> bool:
    norm = normalize_text(value)
    return bool(
        len(value.strip()) >= 6
        and not _is_financial_total(norm)
        and (
            re.search(r"\b[A-Z0-9]{3,}[-/][A-Z0-9-]{2,}\b", value)
            or re.search(r"\b(?:pompe|split|cta|clapet|caisson|lavabo|wc|tube|vanne|filtre|extincteur|ria|mitigeur|robinet|gaine|rooftop|easyvec|protectone|vrf|poteau|coffret|bac|pelle|co2|grille|diffuseur|ventilateur|module|isolation)\b", norm)
            or re.search(r"\b\d+(?:[,.]\d+)?\s*(?:kw|m3/h|m³/h|mm|pa|dn)\b", norm)
        )
    )


def _extract_numeric_tail_rows(
    rows: list[tuple],
    *,
    source_file: str | None = None,
    sheet_name: str | None = None,
) -> list[dict[str, Any]]:
    lignes: list[dict[str, Any]] = []
    current_chapitre: str | None = None
    pending_designation: str | None = None
    for row_no, row in enumerate(rows, start=1):
        raw_cells = [clean_str(cell) for cell in row if clean_str(cell)]
        cells = [cell for cell in raw_cells if cell]
        if not cells:
            continue
        joined = " ".join(str(cell) for cell in cells)
        norm = normalize_text(joined)
        if _is_financial_total(norm) or "total ht" in norm or "net a payer" in norm:
            continue
        if (
            len(cells) <= 3
            and not any(parse_float(cell) for cell in cells[1:])
            and joined.isupper()
            and len(joined) <= 120
        ):
            current_chapitre = joined
            pending_designation = joined if _looks_like_product_text(joined) else None
            continue

        qte = pu = montant = None
        designation_cells = cells
        if len(cells) >= 4:
            for qty_idx in range(max(0, len(cells) - 6), len(cells) - 2):
                qty_candidate = parse_float(cells[qty_idx])
                pu_candidate = parse_float(cells[qty_idx + 1])
                total_candidate = parse_float(cells[qty_idx + 2])
                if qty_candidate is None or pu_candidate is None or total_candidate is None:
                    continue
                if abs(qty_candidate * pu_candidate - total_candidate) <= max(5.0, abs(total_candidate) * 0.03):
                    qte, pu, montant = qty_candidate, pu_candidate, total_candidate
                    designation_cells = cells[:qty_idx]
                    break

        if qte is None:
            tokens = joined.split()
            numeric_tail: list[str] = []
            idx = len(tokens) - 1
            while idx >= 0 and _numeric_piece(tokens[idx]):
                numeric_tail.insert(0, tokens[idx])
                idx -= 1
            split = _best_tail_price_split(numeric_tail) if len(numeric_tail) >= 3 else None
            if split is None:
                if _looks_like_product_text(joined) and len(joined) <= 180:
                    pending_designation = joined
                continue
            qte, pu, montant = split
            designation_cells = [" ".join(tokens[: idx + 1])]

        designation = sanitize_text(" ".join(designation_cells))
        if pending_designation and (not designation or len(designation) < 15):
            designation = sanitize_text(f"{pending_designation} {designation or ''}")
        pending_designation = None
        if not designation or not _looks_like_product_text(designation):
            continue
        candidate = {
            "file": source_file,
            "sheet_name": sheet_name,
            "row_no": row_no,
            "cell_range": _row_cell_range(row_no=row_no, cells=row),
            "numero_ligne": None,
            "chapitre": current_chapitre,
            "sous_chapitre": None,
            "designation": designation,
            "marque": None,
            "unite": "U",
            "quantite": qte,
            "prix_unitaire_ht": pu,
            "montant_ht": montant,
            "attributes": extract_inline_attributes(designation),
        }
        classification = classify_line_item(candidate)
        if not classification.accepted and not is_reviewable_product_line(classification.line):
            continue
        normalized, issues = normalize_line_for_commit(classification.line)
        if any(issue.startswith(("SHORT_NAME", "BAD_NAME_CHARACTERS")) for issue in issues):
            continue
        lignes.append(normalized)
    return _dedupe_lignes(lignes)


def _safe_excel_row_number(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _excel_column_name(index: int) -> str:
    """Return a one-based Excel column label for a zero-based index."""
    number = max(0, int(index)) + 1
    label = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        label = chr(65 + remainder) + label
    return label


def _row_cell_range(*, row_no: int, cells: list[Any] | tuple[Any, ...]) -> str | None:
    if row_no <= 0 or not cells:
        return None
    last_index = len(cells) - 1
    return f"A{row_no}:{_excel_column_name(last_index)}{row_no}"


def _dedupe_lignes(lignes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for line in lignes:
        key = (
            normalize_text(str(line.get("designation") or "")),
            str(line.get("quantite")),
            str(line.get("prix_unitaire_ht")),
            str(line.get("montant_ht")),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique


def _find_product_header(rows: list[tuple]) -> int | None:
    product_keywords = {
        "designation", "désignation", "description", "libellé", "libelle",
        "quantite", "quantité", "prix", "montant", "unite",
    }
    best_score, best_idx = 0, None
    for i, row in enumerate(rows[:200]):
        cells = [normalize_text(str(c)) for c in row if c is not None and str(c).strip()]
        score = sum(1 for c in cells if any(kw in c for kw in product_keywords))
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx if best_score >= 2 else None


def _cell(cells: list[Any], idx: int | None) -> Any:
    if idx is None or idx >= len(cells):
        return None
    return cells[idx]


def _is_chapter_header(norm: str, cells: list[Any], col_map: dict[str, int]) -> bool:
    # A chapter header usually has no quantity, no price, and is a bold-ish text
    if col_map.get("quantite") and _cell(cells, col_map.get("quantite")) is not None:
        return False
    return bool(re.match(r"^\d+[\.\-]\s", norm) or norm.startswith("chapitre") or norm.startswith("lot"))


def _is_subchapter_header(norm: str, cells: list[Any], col_map: dict[str, int]) -> bool:
    if col_map.get("quantite") and _cell(cells, col_map.get("quantite")) is not None:
        return False
    return bool(re.match(r"^\d+\.\d+[\s\.]", norm))


def _is_financial_total(norm: str) -> bool:
    markers = ("total", "sous-total", "sous total", "tva", "net a payer", "net à payer", "a reporter")
    return any(norm.startswith(m) for m in markers) and len(norm) < 60


def _guess_devis_meta_from_path(file_path: Path) -> dict[str, Any]:
    return {
        "reference": None,
        "intitule": re.sub(r"[_\-]+", " ", file_path.stem).strip(),
        "client": None,
        "date_devis": None,
        "montant_ht": None,
        "montant_ttc": None,
        "statut": "archivé",
        "lot": None,
        "localisation": None,
        "notes": None,
    }
