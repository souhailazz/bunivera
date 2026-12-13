from __future__ import annotations

import pytest

from app.api import chat
from app.pipeline import orchestrator
from app.pipeline.spec_validation import (
    attribute_from_validated,
    clean_ocr_noise,
    filter_trusted_spec_dict,
    validate_attribute_spec,
)
from app.search import alias_memory, product_index, product_search
from app.search.schemas import ChatRecommendationRequest, ProductSearchResult


def _validated_fixture_specs():
    cleaned_designation = clean_ocr_noise("POMPEPOMPE DEDE CIRCULATIONCIRCULATION POS.POS. 48,100.0048,100.00")
    assert cleaned_designation == "POMPE DE CIRCULATION POS. 48,100.00"

    context = (
        f"{cleaned_designation} ref 30RQ-100R_327 model T-50C2-2.2 "
        "fusible thermique 74o C classement EI120S debit"
    )
    attrs = [
        {"attribute_name": "temperature", "value_text": "11034472", "raw_match": "11034472", "unit_code": "°C"},
        {"attribute_name": "temperature", "value_text": "11040454", "raw_match": "11040454", "unit_code": "°C"},
        {"attribute_name": "temperature", "value_text": "11090510", "raw_match": "11090510", "unit_code": "°C"},
        {"attribute_name": "temperature", "value_text": "327", "raw_match": "30RQ-100R_327", "unit_code": "°C"},
        {"attribute_name": "temperature", "value_text": "50", "raw_match": "T-50C2-2.2", "unit_code": "°C"},
        {"attribute_name": "temperature", "value_text": "05 22 35 21 40", "raw_match": "05 22 35 21 40", "unit_code": "°C"},
        {"attribute_name": "fire_rating", "value_text": "EI120S", "raw_match": "EI120S"},
        {"attribute_name": "temperature", "value_text": "74o C", "raw_match": "fusible thermique 74o C", "unit_code": "°C"},
        {"attribute_name": "flow_rate", "value_text": "1 000", "raw_match": "1 000 m3/h", "unit_code": "m3/h"},
        {"attribute_name": "flow_rate", "value_text": "1 001", "raw_match": "1 001 m3/h", "unit_code": "m3/h"},
        {"attribute_name": "flow_rate", "value_text": "7.000", "raw_match": "7.000 m3/h", "unit_code": "m3/h"},
        {"attribute_name": "power", "value_text": "12", "raw_match": "12 kWkW", "unit_code": "kW"},
    ]
    audited = [validate_attribute_spec(attr, context_text=context, source_document="bad-fixture.pdf", source_row=i) for i, attr in enumerate(attrs, 1)]
    trusted_attrs = [attribute_from_validated(spec) for spec in audited if spec.validation_status == "valid"]
    return cleaned_designation, audited, trusted_attrs


