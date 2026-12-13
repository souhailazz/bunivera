from pathlib import Path
import sys
from dataclasses import replace


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.extractors.fournisseur_pdf import _collect_products, _looks_like_spurious_product


def test_supplier_pdf_router_preserves_mixed_native_and_uses_sparse_ocr(monkeypatch) -> None:
    from app.extractors import fournisseur_pdf, local_ocr

    native = "Prix unitaire quantité " + "native " * 20
    monkeypatch.setattr(fournisseur_pdf, "settings", replace(fournisseur_pdf.settings,
                        ocr_page_router_enabled=True, ocr_enabled=True, ocria_enabled=False))
    monkeypatch.setattr(fournisseur_pdf, "_extract_text_pages", lambda _path: [native, ""])
    monkeypatch.setattr(fournisseur_pdf, "complex_mixed_pages", lambda _path, _pages: {1})
    monkeypatch.setattr(local_ocr, "ocr_page", lambda _path, page: f"page {page} " * 20)

    pages, meta = fournisseur_pdf._extract_text_pages_with_optional_ocr(Path("sample.pdf"))
    assert pages[0] == native
    assert pages[1].startswith("page 2 ")
    assert meta["ocr_attempted"] and meta["ocr_used"]
    assert [event["decision"] for event in meta["ocr_route"]] == [
        "retain_native_pending_review", "ocr_used_pending_review"]


def test_supplier_pdf_router_is_disabled_by_default(monkeypatch) -> None:
    from app.extractors import fournisseur_pdf

    monkeypatch.setattr(fournisseur_pdf, "settings", replace(fournisseur_pdf.settings,
                        ocr_page_router_enabled=False))
    monkeypatch.setattr(fournisseur_pdf, "_extract_text_pages", lambda _path: ["native"])
    pages, meta = fournisseur_pdf._extract_text_pages_with_optional_ocr(Path("sample.pdf"))
    assert pages == ["native"]
    assert meta["ocr_attempted"] is False


def test_spurious_rows_are_rejected() -> None:
    assert _looks_like_spurious_product(
        {"designation": "Immeuble A, Etage 8, N°805 20040 Casablanca IF : 37545049 Casablanca Taxe professionnelle : 31203990 CNSS : 1901707 20000 Casablanca Commercial : EL ALAMI MOHAMMED"}
    )
    assert _looks_like_spurious_product(
        {"designation": "Description m³/h Pa Qté P.U. NET Montant HT"}
    )
    assert _looks_like_spurious_product({"designation": "0,00 0,00 0,00"})


def test_real_products_survive_and_merge_duplicates() -> None:
    products = _collect_products(
        [
            {
                "designation": "CTA SF 2500 M3H",
                "marque": "Ciat",
                "unite": "U",
                "prix_unitaire_ht": "-",
                "specifications": {"pressure": "250 Pa"},
            },
            {
                "designation": "CTA SF 2500 M3H",
                "reference": "SF-2500",
                "marque": None,
                "unite": "u",
                "prix_unitaire_ht": "1234,50",
                "specifications": {"flow_rate": "2.500 m3/h", "pressure": "491 Pa"},
            },
            {"designation": "Description m³/h Pa Qté P.U. NET Montant HT"},
        ]
    )

    assert len(products) == 1
    product = products[0]
    assert product["designation"] == "CTA SF 2500 M3H"
    assert product["reference"] == "SF-2500"
    assert product["marque"] == "Ciat"
    assert product["unite"] == "U"
    assert product["prix_unitaire_ht"] == 1234.5
    assert product["specifications"] == {"pressure": "250 Pa", "flow_rate": "2.500 m3/h"}
