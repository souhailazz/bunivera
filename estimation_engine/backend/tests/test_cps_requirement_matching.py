from app.pipeline import orchestrator
from app.search.schemas import ProductSearchResult


def test_extract_cps_requirements_from_pipeline_lines():
    requirements = orchestrator.extract_cps_requirements_from_result(
        {
            "confidence": 0.82,
            "lignes": [
                {
                    "designation": "CTA double flux",
                    "quantite": "2",
                    "unite": "u",
                    "chapitre": "CVC",
                    "page_no": 4,
                }
            ],
        }
    )

    assert requirements == [
        {
            "designation": "CTA double flux",
            "quantity": 2.0,
            "unit": "u",
            "location": "CVC",
            "confidence": 0.82,
            "metadata": {"row_no": 1, "page_no": 4, "source": "pipeline_lignes"},
        }
    ]


def test_requirement_extraction_keeps_table_source_lineage():
    requirements = orchestrator.extract_cps_requirements_from_result(
        {
            "devis": {"file": "lot-01.xlsx"},
            "lignes": [{
                "designation": "Câble CAT6A",
                "quantite": 50,
                "unite": "m",
                "page_no": 3,
                "row_no": 17,
                "source_span_id": 88,
                "source_sheet": "DPGF",
                "source_cell_range": "B17:H17",
                "source_evidence": "Câble CAT6A | 50 | m",
            }],
        }
    )

    metadata = requirements[0]["metadata"]
    assert metadata["source_file"] == "lot-01.xlsx"
    assert metadata["source_span_id"] == 88
    assert metadata["source_sheet"] == "DPGF"
    assert metadata["source_cell_range"] == "B17:H17"
    assert metadata["source_evidence"] == "Câble CAT6A | 50 | m"


def test_persist_cps_requirements_matches_products(monkeypatch):
    stored_requirements = []
    stored_matches = []

    monkeypatch.setattr(
        orchestrator.repo_unified,
        "create_cps_requirement",
        lambda **kwargs: stored_requirements.append(kwargs) or {"id": "r1", **kwargs},
    )
    monkeypatch.setattr(
        orchestrator.repo_unified,
        "create_requirement_match",
        lambda **kwargs: stored_matches.append(kwargs) or {"id": "m1", **kwargs},
    )

    import app.search.product_search as product_search

    monkeypatch.setattr(
        product_search,
        "match_requirement",
        lambda *args, **kwargs: [
            ProductSearchResult(
                product_id="p1",
                supplier_id="s1",
                designation="CTA double flux",
                line_item_id=None,
                score=91.0,
                match_reasons=["exact normalized match"],
            )
        ],
    )

    summary = orchestrator.persist_cps_requirements_for_result(
        {"lignes": [{"designation": "CTA double flux"}]},
        {"document_id": 12},
    )

    assert summary == {"requirements": 1, "matches": 1}
    assert stored_requirements[0]["normalized_designation"] == "cta double flux"
    assert stored_matches[0]["product_id"] == "p1"


def test_extract_narrative_rc_requirements_keeps_page_evidence_review_only():
    requirements = orchestrator.extract_narrative_requirements_from_result(
        {
            "devis": {
                "file": "rc_reglement_de_consultation.pdf",
                "raw_text_excerpt": (
                    "[Page 1]\n"
                    "1. Objet et étendue de la consultation\n"
                    "La date limite de réception des offres est fixée au 30 juin 2026.\n"
                    "votre offre, mais elle le sera ultérieurement pour l’entreprise retenue.\n"
                    "[Page 2]\n"
                    "Les offres ont une durée de validité de 6 mois.\n"
                ),
            }
        }
    )

    assert len(requirements) == 2
    assert all(item["quantity"] is None for item in requirements)
    assert all(item["unit"] is None for item in requirements)
    assert all(item["metadata"]["source"] == "narrative_text" for item in requirements)
    assert all(item["metadata"]["matchable"] is False for item in requirements)
    assert {item["metadata"]["source_page"] for item in requirements} == {1, 2}
    assert any("date limite" in item["designation"].lower() for item in requirements)
    assert all("techniques des offres" not in item["designation"].lower() for item in requirements)
    assert all("votre offre" not in item["designation"].lower() for item in requirements)


