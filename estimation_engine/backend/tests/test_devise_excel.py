from pathlib import Path

import openpyxl

from app.extractors.devise_excel import _extract_generic_excel, extract_devise_excel
from app.repo_unified import _infer_line_type
from app.pipeline.quality import is_junk_row


def test_blank_description_header_dpgf_rows_are_preserved(tmp_path: Path):
    path = tmp_path / "dpgf_lot_01.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append([None, None, None, None, None, None])
    sheet.append([None, None, "U", "Quantité indicative", "Prix en €", "Total en €"])
    sheet.append(["1", "Préparations", None, None, None, None])
    sheet.append(["1 1", "Dessouchage d'arbre", "U", 1, None, 0])
    sheet.append(["3", "Terrassements", None, None, None, None])
    sheet.append(["3 1", "Décapage des sols", "M2", 230, None, 0])
    workbook.save(path)

    result = _extract_generic_excel(path)

    assert len(result["lignes"]) == 2
    assert result["lignes"][0]["designation"].endswith("Dessouchage d'arbre")
    assert result["lignes"][0]["unite"] == "U"
    assert result["lignes"][0]["quantite"] == 1
    assert result["lignes"][0]["prix_unitaire_ht"] is None
    assert result["lignes"][0]["sheet_name"] == "Sheet"
    assert result["lignes"][0]["row_no"] == 4
    assert result["lignes"][0]["cell_range"] == "A4:F4"
    assert result["lignes"][1]["unite"] == "M²"
    assert result["lignes"][1]["quantite"] == 230


def test_blank_quantity_schedule_rows_are_preserved_for_review(tmp_path: Path):
    path = tmp_path / "legacy_dpgf_schedule.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Référence", "Désignation", "Unité", "Quantité", "Prix unitaire", "Total"])
    sheet.append(["A-1", "Installation de chantier", "ENS", None, None, 0])
    workbook.save(path)

    result = _extract_generic_excel(path)

    assert len(result["lignes"]) == 1
    assert result["lignes"][0]["designation"] == "Installation de chantier"
    assert result["lignes"][0]["unite"] == "ENS"
    assert result["lignes"][0]["quantite"] is None
    assert result["lignes"][0]["prix_unitaire_ht"] is None


def test_blank_quantity_schedule_row_is_a_product_not_a_note():
    assert _infer_line_type(
        {
            "designation": "Installation de chantier",
            "unite": "ENS",
            "quantite": None,
            "prix_unitaire_ht": None,
            "montant_ht": None,
            "source_file": "legacy_dpgf_schedule.xls",
        }
    ) == "product"


def test_junk_page_filter_does_not_reject_decapage():
    assert is_junk_row("Décapage des sols") is False
    assert is_junk_row("Page 1") is True


def test_public_excel_extractor_preserves_source_coordinates(tmp_path: Path):
    path = tmp_path / "coordinates.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "BPU"
    sheet.append(["Référence", "Désignation", "Unité", "Quantité", "Prix unitaire", "Total"])
    sheet.append(["A-1", "Panneau de chantier", "U", 2, 100, 200])
    workbook.save(path)

    result = extract_devise_excel(path)

    line = result["lignes"][0]
    assert line["sheet_name"] == "BPU"
    assert line["row_no"] == 2
    assert line["cell_range"] == "A2:F2"
