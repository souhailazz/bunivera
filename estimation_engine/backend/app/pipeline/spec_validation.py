from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

from ..extractors.normalizer import clean_str, normalize_text

ValidationStatus = Literal["valid", "rejected", "needs_review"]


@dataclass(frozen=True)
class ValidatedSpec:
    type: str
    value: str | None
    unit: str | None
    raw_match: str | None
    normalized_value: float | str | None
    confidence: float
    source_document: str | None = None
    source_page: int | None = None
    source_row: int | None = None
    source_span_id: int | None = None
    validation_status: ValidationStatus = "valid"
    rejection_reason: str | None = None
    attribute_group: str | None = None
    attribute_name: str | None = None
    attribute_name_raw: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_PHONE_RE = re.compile(r"(?:\+212\s*)?(?:0|\(0\))?[1-9](?:[\s.\-]?\d{2}){4}")
_DATE_RE = re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}[/-]\d{1,2}[/-]\d{1,2}\b")
_LONG_CODE_RE = re.compile(r"^\d{6,}$")
_MODEL_CODE_RE = re.compile(r"\b[A-Z]{1,5}[-_/]?\d+[A-Z0-9._/-]*\b", re.IGNORECASE)
_FIRE_RATING_RE = re.compile(r"\b(?:EI|CF)\s*\d{2,3}\s*S?\b", re.IGNORECASE)
_DIMENSION_VALUE_RE = re.compile(r"\b\d{2,5}\s*x\s*\d{2,5}(?:\s*x\s*\d{2,5})?\b", re.IGNORECASE)
_TEMP_CONTEXT_RE = re.compile(
    r"(?:°\s*c\b|\bo\s*c\b|\bdeg(?:res?|r[ée]s?)?\s*c\b|\bdegr[ée]s?\s*c\b|"
    r"\btemp(?:\.|erature|érature)?\b|\bthermique\b|\bfusible\b)",
    re.IGNORECASE,
)
_FLOW_UNIT_RE = re.compile(r"m\s*[³3]\s*/?\s*h|m3\s*/?\s*h", re.IGNORECASE)


def clean_ocr_noise(value: Any) -> str | None:
    """Repair common adjacent OCR duplications while preserving the raw source elsewhere."""
    text = clean_str(value)
    if not text:
        return None
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\b([A-Za-zÀ-ÿ]{2,})(?:\1)\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b([A-Za-zÀ-ÿ]{1,5})\.\1\.", r"\1.", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(kW)(?:\1)+\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(POS)\.(?:\1\.)+\b", r"\1.", text, flags=re.IGNORECASE)
        text = re.sub(
            r"(\d{1,3}(?:[ ,]\d{3})*(?:[.,]\d{2}))\1",
            r"\1",
            text,
        )
        text = re.sub(r"\b(\d+(?:[.,]\d+)?)(?:\s+\1\b)+", r"\1", text)
        text = re.sub(r"\s+", " ", text).strip()
    return text or None


def parse_spec_number(value: Any) -> float | None:
    if value is None:
        return None
    text = clean_str(value)
    if not text:
        return None
    match = re.search(r"-?\d[\d\s\u00a0.,]*", text)
    if not match:
        return None
    token = match.group(0).replace("\u00a0", " ").strip()
    compact = re.sub(r"\s+", "", token)
    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            compact = compact.replace(".", "").replace(",", ".")
        else:
            compact = compact.replace(",", "")
    elif "," in compact:
        if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", compact):
            compact = compact.replace(",", "")
        else:
            compact = compact.replace(",", ".")
    elif "." in compact and re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", compact):
        compact = compact.replace(".", "")
    try:
        return float(compact)
    except ValueError:
        return None