def test_narrative_requirements_are_persisted_without_catalogue_matching(monkeypatch):
    stored_requirements = []
    stored_matches = []
    monkeypatch.setattr(
        orchestrator.repo_unified,
        "create_cps_requirement",
        lambda **kwargs: stored_requirements.append(kwargs) or {"id": "r-narrative", **kwargs},
    )
    monkeypatch.setattr(
        orchestrator.repo_unified,
        "create_requirement_match",
        lambda **kwargs: stored_matches.append(kwargs) or {"id": "m1", **kwargs},
    )
    import app.search.product_search as product_search

    monkeypatch.setattr(product_search, "match_requirement", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("narrative item matched")))

    summary = orchestrator.persist_cps_requirements_for_result(
        {
            "devis": {
                "file": "cctp_lot_01.pdf",
                "raw_text_excerpt": "[Page 3]\n1.2.1 Prescriptions techniques particulières\n",
            }
        },
        {"document_id": 12},
    )

    assert summary == {"requirements": 1, "matches": 0}
    assert stored_requirements[0]["metadata"]["source_page"] == 3
    assert stored_matches == []


def test_cctp_narrative_keeps_wrapped_technical_evidence_and_attributes():
    requirements = orchestrator.extract_narrative_requirements_from_result(
        {
            "devis": {
                "file": "lot-01-cctp.pdf",
                "raw_text_excerpt": (
                    "[Page 7]\n"
                    "Le revêtement devra respecter la norme NF EN 14411 et présenter une\n"
                    "épaisseur minimale de 10 mm.\n"
                    "[Page 8]\n"
                    "Le titulaire fournira la fiche technique et le certificat de conformité.\n"
                ),
            }
        }
    )

    assert len(requirements) == 2
    wrapped = requirements[0]
    assert "épaisseur minimale" in wrapped["designation"]
    assert wrapped["metadata"]["technical_attributes"]["standards"] == ["NF EN 14411"]
    assert "10 mm" in wrapped["metadata"]["technical_attributes"]["dimensions_or_limits"]
    assert wrapped["metadata"]["matchable"] is False


def test_narrative_payload_is_preferred_over_short_quote_excerpt():
    requirements = orchestrator.extract_narrative_requirements_from_result(
        {
            "devis": {
                "file": "lot-01-cctp.pdf",
                "raw_text_excerpt": "[Page 1]\nObjet général de la consultation",
                "narrative_text": (
                    "[Page 18]\n"
                    "Le titulaire fournira un certificat de conformité et une fiche technique."
                ),
            }
        }
    )

    assert len(requirements) == 1
    assert requirements[0]["metadata"]["source_page"] == 18


def test_cctp_candidate_cap_is_balanced_across_pages():
    pages = []
    for page_no in range(1, 25):
        pages.append(
            f"[Page {page_no}]\n"
            "Le titulaire devra respecter les prescriptions techniques et fournir "
            "les documents de conformité pour les ouvrages.\n"
        )
    requirements = orchestrator.extract_narrative_requirements_from_result(
        {"devis": {"file": "lot-cctp.pdf", "narrative_text": "".join(pages)}}
    )

    assert len(requirements) <= 200
    assert {item["metadata"]["source_page"] for item in requirements} == set(range(1, 25))


def test_cctp_keeps_attribute_only_specification_lines():
    requirements = orchestrator.extract_narrative_requirements_from_result(
        {
            "devis": {
                "file": "lot-01-cctp.pdf",
                "narrative_text": "[Page 9]\nNF EN 14411 - 10 mm minimum, classe U3.",
            }
        }
    )

    assert len(requirements) == 1
    assert requirements[0]["metadata"]["requirement_type"] == "technical"
    assert requirements[0]["metadata"]["technical_attributes"]["standards"] == ["NF EN 14411"]
    assert "10 mm" in requirements[0]["metadata"]["technical_attributes"]["dimensions_or_limits"]

