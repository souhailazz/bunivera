import json

from app.extractors.fournisseur_excel import extract_fournisseur_excel


def test_csv_catalogue_preserves_structured_specifications(tmp_path):
    path = tmp_path / "catalogue.csv"
    path.write_text(
        "reference;designation;unite;prix_unitaire_ht;devise;price_type;specifications\n"
        'CAT6A-TEST;Cable CAT6A F/FTP;m;10;MAD;supplier_listed_ht;'
        + json.dumps({"shielding": "F/FTP", "pair_count": 4, "impedance": "100 ohm"})
        + "\n",
        encoding="utf-8",
    )

    result = extract_fournisseur_excel(path)

    assert result["produits"][0]["specifications"] == {
        "shielding": "F/FTP",
        "pair_count": 4,
        "impedance": "100 ohm",
    }
    assert result["produits"][0]["price_type"] == "supplier_listed_ht"


def test_csv_catalogue_preserves_per_product_source_url(tmp_path):
    path = tmp_path / "catalogue.csv"
    path.write_text(
        "reference;designation;unite;prix_unitaire_ht;devise;price_type;source_url\n"
        "PPR20;Tube PPR 20 ø (1m);m;16;MAD;public_listed_unknown_tax;"
        "https://supplier.example/ppr\n",
        encoding="utf-8",
    )

    result = extract_fournisseur_excel(path)

    assert result["produits"][0]["details"] == {
        "source_url": "https://supplier.example/ppr"
    }