def validate_attribute_spec(
    attr: dict[str, Any],
    *,
    context_text: str | None = None,
    source_document: str | None = None,
    source_page: int | None = None,
    source_row: int | None = None,
    source_span_id: int | None = None,
) -> ValidatedSpec:
    name = normalize_text(str(attr.get("attribute_name") or attr.get("name") or "spec")).replace(" ", "_")
    raw_name = clean_str(attr.get("attribute_name_raw") or attr.get("raw_name") or name)
    value_text = clean_ocr_noise(attr.get("value_text") or attr.get("text") or attr.get("value"))
    raw_match = clean_str(attr.get("raw_match") or attr.get("source_excerpt") or value_text)
    unit = normalize_unit_for_spec(attr.get("unit_code") or attr.get("unit"), name=name)
    context = clean_ocr_noise(context_text) or ""
    joined = " ".join(part for part in (raw_name, raw_match, context) if part)
    source_joined = " ".join(part for part in (raw_match, context) if part)
    number = attr.get("value_number")
    if number in (None, ""):
        number = parse_spec_number(value_text)
    else:
        try:
            number = float(number)
        except (TypeError, ValueError):
            number = parse_spec_number(number)

    spec_type = (
        "dimensions"
        if _DIMENSION_VALUE_RE.search(" ".join(part for part in (raw_match, value_text, raw_name) if part))
        else canonical_spec_type(name, unit, raw_name, joined)
    )
    if spec_type == "dimensions":
        unit = "mm"
        dimension_match = _DIMENSION_VALUE_RE.search(" ".join(part for part in (raw_match, value_text) if part))
        if dimension_match:
            value_text = dimension_match.group(0)
    if spec_type == "fire_rating":
        fire = _FIRE_RATING_RE.search(joined)
        return _result(
            attr,
            spec_type=spec_type,
            value=fire.group(0).replace(" ", "").upper() if fire else value_text,
            unit=None,
            raw_match=raw_match,
            normalized_value=fire.group(0).replace(" ", "").upper() if fire else value_text,
            confidence=0.92 if fire else 0.55,
            status="valid" if fire else "needs_review",
            reason=None if fire else "fire rating context is weak",
            source_document=source_document,
            source_page=source_page,
            source_row=source_row,
            source_span_id=source_span_id,
        )

    if spec_type == "temperature":
        return _validate_temperature(
            attr,
            number=number,
            unit=unit,
            raw_match=raw_match,
            context=source_joined,
            source_document=source_document,
            source_page=source_page,
            source_row=source_row,
            source_span_id=source_span_id,
        )

    if spec_type in {"flow_rate", "nominal_flow_rate", "qmin_rt", "qmax_rt"}:
        return _validate_flow_rate(
            attr,
            number=number,
            unit=unit or "m3/h",
            raw_match=raw_match,
            context=joined,
            source_document=source_document,
            source_page=source_page,
            source_row=source_row,
            source_span_id=source_span_id,
        )

    status: ValidationStatus = "valid"
    reason = None
    confidence = 0.82
    if spec_type in {"power", "pressure"} and number is None:
        status = "needs_review"
        reason = "numeric value missing"
        confidence = 0.48

    return _result(
        attr,
        spec_type=spec_type,
        value=value_text,
        unit=unit,
        raw_match=raw_match,
        normalized_value=number if number is not None else value_text,
        confidence=confidence,
        status=status,
        reason=reason,
        source_document=source_document,
        source_page=source_page,
        source_row=source_row,
        source_span_id=source_span_id,
    )


def trusted_attributes(attrs: list[dict[str, Any]], *, context_text: str | None = None) -> list[dict[str, Any]]:
    trusted: list[dict[str, Any]] = []
    for attr in attrs:
        validated = validate_attribute_spec(attr, context_text=context_text)
        if validated.validation_status != "valid":
            continue
        trusted.append(attribute_from_validated(validated))
    return trusted


def filter_trusted_spec_dict(specs: Any, *, context_text: str | None = None) -> tuple[dict[str, Any], list[ValidatedSpec]]:
    if not isinstance(specs, dict):
        return {}, []
    trusted: dict[str, Any] = {}
    audited: list[ValidatedSpec] = []
    # These fields carry identity/compatibility semantics. A value such as
    # ``H07RN-F``, ``3G`` or ``100 ohm`` must not be reduced to its first
    # number by the generic numeric parser; doing so silently changes the
    # product specification and can create false technical matches.
    text_preserving_keys = {
        "cable_type", "conductors", "impedance", "material", "profile",
        "standard", "finish", "type", "format", "dimensions", "class",
        "voltage_range", "ip_rating",
        "shielding", "fire_rating", "color", "colour", "price_unit", "pack_unit",
        "length_unit", "unit",
        # Dates used for catalogue validity/provenance are evidence strings,
        # not engineering quantities. Preserve the exact source date rather
        # than reducing it to the first numeric token (for example 2026).
        "valid_until", "validity_date", "issue_date", "date",
        # Product identity and connection fields are often alphanumeric
        # (RJ45, SPL-106FTP-CAT6A, 8P8C). Preserve them as text instead of
        # reducing them to the first number found in the value.
        "connector", "reference", "model", "product_code", "sku",
        "catalog_reference",
    }
    for key, value in specs.items():
        attr = {
            "attribute_name": key,
            "attribute_name_raw": str(key),
            "value_text": str(value),
            "unit_code": _unit_from_spec_key(str(key)),
        }
        validated = validate_attribute_spec(attr, context_text=context_text)
        audited.append(validated)
        if validated.validation_status == "valid":
            normalized_key = normalize_text(str(key)).replace(" ", "_")
            if normalized_key in text_preserving_keys:
                trusted[key] = value
            else:
                trusted[key] = validated.normalized_value if isinstance(validated.normalized_value, (int, float)) else value
    return trusted, audited


