from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.projects import router
from app.pipeline.estimation import (
    EstimateConfig,
    build_preliminary_estimate,
    build_pricing_gap_inventory,
    decompose_construction_work_rate,
    normalize_unit,
    pricing_scope_for_line,
)


def test_normalize_unit_covers_common_btp_aliases():
    assert normalize_unit("m²") == "m2"
    assert normalize_unit("Unité") == "u"
    assert normalize_unit("forfait") == "forfait"


def test_pricing_scope_separates_construction_work_from_supplier_products():
    assert pricing_scope_for_line("Décapage, nivellement et fouilles", "product", "m2") == "construction_work_ratebook"
    assert pricing_scope_for_line("Câble réseau CAT6A F/FTP", "product", "m") == "supplier_catalogue"
    assert pricing_scope_for_line("Main d'œuvre de pose", "service", "forfait") == "construction_work_ratebook"
    assert pricing_scope_for_line("Prestation de Bureau d'Étude Structure", "product", "forfait") == "construction_work_ratebook"
    assert pricing_scope_for_line("Nettoyage de fin de chantier", "product", "forfait") == "construction_work_ratebook"
    assert pricing_scope_for_line("Etanchéité monocouche autoprotégée de 4 mm", "product", "m2") == "construction_work_ratebook"
    assert pricing_scope_for_line("Hublot étanche avec lampe LED", "product", "u") == "supplier_catalogue"
    assert pricing_scope_for_line("Arase étanche sur maçonnerie", "product", "m2") == "construction_work_ratebook"


def test_unpriced_construction_work_is_explicitly_scoped_for_ratebook_review():
    result = build_preliminary_estimate(
        [{"description_raw": "Béton armé dosé à 350 kg", "quantity": 15, "unit_code": "m3"}],
        matcher=lambda *_args, **_kwargs: [],
    )

    assert result["lines"][0]["pricing_scope"] == "construction_work_ratebook"
    assert result["pricing_scope_counts"] == {"construction_work_ratebook": 1}
    assert result["unpriced_reason_counts"] == {"no_catalogue_match": 1}
    assert result["lines"][0]["warnings"] == ["no_catalogue_match"]


def test_pricing_gap_inventory_preserves_unpriced_line_and_source_target():
    estimate = build_preliminary_estimate(
        [{
            "line_item_id": 17,
            "description_raw": "Béton armé en fondation",
            "quantity": 4,
            "unit_code": "m3",
        }],
        matcher=lambda *args, **kwargs: [],
    )

    inventory = build_pricing_gap_inventory(estimate)

    assert inventory["eligible_line_count"] == 1
    assert inventory["unpriced_line_count"] == 1
    assert inventory["items"][0]["line_item_id"] == 17
    assert inventory["groups"][0]["pricing_scope"] == "construction_work_ratebook"
    assert "ratebook" in inventory["groups"][0]["source_targets"][0]


