from app.pipeline.relationships import build_candidate_requirement_links


def test_candidate_requirement_link_preserves_both_sources_and_requires_review():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-1",
                "designation": "Le câblage CAT6A F/FTP devra respecter la norme NF EN.",
                "metadata": {
                    "source": "narrative_text",
                    "source_file": "lot-cctp.pdf",
                    "source_page": 8,
                    "evidence_text": "Le câblage CAT6A F/FTP devra respecter la norme NF EN.",
                },
            }
        ],
        [
            {
                "line_item_id": 42,
                "document_id": 7,
                "document_type": "dpgf",
                "description_raw": "Câblage prise RJ45 Cat 6A F/FTP 4 paires 100 Ohms",
                "original_filename": "lot-dpgf.xlsx",
                "page_no": 2,
                "row_no": 12,
                "source_evidence": "Câblage prise RJ45...",
            }
        ],
    )

    assert links
    link = links[0]
    assert link["requirement_id"] == "req-1"
    assert link["line_item_id"] == 42
    assert link["requires_review"] is True
    assert link["relation"] == "candidate_technical_overlap"
    assert link["requirement_source"]["source_page"] == 8
    assert link["line_source"]["source_row"] == 12


def test_administrative_rc_requirement_is_not_linked_to_generic_boq_word():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-rc",
                "designation": "Délai d'exécution : voir planning joint",
                "metadata": {"source": "narrative_text", "requirement_type": "administrative"},
            }
        ],
        [{"line_item_id": 9, "document_type": "dpgf", "description_raw": "Planning"}],
    )

    assert links == []


def test_bare_standard_family_does_not_create_a_link():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-standard",
                "designation": "Les matériaux doivent respecter la norme NF et les essais.",
                "metadata": {"source": "narrative_text", "requirement_type": "technical"},
            }
        ],
        [{"line_item_id": 10, "document_type": "dpgf", "description_raw": "Essais NF"}],
    )

    assert links == []


def test_generic_token_overlap_does_not_create_a_link():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-generic",
                "designation": "L'entreprise prendra les dispositions utiles pour la remise en état.",
                "metadata": {"source": "narrative_text", "requirement_type": "technical"},
            }
        ],
        [{"line_item_id": 11, "document_type": "dpgf", "description_raw": "Remise en état"}],
    )

    assert links == []


def test_broad_family_anchor_alone_does_not_create_a_link():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-door",
                "designation": "Les portes devront être remplacées à l'identique.",
                "metadata": {"source": "narrative_text", "requirement_type": "technical"},
            }
        ],
        [{"line_item_id": 12, "document_type": "dpgf", "description_raw": "Porte métallique"}],
    )

    assert links == []


def test_generic_water_tight_word_does_not_link_unrelated_rows():
    links = build_candidate_requirement_links(
        [
            {
                "id": "req-water-tight",
                "designation": "La parfaite étanchéité entre le gros œuvre et la menuiserie sera assurée.",
                "metadata": {"source": "narrative_text", "requirement_type": "technical"},
            }
        ],
        [{
            "line_item_id": 42,
            "document_id": 9,
            "document_type": "dpgf",
            "description_raw": "Transpondeur soudé (étanche)",
        }],
    )

    assert links == []


def test_explicit_dimension_and_domain_token_link_a_cctp_clause_to_boq_row():
    links = build_candidate_requirement_links(
        [{
            "id": "req-tile",
            "designation": "Revêtement de sol, spécification NF EN 14411, épaisseur 10 mm",
            "metadata": {
                "source": "narrative_text",
                "requirement_type": "technical",
                "technical_attributes": {
                    "standards": ["NF EN 14411"],
                    "dimensions_or_limits": ["10 mm"],
                },
            },
        }],
        [{
            "line_item_id": 77,
            "document_id": 12,
            "document_type": "DPGF",
            "description_raw": "Revêtement de sol grès cérame épaisseur 10 mm",
        }],
    )

    assert links
    assert links[0]["line_item_id"] == 77
    assert "10mm" in links[0]["shared_technical_attributes"]
