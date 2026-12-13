from pathlib import Path
from dataclasses import replace

import pytest

from app.extractors.devise_pdf import _extract_devise_pdf_local, _infer_supplier, _repair_pdf_metadata


def test_devise_pdf_ocr_disabled_respects_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.extractors import devise_pdf

    monkeypatch.setattr(devise_pdf, "settings", replace(devise_pdf.settings,
                        ocr_enabled=False, ocr_page_router_enabled=False))
    monkeypatch.setattr(devise_pdf, "_extract_pages", lambda _path: [""])
    monkeypatch.setattr(devise_pdf, "ocr_document", lambda _path: pytest.fail("OCR was disabled"))
    pages, meta = devise_pdf._extract_pages_with_ocr(Path("sample.pdf"))
    assert pages == [""]
    assert meta["ocr_used"] is False


def test_infer_supplier_from_footer_and_metadata_text():
    text = """
    Email
    POSTE REF. ART DESIGNATION ART. QTE
    FIPROMAT Offre de prix 26-00199192
    7 Rue Jaafar Bnou Atia, Casablanca
    sales@fipromate.example
    """

    assert _infer_supplier(Path("Offre Fipromat_Example Customer_ITX Benguerir_23.02.2026.pdf"), text) == "Fipromat"


def test_infer_supplier_from_filename_and_model_codes():
    assert _infer_supplier(Path("NEW-Samsung-FJM-Brochure.pdf"), "") == "Samsung"
    assert _infer_supplier(Path("SELECTION ROOFTOP 40KW 50FC040 BA.pdf"), "Projet ITX") == "Carrier"
    assert _infer_supplier(Path("LG Example Customer (PB-CLIM-VMC-CGT_P653).pdf"), "") == "LG"


def test_repair_overrides_unknown_or_client_supplier():
    devis, lignes = _repair_pdf_metadata(
        file_path=Path("91048879_Hydro_MultiE_2_CRE_109_U2_AAAFA.pdf"),
        text="Producer: Grundfos Holding A/S\nNom Société:\nLogiciel Grundfos WinCAPS",
        devis={"fournisseur": "Unknown", "supplier_name": "Example Customer"},
        lignes=[{"designation": "Hydro Multi-E", "marque": None}],
    )

    assert devis["fournisseur"] == "Grundfos"
    assert devis["supplier_name"] == "Grundfos"
    assert lignes[0]["marque"] == "Grundfos"


def test_infer_supplier_ignores_dates_and_people():
    text = """
    Date de validité: 21/03/2026
    De: Mme Example Person
    Client: Example Customer
    Société: Total
    """

    assert _infer_supplier(Path("AO_522660-01-26_CASA GREEN TOWN P653_Example Customer.pdf"), text) is None


def test_infer_supplier_never_uses_example_customer_when_it_is_header_company():
    text = """
    Example Customer
    Casablanca
    contact@customer.example
    Devis
    """

    assert _infer_supplier(Path("DV260166-USINE ITX BENGUERIR.pdf"), text) is None


def test_repair_keeps_example_customer_as_client_not_supplier():
    devis, _ = _repair_pdf_metadata(
        file_path=Path("DV260166-USINE ITX BENGUERIR.pdf"),
        text="Example Customer\ncontact@customer.example\nDevis",
        devis={"fournisseur": "Example Customer", "supplier_name": "Example Customer", "client": None},
        lignes=[{"designation": "Article"}],
    )

    assert devis["fournisseur"] is None
    assert devis["supplier_name"] is None
    assert devis["client"] == "Example Customer"


def test_repair_excludes_client_contacts_from_supplier_fields():
    devis, _ = _repair_pdf_metadata(
        file_path=Path("Offre Koolair Example Customer.pdf"),
        text="""
        Example Customer
        Example Contact CEO
        contact@customer.example
        Envoyé par: supplier.contact@koolair.example
        Tél: +212 522 20 10 10
        www.koolair.com
        """,
        devis={"fournisseur": "Example Contact", "supplier_name": "Example Customer", "client": None},
        lignes=[{"designation": "Diffuseur", "marque": None}],
    )

    assert devis["fournisseur"] == "Koolair"
    assert devis["supplier_email"] == "supplier.contact@koolair.example"
    assert devis["supplier_website"] == "www.koolair.com"
    assert "example customer" not in (devis.get("supplier_email") or "").lower()
    assert devis["client"] == "Example Contact"


