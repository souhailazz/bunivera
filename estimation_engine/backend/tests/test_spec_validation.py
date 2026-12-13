from app.pipeline.spec_validation import (
    clean_ocr_noise,
    filter_trusted_spec_dict,
    parse_spec_number,
    validate_attribute_spec,
)
from app.search.product_index import build_product_search_text
from app.search.product_search import _trusted_raw


def _temp(raw: str, context: str = ""):
    return validate_attribute_spec(
        {
            "attribute_name": "temperature",
            "attribute_name_raw": "Température",
            "value_text": raw,
            "raw_match": raw,
            "unit_code": "°C",
        },
        context_text=context,
    )


def test_ocr_duplicate_cleanup():
    assert clean_ocr_noise("POMPEPOMPE DEDE CIRCULATIONCIRCULATION") == "POMPE DE CIRCULATION"
    assert clean_ocr_noise("POS.POS.") == "POS."
    assert clean_ocr_noise("48,100.0048,100.00") == "48,100.00"
    assert clean_ocr_noise("kWkW") == "kW"


def test_temperature_rejects_codes_and_noise():
    for raw in ["11034472", "11040454", "11090510", "327", "50", "05 22 35 21 40"]:
        spec = _temp(raw, context=f"Model 30RQ-100R_327 T-50C2-2.2 reference {raw}")
        assert spec.validation_status == "rejected"


def test_temperature_accepts_explicit_thermal_context():
    spec = _temp("74o C", context="fusible thermique 74o C")

    assert spec.validation_status == "valid"
    assert spec.normalized_value == 74
    assert spec.unit == "°C"


def test_fire_rating_is_not_temperature():
    spec = validate_attribute_spec(
        {
            "attribute_name": "temperature",
            "value_text": "EI120S",
            "raw_match": "EI120S",
        },
        context_text="classement EI120S",
    )

    assert spec.type == "fire_rating"
    assert spec.validation_status == "valid"
    assert spec.normalized_value == "EI120S"


def test_flow_rate_locale_parsing():
    assert parse_spec_number("1 000 m3/h") == 1000
    assert parse_spec_number("1 001 m3/h") == 1001
    assert parse_spec_number("7.000 m3/h") == 7000
    assert parse_spec_number("2.500 m³/h") == 2500

    spec = validate_attribute_spec(
        {
            "attribute_name": "flow_rate",
            "value_text": "1 000",
            "raw_match": "1 000 m3/h",
            "unit_code": "m3/h",
        }
    )
    assert spec.validation_status == "valid"
    assert spec.normalized_value == 1000


def test_rejected_specs_are_not_indexed_or_ragged():
    row = {
        "product_id": "p1",
        "designation": "Pompe de circulation",
        "reference": "POM-1",
        "supplier_name": "Supplier",
        "specifications": {"temperature": "11090510 °C", "flow_rate": "1 000 m3/h"},
    }

    indexed = build_product_search_text(row)
    raw = _trusted_raw(row)

    assert "11090510" not in indexed
    assert "11090510" not in str(raw)
    assert "flow_rate" in indexed
    assert raw["specifications"]["flow_rate"] == 1000


def test_filter_trusted_specs_keeps_valid_power_pressure_flow_fire_rating():
    trusted, audited = filter_trusted_spec_dict(
        {
            "power_kw": "12 kW",
            "pressure_pa": "300 Pa",
            "flow_rate_m3h": "1 000 m3/h",
            "fire_rating": "EI120S",
            "temperature": "T-50C2-2.2",
        },
        context_text="CTA EI120S puissance pression debit",
    )

    assert trusted["power_kw"] == 12
    assert trusted["pressure_pa"] == 300
    assert trusted["flow_rate_m3h"] == 1000
    assert trusted["fire_rating"] == "EI120S"
    assert "temperature" not in trusted
    assert any(spec.validation_status == "rejected" for spec in audited)


def test_filter_trusted_specs_preserves_alphanumeric_compatibility_values():
    trusted, _ = filter_trusted_spec_dict(
        {
            "cable_type": "H07RN-F",
            "conductors": "3G",
            "impedance": "100 ohm",
            "section_mm2": "2.5",
        },
        context_text="Rallonge électrique H07RN-F 3G",
    )

    assert trusted["cable_type"] == "H07RN-F"
    assert trusted["conductors"] == "3G"
    assert trusted["impedance"] == "100 ohm"
    assert trusted["section_mm2"] == 2.5


def test_filter_trusted_specs_preserves_dimensions_and_format():
    trusted, _ = filter_trusted_spec_dict(
        {
            "dimensions": "500x200x200 mm",
            "format": "bloc creux",
            "class": "B30",
        },
        context_text="Agglo 20 bloc creux B30",
    )

    assert trusted["dimensions"] == "500x200x200 mm"
    assert trusted["format"] == "bloc creux"
    assert trusted["class"] == "B30"


def test_catalogue_identity_values_remain_alphanumeric_text():
    trusted, _ = filter_trusted_spec_dict(
        {
            "connector": "RJ45 male",
            "reference": "SPL-106FTP-CAT6A",
            "standard": "ANSI/TIA-568.2-D CAT6A",
        },
        context_text="RJ45 CAT6A connector",
    )

    assert trusted["connector"] == "RJ45 male"
    assert trusted["reference"] == "SPL-106FTP-CAT6A"
    assert trusted["standard"] == "ANSI/TIA-568.2-D CAT6A"


def test_catalogue_validity_dates_remain_exact_evidence_text():
    trusted, _ = filter_trusted_spec_dict(
        {"valid_until": "2026-01-15", "capacity_kg": 6},
        context_text="extincteur poudre ABC 6 kg",
    )

    assert trusted["valid_until"] == "2026-01-15"
    assert trusted["capacity_kg"] == 6

