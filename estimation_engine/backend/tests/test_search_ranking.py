from app.search.ranking import rank_candidates


def test_exact_and_supplier_matches_rank_above_fuzzy_only():
    candidates = [
        {
            "product_id": "p1",
            "designation": "Pompe de relevage eaux usees",
            "supplier_name": "Grundfos",
            "reference": "POM-100",
        },
        {
            "product_id": "p2",
            "designation": "Robinet temporise lavabo",
            "supplier_name": "Generic",
        },
    ]

    ranked = rank_candidates("pompe relevage grundfos", candidates)

    assert ranked[0].row["product_id"] == "p1"
    assert "supplier match" in ranked[0].match_reasons
    assert "normalized token match" in ranked[0].match_reasons


def test_alias_boost_can_promote_previous_success():
    candidates = [
        {"product_id": "p1", "designation": "Mitigeur lavabo"},
        {"product_id": "p2", "designation": "Lavabo suspendu"},
    ]

    ranked = rank_candidates("lavbo", candidates, alias_boosts={"product:p2": 30.0})

    assert ranked[0].row["product_id"] == "p2"
    assert "alias memory boost" in ranked[0].match_reasons


def test_technical_markers_survive_noisy_requirement_context():
    ranked = rank_candidates(
        "Câblage prise RJ45 VDI - câble Cat 6A F/FTP 4 paires 100 Ohms",
        [{
            "product_id": "p1",
            "designation": "Cable reseau CAT6A F/FTP Nexans",
            "unit": "m",
        }],
    )

    assert ranked[0].score >= 20
    assert "technical token match" in ranked[0].match_reasons


def test_exact_millimetre_dimension_boosts_retrieval():
    ranked = rank_candidates(
        "Etancheite monocouche autoprotegee de 4 mm",
        [
            {"product_id": "wrong", "designation": "Membrane bitumineuse 2 mm"},
            {"product_id": "right", "designation": "Membrane bitumineuse autoprotegee 4 mm"},
        ],
    )

    assert ranked[0].row["product_id"] == "right"
    assert "dimension match" in ranked[0].match_reasons


def test_waterproofing_specification_cluster_survives_boq_prefix():
    ranked = rank_candidates(
        "C-ETANCHEITE ETANCHEITE MONOCOUCHE AUTOPROTEGE DE 4 MM",
        [{
            "product_id": "right",
            "designation": "Membrane bitumineuse SBS autoprotegee ardoisee 4 mm",
            "categorie": "etancheite membrane bitumineuse autoprotegee",
        }],
    )

    assert ranked[0].score >= 40
    assert "construction specification cluster match" in ranked[0].match_reasons


def test_french_function_words_do_not_create_catalogue_overlap():
    ranked = rank_candidates(
        "Tube en PPR de tout diametre",
        [{
            "product_id": "unrelated",
            "designation": "Receveur a poser Emilie en gres blanc 80 x 120 cm",
        }],
    )

    assert ranked[0].score == 0
    assert "normalized token match" not in ranked[0].match_reasons


def test_supplier_name_signal_can_be_disabled_for_boq_matching():
    ranked = rank_candidates(
        "Distribution apparente tube rigide isolant",
        [{
            "product_id": "cable",
            "designation": "Câble électrique rigide U-1000 R2V",
            "supplier_name": "CVS Distribution Maroc",
        }],
        include_supplier_signal=False,
    )

    assert "supplier match" not in ranked[0].match_reasons