def test_construction_work_cannot_use_supplier_material_catalogue_price():
    result = build_preliminary_estimate(
        [{"description_raw": "Béton armé dosé à 350 kg", "quantity": 15, "unit_code": "m3"}],
        matcher=lambda *_args, **_kwargs: [{
            "product_id": "cement-bag",
            "supplier_id": "supplier-1",
            "designation": "Ciment 25 kg",
            "unit": "m3",
            "price": 850,
            "currency": "MAD",
            "score": 95,
            "source_type": "supplier_product",
            "raw": {"price_type": "supplier_listed_ht"},
        }],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["pricing_scope"] == "construction_work_ratebook"
    assert result["lines"][0]["warnings"] == ["pricing_scope_incompatible"]


def test_construction_work_rate_decomposition_requires_source_backed_components():
    result = decompose_construction_work_rate(
        10,
        "m2",
        [
            {
                "kind": "material",
                "quantity_per_output": 1.2,
                "input_unit": "kg",
                "unit_price_ht": 4,
                "currency": "MAD",
                "price_basis": "approved_quote_ht",
                "source_file": "signed-ratebook.xlsx",
            },
            {
                "kind": "labor",
                "quantity_per_output": 0.1,
                "input_unit": "h",
                "unit_price_ht": 50,
                "currency": "MAD",
                "price_basis": "approved_quote_ht",
                "source_url": "https://example.invalid/ratebook",
            },
        ],
    )

    assert result["status"] == "priced"
    assert result["unit_rate_ht"] == 9.8
    assert result["line_total_ht"] == 98.0
    assert {item["kind"] for item in result["components"]} == {"material", "labor"}


def test_approved_installed_work_rate_is_costed_separately_from_supplier_products():
    result = build_preliminary_estimate(
        [{"description_raw": "Pose de membrane bitumineuse", "quantity": 5, "unit_code": "m2"}],
        matcher=lambda *_args, **_kwargs: [{
            "product_id": "wr-1",
            "designation": "Pose de membrane bitumineuse",
            "unit": "m2",
            "price": 22,
            "currency": "MAD",
            "score": 91,
            "source_type": "construction_work_rate",
            "raw": {
                "source_file": "approved-work-ratebook.xlsx",
                "price_type": "installed_work_rate_ht",
                "pricing_scope": "construction_work_ratebook",
            },
        }],
    )

    assert result["auto_priced_line_count"] == 1
    assert result["lines"][0]["pricing_scope"] == "construction_work_ratebook"
    assert result["lines"][0]["cost_breakdown"]["components"][0]["kind"] == "installed_work"


def test_estimate_blocks_lines_with_cross_document_quantity_conflicts():
    matcher_calls = []

    def matcher(*args, **kwargs):
        matcher_calls.append((args, kwargs))
        return [{
            "product_id": "p-cement",
            "supplier_id": "s-catalogue",
            "designation": "Ciment 25 kg",
            "unit": "sac",
            "price": 75,
            "currency": "MAD",
            "score": 95,
            "source_type": "supplier_product",
        }]

    result = build_preliminary_estimate(
        [{
            "line_item_id": 404,
            "description_raw": "Ciment 25 kg",
            "quantity": 100,
            "unit_code": "sac",
        }],
        matcher=matcher,
        blocked_line_item_ids=[404],
    )

    assert matcher_calls == []
    assert result["auto_priced_line_count"] == 0
    assert result["subtotal_ht"] is None
    assert result["lines"][0]["automation_status"] == "needs_review"
    assert result["lines"][0]["warnings"] == ["cross_document_conflict_requires_review"]


def test_estimate_preserves_source_span_evidence_for_unpriced_lines():
    result = build_preliminary_estimate(
        [{
            "line_item_id": 91,
            "description_raw": "Panneau de chantier",
            "quantity": 1,
            "unit_code": "u",
            "source_file": "dpgf.xlsx",
            "source_span_id": 321,
            "source_sheet": "BPU",
            "source_cell_range": "B12:H12",
            "source_evidence": "Panneau de chantier | 1 | u",
        }],
        matcher=lambda *_args, **_kwargs: [],
    )

    line = result["lines"][0]
    assert line["automation_status"] == "needs_review"
    assert line["source_span_id"] == 321
    assert line["source_sheet"] == "BPU"
    assert line["source_cell_range"] == "B12:H12"
    assert line["source_evidence"] == "Panneau de chantier | 1 | u"


def test_estimate_allows_only_explicit_pack_to_boq_unit_conversion():
    candidate = {
        "product_id": "membrane-roll-4mm",
        "supplier_id": "supplier-1",
        "designation": "Membrane bitumineuse 4 mm ardoisee rouleau 10 m2",
        "unit": "rouleau",
        "price": 425.66,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {
            "price_type": "supplier_listed_ht",
            "specifications": {
                "thickness_mm": 4,
                "pack_quantity": 10,
                "pack_unit": "m2",
            },
        },
    }

    result = build_preliminary_estimate(
        [{"description_raw": "Membrane bitumineuse autoprotegee 4 mm", "quantity": 560, "unit_code": "m2"}],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    line = result["lines"][0]
    assert result["auto_priced_line_count"] == 1
    assert line["source_price_ht"] == 425.66
    assert line["source_price_unit"] == "rouleau"
    assert line["conversion_factor"] == 0.1
    assert line["unit_price_ht"] == 42.57
    assert line["line_total_ht"] == 23839.2
    assert "explicit catalogue pack evidence" in line["conversion_note"]


def test_estimate_accepts_explicit_historical_quote_rate():
    candidate = {
        "product_id": "historical_quote:line-1",
        "designation": "Béton de propreté",
        "unit": "m3",
        "price": 850,
        "currency": "MAD",
        "score": 88,
        "source_type": "historical_quote",
        "raw": {
            "source_file": "quote-2026.xlsx",
            "price_type": "historical_quote_ht",
                "pricing_scope": "construction_work_ratebook",
                "pricing_kind": "installed_work",
            "validity_date": "2099-12-31",
        },
    }

    result = build_preliminary_estimate(
        [{"description_raw": "Béton de propreté", "quantity": 2, "unit_code": "m3"}],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 1
    assert result["lines"][0]["price_basis"] == "historical_quote_ht"
    assert result["lines"][0]["price_valid_until"] == "2099-12-31"
    assert result["lines"][0]["pricing_scope"] == "construction_work_ratebook"
    assert result["lines"][0]["pricing_kind"] == "installed_work"
    assert result["lines"][0]["line_total_ht"] == 1700


def test_estimate_rejects_expired_historical_quote_rate():
    candidate = {
        "product_id": "historical_quote:expired",
        "designation": "Béton de propreté",
        "unit": "m3",
        "price": 850,
        "currency": "MAD",
        "score": 88,
        "source_type": "historical_quote",
        "raw": {
            "source_file": "quote-expired.xlsx",
            "price_type": "historical_quote_ht",
            "validity_date": "2000-01-01",
        },
    }

    result = build_preliminary_estimate(
        [{"description_raw": "Béton de propreté", "quantity": 2, "unit_code": "m3"}],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["warnings"] == ["price_expired"]
    assert result["lines"][0]["candidate_alternatives"][0]["rejection_reason"] == "price_expired"


def test_estimate_keeps_pack_price_for_review_without_explicit_pack_unit():
    candidate = {
        "product_id": "membrane-roll-4mm",
        "supplier_id": "supplier-1",
        "designation": "Membrane bitumineuse 4 mm ardoisee rouleau",
        "unit": "rouleau",
        "price": 425.66,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {
            "price_type": "supplier_listed_ht",
            "specifications": {"pack_quantity": 10},
        },
    }

    result = build_preliminary_estimate(
        [{"description_raw": "Membrane bitumineuse autoprotegee 4 mm", "quantity": 560, "unit_code": "m2"}],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["warnings"] == ["no_unit_and_currency_compatible_match"]


def test_estimate_prices_only_real_compatible_supplier_products():
    candidates = [
        {
            "product_id": "wrong-unit",
            "supplier_id": "s1",
            "designation": "Tube",
            "unit": "u",
            "price": 10,
            "currency": "MAD",
            "score": 80,
            "source_type": "supplier_product",
            "raw": {"source_file": "catalogue.xlsx"},
            "match_reasons": ["technical token match"],
        },
        {
            "product_id": "right-unit",
            "supplier_id": "s2",
            "designation": "Tube acier",
            "unit": "m",
            "price": 12.5,
            "currency": "MAD",
            "score": 70,
            "source_type": "supplier_product",
            "raw": {
                "source_file": "supplier-quote.xlsx",
                "details": '{"source_url":"https://supplier.example/catalogue"}',
            },
            "match_reasons": ["unit-compatible match"],
        },
    ]

    seen = {}

    def supplier_matcher(*_args, **kwargs):
        seen.update(kwargs)
        return candidates

    result = build_preliminary_estimate(
        [{
            "line_item_id": 4,
            "description_raw": "Tube acier",
            "quantity": 4,
            "unit_code": "ml",
            "line_type": "product",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=supplier_matcher,
    )

    assert result["auto_priced_line_count"] == 1
    assert result["price_coverage"] == 1
    assert result["subtotal_ht"] == 50
    assert result["lines"][0]["product_id"] == "right-unit"
    assert result["lines"][0]["source_file"] == "supplier-quote.xlsx"
    assert result["lines"][0]["source_url"] == "https://supplier.example/catalogue"
    assert seen["supplier_only"] is True


def test_default_match_threshold_keeps_low_score_candidate_for_review():
    candidate = {
        "product_id": "p-low-score",
        "supplier_id": "s1",
        "designation": "Prise RJ45 CAT6A FTP",
        "unit": "u",
        "price": 38.25,
        "currency": "MAD",
        "score": 29,
        "source_type": "supplier_product",
    }
    result = build_preliminary_estimate(
        [{"description_raw": "Connecteur RJ45 CAT6A blindé", "quantity": 12, "unit_code": "u"}],
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["warnings"] == ["no_confident_priced_match"]
    assert result["lines"][0]["candidate_alternatives"][0]["rejection_reason"] == "below_min_match_score"


def test_approved_supplier_selection_is_reused_after_rebuild_without_rematching():
    line = {
        "line_item_id": 31,
        "description_raw": "Prise RJ45 CAT6A FTP",
        "quantity": 4,
        "unit_code": "u",
        "selected_product_id": "approved-product",
        "selected_supplier_id": "supplier-1",
        "price_source": "review_approved_supplier_product",
        "price_provenance": {
            "kind": "supplier_product_selection",
            "product_id": "approved-product",
            "supplier_id": "supplier-1",
            "product_designation": "Prise RJ45 CAT6A FTP avec plastron",
            "line_designation": "Prise RJ45 CAT6A FTP",
            "line_unit": "u",
            "unit": "u",
            "price": "38.25",
            "currency": "MAD",
            "price_basis": "supplier_listed_ht",
            "source_url": "https://supplier.example/product",
            "source_file": "supplier-catalogue.csv",
            "reviewer_id": "estimator-1",
            "approved_at": "2026-12-10T10:00:00+00:00",
            "reason": "Checked against the supplier listing.",
            "score": 36.0,
        },
    }

    def should_not_rematch(*_args, **_kwargs):
        raise AssertionError("a persisted human selection must be reused")

    result = build_preliminary_estimate([line], matcher=should_not_rematch)

    assert result["auto_priced_line_count"] == 0
    assert result["review_approved_line_count"] == 1
    assert result["priced_line_count"] == 1
    assert result["price_coverage"] == 1
    assert result["subtotal_ht"] == 153
    assert result["lines"][0]["automation_status"] == "review_approved"
    assert result["lines"][0]["reviewed_by"] == "estimator-1"
    assert "human_approved_price_selection" in result["lines"][0]["warnings"]


def test_changed_designation_invalidates_approved_supplier_selection_without_fallback():
    line = {
        "line_item_id": 32,
        "description_raw": "Prise RJ45 CAT6A FTP IP55",
        "quantity": 4,
        "unit_code": "u",
        "selected_product_id": "approved-product",
        "price_provenance": {
            "product_id": "approved-product",
            "line_designation": "Prise RJ45 CAT6A FTP",
            "line_unit": "u",
            "price": "38.25",
            "unit": "u",
            "currency": "MAD",
            "price_basis": "supplier_listed_ht",
            "reviewer_id": "estimator-1",
        },
    }

    result = build_preliminary_estimate(
        [line],
        matcher=lambda *_args, **_kwargs: [
            {
                "product_id": "different-product",
                "supplier_id": "supplier-2",
                "designation": "Prise RJ45 CAT6A FTP IP55",
                "unit": "u",
                "price": 40,
                "currency": "MAD",
                "score": 95,
                "source_type": "supplier_product",
                "raw": {"price_type": "supplier_listed_ht"},
            }
        ],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["review_approved_line_count"] == 0
    assert result["lines"][0]["warnings"] == ["approved_price_selection_stale"]


def test_estimate_withholds_totals_when_no_price_is_available():
    result = build_preliminary_estimate(
        [{"line_item_id": 8, "description_raw": "CCTP requirement", "quantity": 2, "unit_code": "u"}],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["subtotal_ht"] is None
    assert result["total_cost_ht"] is None
    assert result["lines"][0]["automation_status"] == "needs_review"
    assert "no_catalogue_match" in result["lines"][0]["warnings"]


def test_estimate_rejects_priced_match_without_critical_technical_evidence():
    candidate = {
        "product_id": "p-cat6a",
        "supplier_id": "s1",
        "designation": "Cable CAT6A F/FTP",
        "unit": "m",
        "price": 10,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Câblage Cat 6A F/FTP 4 paires 100 Ohms",
            "quantity": 600,
            "unit_code": "ml",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["automation_status"] == "needs_review"
    assert "technical_compatibility_unproven" in result["lines"][0]["warnings"]
    assert result["lines"][0]["candidate_alternatives"][0]["product_id"] == "p-cat6a"
    assert result["lines"][0]["candidate_alternatives"][0]["rejection_reason"] == "technical_compatibility_unproven"


def test_estimate_rejects_different_waterproofing_thickness():
    candidate = {
        "product_id": "membrane-2mm",
        "supplier_id": "s1",
        "designation": "Membrane bitumeuse autoprotegee 2 mm",
        "unit": "m2",
        "price": 103,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Membrane bitumeuse autoprotegee 4 mm",
            "quantity": 560,
            "unit_code": "m2",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert "technical_compatibility_unproven" in result["lines"][0]["warnings"]


def test_installed_waterproofing_line_cannot_use_supplier_membrane_price():
    candidate = {
        "product_id": "membrane-4mm",
        "supplier_id": "s1",
        "designation": "Membrane bitumineuse autoprotegee 4 mm",
        "unit": "m2",
        "price": 42.57,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {"price_type": "supplier_listed_ht"},
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Etancheite monocouche autoprotegee de 4 mm",
            "quantity": 560,
            "unit_code": "m2",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["pricing_scope"] == "construction_work_ratebook"
    assert result["lines"][0]["warnings"] == ["pricing_scope_incompatible"]


def test_estimate_rejects_missing_ip20_evidence():
    candidate = {
        "product_id": "p-cat6a-ip-unknown",
        "supplier_id": "s1",
        "designation": "Prise RJ45 CAT6A FTP avec plastron",
        "unit": "u",
        "price": 38.25,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Prise RJ45 CAT6A FTP blindée IP20",
            "quantity": 2,
            "unit_code": "u",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["automation_status"] == "needs_review"
    assert "technical_compatibility_unproven" in result["lines"][0]["warnings"]


def test_estimate_does_not_price_unspecified_ppr_diameter_from_one_size():
    candidate = {
        "product_id": "ppr-20",
        "supplier_id": "s1",
        "designation": "Tube PPR 20 ø (1m)",
        "unit": "m",
        "price": 16,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {
            "price_type": "supplier_listed_ht",
            "specifications": {"diameter_mm": 20, "length_m": 1},
        },
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Tube en PPR de tout diamètre",
            "quantity": 100,
            "unit_code": "m",
        }],
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert result["lines"][0]["automation_status"] == "needs_review"
    assert "technical_compatibility_unproven" in result["lines"][0]["warnings"]


def test_estimate_does_not_expose_weak_generic_token_candidate():
    result = build_preliminary_estimate(
        [{
            "description_raw": "Tube en PPR de tout diametre",
            "quantity": 100,
            "unit_code": "m",
        }],
        matcher=lambda *_args, **_kwargs: [{
            "product_id": "unrelated-light",
            "supplier_id": "s1",
            "designation": "Reglette etanche 1 tube avec vasque 36 W",
            "unit": "u",
            "price": 120,
            "currency": "MAD",
            "score": 10.0,
            "source_type": "supplier_product",
            "match_reasons": ["normalized token match"],
        }],
    )

    assert result["lines"][0]["warnings"] == ["no_catalogue_match"]
    assert result["lines"][0]["candidate_alternatives"] == []


def test_estimate_rejects_explicit_unknown_price_basis():
    candidate = {
        "product_id": "p-unknown-tax",
        "supplier_id": "s1",
        "designation": "Membrane 4 mm",
        "unit": "m2",
        "price": 44,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {
            "details": '{"price_type":"public_listed_unknown_tax"}',
        },
    }
    result = build_preliminary_estimate(
        [{
            "description_raw": "Etancheite monocouche de 4 mm",
            "quantity": 10,
            "unit_code": "m2",
        }],
        config=EstimateConfig(target_currency="MAD"),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["auto_priced_line_count"] == 0
    assert "price_basis_unverified" in result["lines"][0]["warnings"]


def test_estimate_adds_configured_cost_and_margin_without_fabricating_price():
    candidate = {
        "product_id": "p1",
        "supplier_id": "s1",
        "unit": "u",
        "price": 100,
        "currency": "MAD",
        "score": 90,
        "source_type": "supplier_product",
        "raw": {"source_file": "catalogue.xlsx"},
    }
    result = build_preliminary_estimate(
        [{"description_raw": "Pompe", "quantity": 2, "unit_code": "u"}],
        config=EstimateConfig(
            target_currency="MAD",
            labor_pct=Decimal("10"),
            transport_pct=Decimal("5"),
            overhead_pct=Decimal("5"),
            margin_pct=Decimal("20"),
        ),
        matcher=lambda *_args, **_kwargs: [candidate],
    )

    assert result["subtotal_ht"] == 200
    assert result["total_cost_ht"] == 240
    assert result["total_sell_ht"] == 300


def test_estimate_does_not_sum_mixed_currencies_without_fx():
    candidates = [
        {
            "product_id": "mad-product",
            "supplier_id": "s1",
            "unit": "u",
            "price": 100,
            "currency": "MAD",
            "score": 90,
            "source_type": "supplier_product",
        },
        {
            "product_id": "eur-product",
            "supplier_id": "s2",
            "unit": "u",
            "price": 10,
            "currency": "EUR",
            "score": 90,
            "source_type": "supplier_product",
        },
    ]
    result = build_preliminary_estimate(
        [
            {"description_raw": "Article MAD", "quantity": 1, "unit_code": "u"},
            {"description_raw": "Article EUR", "quantity": 1, "unit_code": "u"},
        ],
        matcher=lambda requirement, **_kwargs: [
            candidates[0] if "MAD" in requirement["designation"] else candidates[1]
        ],
    )

    assert result["subtotal_ht"] is None
    assert result["total_cost_ht"] is None
    assert any("Multiple currencies" in warning for warning in result["warnings"])


def test_project_estimate_endpoint_persists_result(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/projects")
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_summary",
        lambda _project_id: {"project_id": 3, "name": "AO-3"},
    )
    monkeypatch.setattr(
        "app.api.projects.repo_unified.list_project_estimate_lines",
        lambda _project_id: [{"description_raw": "Ciment", "quantity": 1, "unit_code": "u"}],
    )
    monkeypatch.setattr(
        "app.api.projects.build_preliminary_estimate",
        lambda lines, config: {"status": "preliminary", "lines": [], "price_coverage": 0},
    )
    monkeypatch.setattr(
        "app.api.projects.repo_unified.create_estimate_run",
        lambda project_id, estimate, config: {
            "estimate_id": "e1",
            "project_id": project_id,
            "status": estimate["status"],
            "lines": estimate["lines"],
        },
    )

    response = TestClient(app).post("/projects/3/estimate", json={"target_currency": "MAD"})

    assert response.status_code == 200
    assert response.json()["estimate_id"] == "e1"
    assert response.json()["project_id"] == 3


def test_project_estimate_alternative_approval_requires_explicit_review(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/projects")
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_summary",
        lambda _project_id: {"project_id": 3, "name": "AO-3"},
    )
    calls = {}

    def approve(*args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return {"estimate_id": "e1", "project_id": 3, "priced_line_count": 1}

    monkeypatch.setattr("app.api.projects.repo_unified.approve_estimate_alternative", approve)
    response = TestClient(app).post(
        "/projects/3/estimate/latest/lines/21/approve-alternative",
        json={
            "product_id": "p1",
            "reviewer_id": "estimator-1",
            "reason": "Verified against the supplier quote.",
            "confirm_technical_compatibility": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["priced_line_count"] == 1
    assert calls["args"] == (3, 21, "p1")
    assert calls["kwargs"]["reviewer_id"] == "estimator-1"