def test_repair_marks_product_sheet_contact_not_found_with_source_note():
    devis, _ = _repair_pdf_metadata(
        file_path=Path("NEW-Samsung-FJM-Brochure.pdf"),
        text="FREE JOINT MULTI Samsung FJM product brochure",
        devis={"fournisseur": None, "client": None},
        lignes=[{"designation": "Multi Room Air Conditioner Solution", "marque": "Samsung"}],
    )

    assert devis["fournisseur"] == "Samsung"
    assert devis["supplier_contact_person"] == "Not found"
    assert "filename" in devis["supplier_detection_note"] or "parsed/OCR" in devis["supplier_detection_note"]


def test_local_quote_parser_waits_for_real_table_and_ignores_footer_numbers():
    text = """
    Offres / Devis N°: V1 00045461
    compte bancaire IBAN n°: 022 780 000 043
    N° de Prix Référence DESIGNATION Qté PU Total
    ROOFTOP
    50FC040 POMPE A CHALEUR AIR/AIR REVERSIBLE
    R410A PF = 46.7 KW 1 209,943.00 209,943.00 MAD
    SE00400 Thermostat TCO pour rooftop 50EH/ENTERMINAL
    MURAL FW 1,1 1 2,500.00 2,500.00 MAD
    TOTAL 212,443.00 MAD
    """

    result = _extract_devise_pdf_local(Path("V1_Devis_N°45461.pdf"), [text])

    assert result["devis"]["montant_ht"] == 212443.0
    assert [line["montant_ht"] for line in result["lignes"]] == [209943.0, 2500.0]
    assert all("IBAN" not in line["designation"] for line in result["lignes"])


def test_local_brochure_fallback_creates_one_unpriced_product_line():
    text = """
    FREE JOINT MULTI (FJM) Multi Room Air Conditioner Solution.
    Samsung FJM product brochure with high efficiency and easy installation.
    """

    result = _extract_devise_pdf_local(Path("NEW-Samsung-FJM-Brochure.pdf"), [text])

    assert len(result["lignes"]) == 1
    assert result["lignes"][0]["quantite"] == 1.0
    assert result["lignes"][0]["marque"] == "Samsung"


def test_local_koolair_offer_lines_are_extracted_from_position_table():
    text = """
    Pos Ref Quantité MAD/unité MAD/total
    10 Prix N°4.2.7 534 73,00 MAD 38 982,00 MAD
    20 Prix N°4.2.9 18 238,00 MAD 4 284,00 MAD
    30 18 298,00 MAD 5 364,00 MAD
    """

    result = _extract_devise_pdf_local(Path("AO_522660-01-26_CASA GREEN TOWN P653_Example Customer.pdf"), [text])

    assert result["devis"]["montant_ht"] == 48630.0
    assert [line["montant_ht"] for line in result["lignes"]] == [38982.0, 4284.0, 5364.0]


def test_local_cta_selection_report_uses_unpriced_equipment_rows_not_db_tables():
    text = """
    Date : 24/2/2026 Rapport sans prix
    Nom du projet : Offre N° : ITX BENGUERIR
    Item N° Qté Code + Description Page 4 De 19
    001 CTA 01 - Q5500 M3/H 2 Centrale de Traitement d'Air, Type 39HQ 06.08/06.08
    002 CTA 02 - Q1950 M3/H 1 Centrale de Traitement d'Air, Type 39HQ 04.06/04.06
    Total Entrée dB 60 67 75 74 70
    Sortie dB 64 68 77 76 78
    """

    result = _extract_devise_pdf_local(Path("SELECTIONS CTA.pdf"), [text])

    assert len(result["lignes"]) == 2
    assert result["lignes"][0]["montant_ht"] is None
    assert "dB" not in result["lignes"][0]["designation"]
