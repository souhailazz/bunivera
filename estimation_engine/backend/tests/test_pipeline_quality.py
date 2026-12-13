from decimal import Decimal

import pytest

from app.pipeline.quality import (
    PipelineValidationError,
    classify_line_item,
    infer_supplier_profile,
    is_reviewable_product_line,
    is_unpriced_technical_product_line,
    is_junk_row,
    normalize_line_for_commit,
    parse_numeric_value,
    sanitize_text,
    validate_document_before_commit,
)


@pytest.mark.parametrize(
    "text",
    [
        "les meilleures. 0522",
        "Conseiller technique de vente : H.LAMOUALDI Tel : +212 668",
        "TOTAL NET HT",
        "TOTAL T.T.C 5",
        "0,00 0,00 0,00",
        "dB 63 71 69 60 60",
        "Total Entree dB 60 67 75 74 70",
        "Sortie dB 64 68 77 76 78",
        "1 1058 1378",
        "Devis client N°:",
        "DEVIS N° :",
        "Paiement : Immediat Montant HT 498 426,00",
    ],
)
def test_junk_rows_are_rejected(text):
    assert is_junk_row(text)
    result = classify_line_item({"designation": text, "quantite": 1, "prix_unitaire_ht": 10, "montant_ht": 10})
    assert not result.accepted


def test_name_sanitizer_repairs_pdf_encoding_artifact():
    assert sanitize_text("300 AP0005900R KIT DESAG▄E D62") == "300 AP0005900R KIT DESAGUE D62"


@pytest.mark.parametrize(
    ("raw", "expected", "currency", "unit"),
    [
        ("1 500,00 MAD", Decimal("1500.00"), "MAD", None),
        ("45€/m²", Decimal("45"), "EUR", "m²"),
        ("1.500,25", Decimal("1500.25"), None, None),
        ("1,500.25", Decimal("1500.25"), None, None),
        ("1500.25", Decimal("1500.25"), None, None),
    ],
)
def test_price_parser_formats(raw, expected, currency, unit):
    parsed = parse_numeric_value(raw)
    assert parsed.value == expected
    assert parsed.currency == currency
    assert parsed.unit_suffix == unit


def test_price_parser_rejects_ranges_and_negative_values():
    assert parse_numeric_value("100-200").error == "range"
    assert parse_numeric_value("-4.50").error == "negative"


def test_normalize_line_recomputes_total_and_preserves_raw_total():
    line, issues = normalize_line_for_commit(
        {
            "designation": "Pompe DAB 60149592",
            "quantite": "2",
            "prix_unitaire_ht": "1500,00",
            "montant_ht": "200,00",
        }
    )
    assert line["montant_ht"] == 3000.0
    assert line["raw_extracted_total"] == 200.0
    assert any(issue.startswith("MATH_MISMATCH") for issue in issues)


def test_normalize_line_uses_stored_unit_price_precision_for_total():
    line, issues = normalize_line_for_commit(
        {
            "designation": "Climatisation mono split gainable",
            "quantite": "33",
            "prix_unitaire_ht": "7415.565",
            "montant_ht": "244713.65",
        }
    )
    assert line["prix_unitaire_ht"] == 7415.57
    assert line["montant_ht"] == 244713.81
    assert any(issue.startswith("MATH_MISMATCH") for issue in issues)