def test_bad_data_fixture_stays_out_of_trusted_search_rag_cps_and_aliases(monkeypatch):
    designation, audited, trusted_attrs = _validated_fixture_specs()
    trusted_temperatures = [spec.normalized_value for spec in audited if spec.type == "temperature" and spec.validation_status == "valid"]
    trusted_flow_rates = [spec.normalized_value for spec in audited if spec.type == "flow_rate" and spec.validation_status == "valid"]

    assert 11034472 not in trusted_temperatures
    assert 11040454 not in trusted_temperatures
    assert 11090510 not in trusted_temperatures
    assert 327 not in trusted_temperatures
    assert 50 not in trusted_temperatures
    assert 74 in trusted_temperatures
    assert 1000 in trusted_flow_rates
    assert 1001 in trusted_flow_rates
    assert 7000 in trusted_flow_rates
    assert any(spec.validation_status == "rejected" for spec in audited)
    assert any(spec.raw_match == "05 22 35 21 40" and spec.validation_status != "valid" for spec in audited)
    assert any(spec.type == "fire_rating" and spec.normalized_value == "EI120S" for spec in audited)

    raw_product_specs = {
        "temperature_code": "11090510 °C",
        "temperature_model": "T-50C2-2.2",
        "temperature_carrier_ref": "327 °C",
        "temperature_fusible": "fusible thermique 74o C",
        "fire_rating": "EI120S",
        "flow_rate_primary": "1 000 m3/h",
        "flow_rate_secondary": "1 001 m3/h",
        "flow_rate_max": "7.000 m3/h",
        "power_kw": "12 kWkW",
    }
    trusted_specs, indexed_audit = filter_trusted_spec_dict(raw_product_specs, context_text=designation)
    assert trusted_specs["fire_rating"] == "EI120S"
    assert trusted_specs["flow_rate_primary"] == 1000
    assert trusted_specs["flow_rate_secondary"] == 1001
    assert trusted_specs["flow_rate_max"] == 7000
    assert "temperature_code" not in trusted_specs
    assert any(spec.validation_status != "valid" for spec in indexed_audit)

    product_row = {
        "product_id": "p-trusted",
        "id": "p-trusted",
        "supplier_id": "s1",
        "fournisseur_id": "s1",
        "designation": designation,
        "reference": "EI120S-POMPE",
        "marque": "Example Customer",
        "categorie": "CVC",
        "unite": "u",
        "supplier_name": "Supplier One",
        "specifications": raw_product_specs,
        "source_type": "supplier_product",
    }
    search_text = product_index.build_product_search_text(product_row)
    assert "11090510" not in search_text
    assert "T-50C2" not in search_text
    assert "50 °C" not in search_text
    assert "EI120S" in search_text
    assert "1000" in search_text

    monkeypatch.setattr(product_search.repo_unified, "search_product_candidates", lambda *args, **kwargs: [product_row])
    monkeypatch.setattr(product_search.alias_memory, "get_aliases", lambda *args, **kwargs: [])
    results = product_search.search_products("pompe circulation EI120S 1000 m3/h", limit=3)
    assert results
    assert "11090510" not in str(results[0].raw)

    stored_messages = []

    class FakeGemini:
        api_key = None

        def __init__(self, *args, **kwargs):
            pass

        def generate(self, *args, **kwargs):
            return ""

    monkeypatch.setattr(chat, "GeminiService", FakeGemini)
    monkeypatch.setattr(chat.repo_unified, "create_chat_session", lambda **kwargs: {"id": kwargs.get("session_id") or "fixture-session"})
    monkeypatch.setattr(chat.repo_unified, "add_chat_message", lambda **kwargs: stored_messages.append(kwargs) or {"id": f"m{len(stored_messages)}"})
    monkeypatch.setattr(chat.product_search, "match_requirement", lambda *args, **kwargs: results)
    chat_response = chat.build_recommendation_response(
        ChatRecommendationRequest(message="Je cherche une pompe de circulation EI120S 1000 m3/h", session_id="fixture-session")
    )
    assert chat_response["context_used"] is True
    assert "11090510" not in str(chat_response["matched_products"])
    assert "11090510" not in str(stored_messages[-1]["metadata"]["matched_products"])

    stored_requirements = []
    stored_matches = []
    monkeypatch.setattr(orchestrator.repo_unified, "create_cps_requirement", lambda **kwargs: stored_requirements.append(kwargs) or {"id": "req1", **kwargs})
    monkeypatch.setattr(orchestrator.repo_unified, "create_requirement_match", lambda **kwargs: stored_matches.append(kwargs) or {"id": "match1", **kwargs})
    monkeypatch.setattr(product_search, "match_requirement", lambda *args, **kwargs: results)
    cps_summary = orchestrator.persist_cps_requirements_for_result(
        {"lignes": [{"designation": designation, "quantite": "1", "unite": "u", "attributes": trusted_attrs}]},
        {"document_id": 42},
    )
    assert cps_summary == {"requirements": 1, "matches": 1}
    assert "11090510" not in str(stored_matches)
    assert "T-50C2" not in str(stored_matches)

    aliases = []
    monkeypatch.setattr(alias_memory.repo_unified, "upsert_search_alias", lambda **kwargs: aliases.append(kwargs) or kwargs)
    with pytest.raises(ValueError):
        alias_memory.record_alias(
            failed_query="11090510 °C",
            successful_query="11090510 °C",
            product_id="p-trusted",
        )
    with pytest.raises(ValueError):
        alias_memory.record_alias(
            failed_query="05 22 35 21 40",
            successful_query="copie",
            supplier_id="s1",
        )
    assert aliases == []