def attribute_from_validated(spec: ValidatedSpec) -> dict[str, Any]:
    return {
        "attribute_group": spec.attribute_group or _group_for_spec(spec.type),
        "attribute_name": spec.attribute_name or spec.type,
        "attribute_name_raw": spec.attribute_name_raw or spec.type,
        "value_text": spec.value,
        "value_number": spec.normalized_value if isinstance(spec.normalized_value, (int, float)) else None,
        "unit_code": spec.unit,
        "source_page": spec.source_page,
        "source_excerpt": spec.raw_match,
        "value_json": {
            "validation_status": spec.validation_status,
            "confidence": spec.confidence,
            "raw_match": spec.raw_match,
        },
    }


def canonical_spec_type(name: str, unit: str | None, raw_name: str | None, context: str) -> str:
    norm_scope = normalize_text(" ".join(str(part or "") for part in (name, unit, raw_name)))
    norm = normalize_text(" ".join(str(part or "") for part in (name, unit, raw_name, context)))
    fire_scope = normalize_text(" ".join(str(part or "") for part in (name, raw_name)))
    if (
        _FIRE_RATING_RE.search(context)
        and unit not in {"kW", "W", "Pa", "bar", "m3/h", "°C"}
        and (
            "fire" in fire_scope
            or "feu" in fire_scope
            or "classement" in fire_scope
            or name == "temperature"
        )
    ):
        return "fire_rating"
    if "temperature" in norm_scope or "temp" in norm_scope or unit == "°C":
        return "temperature"
    if "dimension" in norm_scope or name in {"dimensions", "length", "width", "height"} or unit == "mm":
        return "dimensions"
    if "debit" in norm_scope or "flow" in norm_scope or unit == "m3/h":
        return "flow_rate"
    if "pression" in norm_scope or "pressure" in norm_scope or unit in {"Pa", "bar"}:
        return "pressure"
    if "puissance" in norm_scope or "power" in norm_scope or unit in {"kW", "W"}:
        return "power"
    if "temperature" in norm or "temp" in norm:
        return "temperature"
    if "debit" in norm or "flow" in norm:
        return "flow_rate"
    if "pression" in norm or "pressure" in norm:
        return "pressure"
    if "puissance" in norm or "power" in norm:
        return "power"
    return name or "spec"


def normalize_unit_for_spec(value: Any, *, name: str | None = None) -> str | None:
    raw = clean_str(value)
    norm = normalize_text(raw or "")
    if norm in {"c", "oc", "deg c", "degres c", "°c"} or raw in {"°C", "ºC"}:
        return "°C"
    if norm in {"m3/h", "m³/h", "m3h", "m³h"} or (raw and _FLOW_UNIT_RE.search(raw)):
        return "m3/h"
    if norm in {"kw"}:
        return "kW"
    if norm in {"w"}:
        return "W"
    if norm in {"pa"}:
        return "Pa"
    if norm in {"bar"}:
        return "bar"
    if norm in {"mm"}:
        return "mm"
    if name and "flow" in name:
        return "m3/h"
    return raw


