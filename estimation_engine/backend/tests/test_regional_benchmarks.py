from app.pricing.regional_benchmarks import parse_csv_rows


def test_parse_regional_benchmark_csv_skips_explicit_missing_values():
    content = (
        "\ufeffRégion;Type;Standing;Corps de métier;Année;Coût de construction (en DH)\n"
        "Rabat-Salé-Kénitra;Villa;Economique;Gros œuvre;2024;1234.56\n"
        "Rabat-Salé-Kénitra;Villa;Haut Standing;Gros œuvre;2024;Non disponible\n"
    )

    rows = parse_csv_rows(content)

    assert len(rows) == 1
    assert rows[0]["region"] == "Rabat-Salé-Kénitra"
    assert float(rows[0]["cost_dh"]) == 1234.56
    assert rows[0]["license_name"] == "ODbL"
    assert rows[0]["unit_basis"] == "DH/m²"
