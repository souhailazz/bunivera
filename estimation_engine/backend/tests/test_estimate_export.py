from openpyxl import load_workbook

from app.exporters.estimate_xlsx import build_estimate_workbook


def test_estimate_workbook_preserves_provenance_and_unresolved_rows(tmp_path):
    workbook = build_estimate_workbook(
        {"project_id": 4, "name": "AO validation"},
        {
            "estimate_id": "estimate-1",
            "project_id": 4,
            "status": "preliminary",
            "target_currency": "MAD",
            "price_coverage": 0.5,
            "warnings_json": ["unresolved lines remain"],
            "unpriced_reason_counts": {"no_catalogue_match": 1},
            "lines": [
                {
                    "designation": "Câble réseau CAT6A F/FTP",
                    "quantity": 10,
                    "unit_code": "m",
                    "supplier_id": "CVS Distribution Maroc",
                    "product_id": "RL-CAT6AF/FTP",
                    "unit_price_ht": 6.2,
                    "currency": "MAD",
                    "line_total_ht": 62,
                    "automation_status": "auto_priced",
                    "price_basis": "supplier_listed_ht",
                    "match_score": 88,
                    "match_reasons": ["dimension match"],
                    "warnings_json": [],
                    "source_file": "catalogue.csv",
                    "source_page": 4,
                    "source_row": 12,
                    "source_sheet": "Catalogue",
                    "source_cell_range": "A12:H12",
                    "source_evidence": "Câble réseau CAT6A F/FTP | 6,20 MAD HT",
                    "source_url": "https://cvsdistribution.ma/product",
                },
                {
                    "designation": "Membrane bitumineuse 4 mm",
                    "quantity": 20,
                    "unit_code": "m2",
                    "automation_status": "needs_review",
                    "warnings_json": ["price_basis_unverified"],
                },
            ],
        },
    )
    target = tmp_path / "estimate.xlsx"
    workbook.save(target)

    sheet = load_workbook(target, data_only=True)["Estimation"]
    headers = [cell.value for cell in sheet[10]]
    assert headers[0] == "Désignation"
    assert headers[9] == "Base prix"
    assert headers[10] == "Périmètre tarifaire"
    assert headers[11] == "Nature prix"
    assert headers[21] == "Alternatives rejetées"
    assert "no_catalogue_match" in str(sheet[8][1].value)
    assert sheet[11][0].value == "Câble réseau CAT6A F/FTP"
    assert sheet[11][9].value == "supplier_listed_ht"
    assert sheet[11][10].value == "supplier_catalogue"
    assert sheet[11][16].value == 4
    assert sheet[11][17].value == 12
    assert sheet[11][18].value == "Catalogue"
    assert sheet[11][19].value == "A12:H12"
    assert sheet[11][20].value == "Câble réseau CAT6A F/FTP | 6,20 MAD HT"
    assert sheet[11][22].value == "https://cvsdistribution.ma/product"
    assert sheet[11][22].hyperlink is not None
    assert sheet[12][5].value is None
    assert sheet[12][14].value == '["price_basis_unverified"]'
