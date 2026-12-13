from app.pricing.public_materials import _reference_tokens, parse_payload


def test_parse_public_materials_preserves_evidence_and_rejects_non_prices():
    version, rows = parse_payload(
        {
            "version": "2026-12-06",
            "licence": {"nom": "Creative Commons Attribution 4.0 International (CC BY 4.0)"},
            "references": [
                {
                    "reference": "CIT-001",
                    "nom": "Bloc béton creux",
                    "famille": "Maçonnerie",
                    "unite_vente": "unité",
                    "unite_reference": "u",
                    "quantite_par_unite_vente": 1,
                    "prix_ht_min": 5,
                    "prix_ht_median": 7,
                    "prix_ht_max": 9,
                    "devise": "MAD",
                    "niveau_preuve": "indicatif",
                    "nombre_observations": 2,
                    "nombre_fournisseurs": 1,
                },
                {"reference": "CIT-002", "nom": "Sans prix", "niveau_preuve": "estimé"},
            ],
        }
    )

    assert version == "2026-12-06"
    assert len(rows) == 1
    assert rows[0]["evidence_level"] == "indicatif"
    assert rows[0]["price_ht_median"] == 7
    assert rows[0]["normalized_name"] == "bloc beton creux maconnerie"


def test_reference_tokens_drop_measurement_only_fragments():
    assert _reference_tokens("De 0.15 m d'épaisseur") == set()
    assert _reference_tokens("Cloisons agglo creux ciment") == {
        "cloison", "agglo", "creux", "ciment"
    }
    assert "forme" not in _reference_tokens("Dallages et formes hérissonage")