def test_unpriced_technical_product_line_is_accepted_without_bad_price():
    raw = {
        "file": "FT SPLIT CIAT.PDF",
        "designation": "FICHE PRODUIT",
        "brand": "Ciat",
        "category": "Fiche technique / étude",
        "quantite": 1,
        "prix_unitaire_ht": None,
        "montant_ht": None,
    }
    classified = classify_line_item(raw, threshold=Decimal("0.50"))
    line, issues = normalize_line_for_commit(classified.line)
    assert classified.accepted
    assert is_unpriced_technical_product_line(line)
    assert line["designation"] == "FT SPLIT CIAT"
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_unpriced_flat_study_report_line_is_accepted():
    raw = {
        "file": "SELECTION ROOFTOP 40KW 50FC040 BA.pdf",
        "doc_type": "study_report",
        "category": "Fiche technique / étude",
        "designation": "SELECTION ROOFTOP 40KW 50FC040 BA",
        "brand": "Carrier",
        "quantite": 1,
        "prix_unitaire_ht": None,
        "montant_ht": None,
    }
    classified = classify_line_item(raw)
    line, issues = normalize_line_for_commit(classified.line)
    assert classified.accepted
    assert is_unpriced_technical_product_line(line)
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_unpriced_fire_safety_filename_product_line_is_accepted():
    raw = {
        "file": "Poteau d'incendie VM.pdf",
        "doc_type": "product_sheet",
        "category": "Fiche technique / étude",
        "designation": "Poteau d'incendie VM",
        "quantite": 1,
        "prix_unitaire_ht": None,
        "montant_ht": None,
    }
    classified = classify_line_item(raw, threshold=Decimal("0.50"))
    line, issues = normalize_line_for_commit(classified.line)
    assert classified.accepted
    assert is_unpriced_technical_product_line(line)
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_unpriced_dpgf_work_row_is_preserved_for_review():
    raw = {
        "file": "fr_744b978b6de5e641_dpgf_dce.xlsx",
        "doc_type": "quote",
        "designation": "Réalisation des travaux",
        "unite": "m2",
        "quantite": 19.3,
        "prix_unitaire_ht": 0,
        "montant_ht": 0,
    }
    classified = classify_line_item(raw)
    line, issues = normalize_line_for_commit(classified.line)
    assert classified.accepted
    assert is_unpriced_technical_product_line(line)
    assert line["quantite"] == 19.3
    assert line["unite"] == "m2"
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_dpgf_row_with_missing_quantity_is_preserved_for_review():
    raw = {
        "file": "fr_hoche_dpgf_estime.xls",
        "doc_type": "quote",
        "designation": "Installation de chantier",
        "unite": "ENS",
        "quantite": None,
        "prix_unitaire_ht": None,
        "montant_ht": 0,
    }

    classified = classify_line_item(raw)
    line, issues = normalize_line_for_commit(classified.line)

    assert classified.accepted
    assert is_reviewable_product_line(line)
    assert line["quantite"] is None
    assert line["unite"] == "ENS"
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_unpriced_bpde_work_row_is_preserved_for_review():
    raw = {
        "file": "ma_f2ab36cf3dbd1424_bpde.xlsx",
        "doc_type": "quote",
        "designation": "DECAPAGE, NIVELLEMENT DU TERRAIN ET EVACUATION",
        "unite": "M2",
        "quantite": 655,
        "prix_unitaire_ht": None,
        "montant_ht": None,
    }
    classified = classify_line_item(raw)
    line, issues = normalize_line_for_commit(classified.line)
    assert classified.accepted
    assert is_unpriced_technical_product_line(line)
    assert line["quantite"] == 655
    assert line["unite"] == "M2"
    assert not any(issue.startswith("BAD_PRICE") for issue in issues)


def test_supplier_inference_uses_line_brand_majority():
    profile = infer_supplier_profile({}, [{"marque": "Trane"}, {"marque": "Trane"}, {"marque": "Aldes"}])
    assert profile.name == "Trane"
    assert profile.confidence >= Decimal("0.75")


def test_supplier_inference_excludes_example_customer_and_client_contacts():
    profile = infer_supplier_profile(
        {"fournisseur": "Example Contact"},
        [{"marque": "Example Customer"}],
        "Example Customer\nExample Contact CEO\ncontact@customer.example\nSamsung brochure\nsupport@samsung.example",
    )

    assert profile.name == "Samsung"
    assert profile.email == "support@samsung.example"
    assert "example customer" not in (profile.email or "").lower()


def test_supplier_inference_keeps_supplier_name_in_example_customer_filename():
    profile = infer_supplier_profile(
        {},
        [],
        "LG Example Customer (PB-CLIM-VMC-CGT_P653).xlsx\nExample Contact +212 661 11 22 33",
    )

    assert profile.name == "LG"
    assert profile.telephone is None


def test_validation_gate_blocks_bad_document():
    profile = infer_supplier_profile({}, [{"marque": "Trane"}, {"marque": "Trane"}])
    with pytest.raises(PipelineValidationError) as exc:
        validate_document_before_commit(
            {"montant_ht": 10},
            [{"designation": "TOTAL NET HT", "quantite": 1, "prix_unitaire_ht": 10, "montant_ht": 10}],
            profile,
        )
    assert "JUNK_ROW" in str(exc.value)