def _validate_temperature(
    attr: dict[str, Any],
    *,
    number: float | None,
    unit: str | None,
    raw_match: str | None,
    context: str,
    source_document: str | None,
    source_page: int | None,
    source_row: int | None,
    source_span_id: int | None,
) -> ValidatedSpec:
    if not _TEMP_CONTEXT_RE.search(context):
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.05, status="rejected", reason="missing explicit temperature context", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if raw_match and (_PHONE_RE.search(raw_match) or _DATE_RE.search(raw_match)):
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.05, status="rejected", reason="phone/date token is not a temperature", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if raw_match and _looks_like_model_temperature_false_positive(raw_match, context):
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.04, status="rejected", reason="model/reference code is not a temperature", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if number is None:
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=None, confidence=0.1, status="rejected", reason="temperature value missing", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if abs(number) >= 100000 or _LONG_CODE_RE.fullmatch(str(int(abs(number))) if number.is_integer() else ""):
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.03, status="rejected", reason="long numeric code is not a temperature", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if number < -60 or number > 250:
        return _result(attr, spec_type="temperature", value=raw_match, unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.25, status="needs_review", reason="temperature outside sane HVAC/fire/plumbing range", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    return _result(attr, spec_type="temperature", value=str(_format_number(number)), unit=unit or "°C", raw_match=raw_match, normalized_value=number, confidence=0.9, status="valid", reason=None, source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)


def _validate_flow_rate(
    attr: dict[str, Any],
    *,
    number: float | None,
    unit: str,
    raw_match: str | None,
    context: str,
    source_document: str | None,
    source_page: int | None,
    source_row: int | None,
    source_span_id: int | None,
) -> ValidatedSpec:
    parsed = number
    if raw_match and _FLOW_UNIT_RE.search(context):
        parsed = parse_spec_number(raw_match)
    if parsed is None:
        return _result(attr, spec_type="flow_rate", value=raw_match, unit=unit, raw_match=raw_match, normalized_value=None, confidence=0.25, status="needs_review", reason="flow value missing", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    if parsed <= 0 or parsed > 1_000_000:
        return _result(attr, spec_type="flow_rate", value=raw_match, unit=unit, raw_match=raw_match, normalized_value=parsed, confidence=0.25, status="needs_review", reason="flow value outside expected range", source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)
    return _result(attr, spec_type="flow_rate", value=str(_format_number(parsed)), unit="m3/h", raw_match=raw_match, normalized_value=parsed, confidence=0.88, status="valid", reason=None, source_document=source_document, source_page=source_page, source_row=source_row, source_span_id=source_span_id)


def _result(
    attr: dict[str, Any],
    *,
    spec_type: str,
    value: Any,
    unit: str | None,
    raw_match: str | None,
    normalized_value: float | str | None,
    confidence: float,
    status: ValidationStatus,
    reason: str | None,
    source_document: str | None,
    source_page: int | None,
    source_row: int | None,
    source_span_id: int | None,
) -> ValidatedSpec:
    return ValidatedSpec(
        type=spec_type,
        value=clean_str(value),
        unit=unit,
        raw_match=raw_match,
        normalized_value=normalized_value,
        confidence=confidence,
        source_document=source_document,
        source_page=source_page,
        source_row=source_row,
        source_span_id=source_span_id,
        validation_status=status,
        rejection_reason=reason,
        attribute_group=clean_str(attr.get("attribute_group") or attr.get("group")) or _group_for_spec(spec_type),
        attribute_name=spec_type,
        attribute_name_raw=clean_str(attr.get("attribute_name_raw") or attr.get("raw_name") or attr.get("attribute_name") or spec_type),
    )


def _looks_like_model_temperature_false_positive(raw_match: str, context: str) -> bool:
    raw = raw_match.strip()
    norm_context = context.replace(" ", "")
    explicit_temperature_unit = bool(re.search(r"(?:°\s*C|º\s*C|o\s*C\b|deg\s*C|degr[ée]s?\s*C)", raw, re.IGNORECASE))
    explicit_thermal_context = bool(re.search(r"\b(?:fusible|thermique|temp(?:\.|erature|érature)?)\b", context, re.IGNORECASE))
    if explicit_temperature_unit and explicit_thermal_context:
        return False
    if _MODEL_CODE_RE.search(raw) and not re.search(r"°\s*C|\bo\s*C\b|deg", raw, re.IGNORECASE):
        return True
    if re.search(r"\d+[A-Z]\d", raw, re.IGNORECASE):
        return True
    if re.search(r"[A-Z]{1,5}[-_/]\d", norm_context, re.IGNORECASE) and not _TEMP_CONTEXT_RE.search(raw):
        return True
    return False


def _unit_from_spec_key(key: str) -> str | None:
    norm = normalize_text(key)
    if "flow" in norm or "debit" in norm or "m3h" in norm:
        return "m3/h"
    if "temperature" in norm or norm.startswith("temp"):
        return "°C"
    if "power" in norm or "puissance" in norm or "kw" in norm:
        return "kW"
    if "pressure" in norm or "pression" in norm:
        return "Pa"
    return None


def _group_for_spec(spec_type: str) -> str:
    if spec_type in {"power", "voltage", "input_power", "output_power", "power_min", "power_max"}:
        return "electrical"
    if spec_type in {"dimensions", "length", "width", "height", "weight"}:
        return "logistics"
    return "technical"


def _format_number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(float(value), 4)
