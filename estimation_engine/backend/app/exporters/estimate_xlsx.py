from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..storage import exports_root, slugify


HEADERS = [
    "Désignation",
    "Quantité",
    "Unité",
    "Fournisseur",
    "Produit",
    "PU HT",
    "Devise",
    "Total HT",
    "État",
    "Base prix",
    "Périmètre tarifaire",
    "Nature prix",
    "Score",
    "Raisons du matching",
    "Avertissements",
    "Fichier source",
    "Page source",
    "Ligne source",
    "Feuille source",
    "Plage source",
    "Preuve source",
    "Alternatives rejetées",
    "Source prix",
    "Validité prix source",
    "Prix source HT",
    "Unité prix source",
    "Facteur conversion",
    "Note conversion",
]


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
    return str(value)


def _safe_number(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return _as_text(value)


def _pricing_scope(line: dict[str, Any]) -> str:
    explicit = str(line.get("pricing_scope") or "").strip()
    if explicit:
        return explicit
    if str(line.get("price_basis") or "").strip() == "historical_quote_ht":
        return "historical_quote_ratebook"
    if str(line.get("automation_status") or "").strip() == "review_approved":
        return "approved_supplier_selection"
    if line.get("price_basis"):
        return "supplier_catalogue"
    return ""


def _style_sheet(sheet, header_row: int, data_start_row: int) -> None:
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    for cell in sheet[header_row]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in sheet.iter_rows(min_row=data_start_row, max_row=sheet.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        status = str(row[8].value or "")
        if status != "auto_priced":
            for cell in row:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
        else:
            row[8].fill = PatternFill("solid", fgColor="E2F0D9")
    widths = [42, 12, 10, 24, 26, 12, 10, 14, 18, 24, 28, 20, 10, 42, 42, 32, 12, 12, 16, 18, 58, 48, 58, 16, 14, 16, 16, 48]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[header_row].height = 30


def build_estimate_workbook(project: dict[str, Any], estimate: dict[str, Any]) -> Workbook:
    """Build a preliminary estimate workbook without inventing unresolved values."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Estimation"

    global_warnings = estimate.get("warnings") or estimate.get("warnings_json") or []
    unpriced_reasons = estimate.get("unpriced_reason_counts") or {}
    if unpriced_reasons:
        reason_text = "Raisons lignes non tarifées: " + _as_text(unpriced_reasons)
        global_warnings = [*global_warnings, reason_text]

    metadata = [
        ("Bunivera", "Estimation préliminaire traçable"),
        ("Projet", _as_text(project.get("name") or project.get("project_id") or "")),
        ("ID projet", _as_text(project.get("project_id") or estimate.get("project_id") or "")),
        ("Généré le", datetime.now(timezone.utc).isoformat()),
        ("Statut", _as_text(estimate.get("status") or "preliminary")),
        ("Devise cible", _as_text(estimate.get("currency") or estimate.get("target_currency") or "")),
        ("Couverture prix", _as_text(estimate.get("price_coverage") or 0)),
        ("Avertissements globaux", _as_text(global_warnings)),
    ]
    for row_index, (label, value) in enumerate(metadata, start=1):
        sheet.cell(row=row_index, column=1, value=label).font = Font(bold=True)
        sheet.cell(row=row_index, column=2, value=value)

    start_row = len(metadata) + 2
    for column_index, header in enumerate(HEADERS, start=1):
        sheet.cell(row=start_row, column=column_index, value=header)

    for row_index, line in enumerate(estimate.get("lines") or [], start=start_row + 1):
        values = [
            _as_text(line.get("designation")),
            _safe_number(line.get("quantity")),
            _as_text(line.get("unit_code")),
            _as_text(line.get("supplier_id")),
            _as_text(line.get("product_id")),
            _safe_number(line.get("unit_price_ht")),
            _as_text(line.get("currency") or estimate.get("currency") or estimate.get("target_currency")),
            _safe_number(line.get("line_total_ht")),
            _as_text(line.get("automation_status") or "needs_review"),
            _as_text(line.get("price_basis")),
            _pricing_scope(line),
            _as_text(line.get("pricing_kind")),
            _safe_number(line.get("match_score")),
            _as_text(line.get("match_reasons")),
            _as_text(line.get("warnings") or line.get("warnings_json")),
            _as_text(line.get("source_file")),
            _safe_number(line.get("source_page")),
            _safe_number(line.get("source_row")),
            _as_text(line.get("source_sheet")),
            _as_text(line.get("source_cell_range")),
            _as_text(line.get("source_evidence")),
            _as_text(line.get("candidate_alternatives") or line.get("candidate_alternatives_json")),
            _as_text(line.get("source_url")),
            _as_text(line.get("price_valid_until")),
            _safe_number(line.get("source_price_ht")),
            _as_text(line.get("source_price_unit")),
            _safe_number(line.get("conversion_factor")),
            _as_text(line.get("conversion_note")),
        ]
        for column_index, value in enumerate(values, start=1):
            cell = sheet.cell(row=row_index, column=column_index, value=value)
            if column_index in {6, 8, 11} and isinstance(value, float):
                cell.number_format = "0.00"
        source_cell = sheet.cell(row=row_index, column=23)
        if source_cell.value and str(source_cell.value).startswith(("http://", "https://")):
            source_cell.hyperlink = str(source_cell.value)
            source_cell.style = "Hyperlink"

    # The detailed table starts below the metadata; keep the title/metadata readable.
    _style_sheet(sheet, start_row, start_row + 1)
    sheet.auto_filter.ref = f"A{start_row}:{get_column_letter(len(HEADERS))}{max(start_row, sheet.max_row)}"
    sheet.freeze_panes = f"A{start_row + 1}"
    sheet.cell(row=start_row - 1, column=1, value="Lignes d'estimation").font = Font(bold=True, size=12)
    return workbook


def write_estimate_xlsx(project: dict[str, Any], estimate: dict[str, Any]) -> Path:
    project_id = project.get("project_id") or estimate.get("project_id") or "project"
    estimate_id = estimate.get("estimate_id") or "latest"
    target = exports_root() / f"bunivera-estimate-{slugify(str(project_id))}-{slugify(str(estimate_id))}.xlsx"
    workbook = build_estimate_workbook(project, estimate)
    workbook.save(target)
    return target
