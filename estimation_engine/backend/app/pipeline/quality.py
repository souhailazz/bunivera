from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from ..extractors.normalizer import normalize_text
from ..customer_identity import configured_customer_markers, is_customer_identity


class PipelineValidationError(RuntimeError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("Pipeline validation failed: " + "; ".join(errors))


@dataclass(frozen=True)
class ParsedNumber:
    value: Decimal | None
    raw: str | None
    currency: str | None = None
    unit_suffix: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class SupplierProfile:
    name: str | None
    confidence: Decimal
    email: str | None = None
    telephone: str | None = None
    siret: str | None = None
    adresse: str | None = None
    ville: str | None = None
    site_web: str | None = None
    source: str | None = None


@dataclass
class LinePreparation:
    accepted: bool
    line: dict[str, Any]
    confidence: Decimal
    reasons: list[str] = field(default_factory=list)


KNOWN_SUPPLIERS = (
    "AEREM",
    "Aldes",
    "AR'CHIC / Sanitaire Amine",
    "Atlas Copco Maroc",
    "Bayard",
    "Capitale Céramique",
    "Carrier",
    "Casals",
    "Ciat",
    "DAB Pumps",
    "Ecowell",
    "Fipromat",
    "Giwee",
    "Grupo de Incendios",
    "Grundfos",
    "Grupo",
    "Hansgrohe",
    "Jacob Delafon",
    "Koolair",
    "LG",
    "Ocaklar",
    "Ouest Isol & Ventil",
    "Roca",
    "SOGETHERM",
    "Samsung",
    "Sanycces",
    "Total Protection",
    "Trane",
    "VM Distribution",
    "Winatec",
)

PRODUCT_ROW_MARKERS = (
    "accessoire",
    "bac",
    "bouche",
    "caisson",
    "cartouche",
    "centrale",
    "clapet",
    "co2",
    "coffret",
    "diffuseur",
    "easyvec",
    "echangeur",
    "extincteur",
    "fantom",
    "filtre",
    "gaine",
    "gainable",
    "grille",
    "inova",
    "lavabo",
    "mitigeur",
    "modele",
    "modèle",
    "module",
    "moteur",
    "pelle",
    "pompe",
    "poteau",
    "protectone",
    "ria",
    "robinet",
    "rooftop",
    "split",
    "tube",
    "vanne",
    "variateur",
    "ventilateur",
    "visiere",
    "visière",
    "vrf",
    "wc",
)

_BAD_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd\u25a1\u25a0\u2588]")
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+212\s*)?(?:0|\(0\))?[1-9](?:[\s.\-]?\d{2}){4}")
_SIRET_RE = re.compile(r"\b\d{14}\b")
_WEBSITE_RE = re.compile(r"\b(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9.-]+\.(?:ma|com|fr|net|org)\b", re.IGNORECASE)
_ADDRESS_RE = re.compile(
    r"\b\d{1,4}\s+(?:rue|avenue|av\.|bd|boulevard|immeuble|lot|zone|quartier)[^,\n]{4,120}"
    r"(?:\s+\d{5}\s+[A-Z][A-Za-zÀ-ÿ' -]{2,40})?",
    re.IGNORECASE,
)


def _is_client_side_value(value: Any) -> bool:
    return is_customer_identity(value)


def _supplier_only_text(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        had_client_marker = _is_client_side_value(line)
        cleaned = line
        for marker in configured_customer_markers():
            cleaned = re.sub(re.escape(marker), " ", cleaned, flags=re.IGNORECASE)
        if had_client_marker:
            cleaned = _PHONE_RE.sub(" ", cleaned)
        cleaned = sanitize_text(cleaned)
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def sanitize_text(value: Any) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value))
    repairs = {
        "\u00a0": " ",
        "\xa0": " ",
        "\u2584": "U",
        "\u25a1": " ",
        "\u25a0": " ",
        "\ufffd": " ",
        "�": " ",
    }
    for bad, replacement in repairs.items():
        text = text.replace(bad, replacement)
    text = "".join(ch for ch in text if ch.isprintable() or ch in "\t\n\r")
    text = re.sub(r"\s+", " ", text).strip()
    text = _repair_ocr_duplicates(text)
    return text or None


def _repair_ocr_duplicates(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\b([A-Za-zÀ-ÿ]{2,})(?:\1)\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(kW)(?:\1)+\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(POS)\.(?:\1\.)+\b", r"\1.", text, flags=re.IGNORECASE)
        text = re.sub(r"\s+", " ", text).strip()
    return text


def has_unrepaired_artifact(value: Any) -> bool:
    text = str(value or "")
    return bool(_BAD_CHAR_RE.search(text))


def parse_numeric_value(value: Any, *, allow_zero: bool = False) -> ParsedNumber:
    if value is None or value == "":
        return ParsedNumber(None, None, error="missing")
    if isinstance(value, Decimal):
        if value < 0:
            return ParsedNumber(None, str(value), error="negative")
        if value == 0 and not allow_zero:
            return ParsedNumber(None, str(value), error="zero")
        return ParsedNumber(value, str(value))
    if isinstance(value, int | float):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return ParsedNumber(None, str(value), error="non_numeric")
        if dec < 0:
            return ParsedNumber(None, str(value), error="negative")
        if dec == 0 and not allow_zero:
            return ParsedNumber(None, str(value), error="zero")
        return ParsedNumber(dec, str(value))

    raw = sanitize_text(value) or ""
    if not raw:
        return ParsedNumber(None, None, error="missing")
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*[-–]\s*\d+(?:[.,]\d+)?", raw):
        return ParsedNumber(None, raw, error="range")

    currency = None
    if re.search(r"\b(?:mad|dhs?|dirhams?)\b", raw, re.IGNORECASE):
        currency = "MAD"
    elif re.search(r"€|\b(?:eur|euros?)\b", raw, re.IGNORECASE):
        currency = "EUR"

    unit_suffix = None
    unit_match = re.search(r"(?:/|par)\s*([A-Za-zÀ-ÿ0-9²³]+)\b", raw)
    if unit_match:
        unit_suffix = unit_match.group(1)
        unit_suffix = {"m2": "m²", "m3": "m³"}.get(unit_suffix.lower(), unit_suffix)

    cleaned = re.sub(r"[€$£]", " ", raw)
    cleaned = re.sub(r"\b(?:mad|dhs?|dirhams?|eur|euros?)\b", " ", cleaned, flags=re.IGNORECASE)
    match = re.search(r"-?\d[\d\s\u00a0.,]*", cleaned)
    if not match:
        return ParsedNumber(None, raw, currency, unit_suffix, "non_numeric")
    token = match.group(0).replace("\u00a0", " ").strip()
    compact = re.sub(r"\s+", "", token)
    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            compact = compact.replace(".", "").replace(",", ".")
        else:
            compact = compact.replace(",", "")
    elif "," in compact:
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+", compact):
            compact = compact.replace(",", "")
        else:
            compact = compact.replace(",", ".")
    elif "." in compact and re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", compact):
        compact = compact.replace(".", "")
    try:
        dec = Decimal(compact)
    except InvalidOperation:
        return ParsedNumber(None, raw, currency, unit_suffix, "non_numeric")
    if dec < 0:
        return ParsedNumber(None, raw, currency, unit_suffix, "negative")
    if dec == 0 and not allow_zero:
        return ParsedNumber(None, raw, currency, unit_suffix, "zero")
    return ParsedNumber(dec, raw, currency, unit_suffix)


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def is_junk_row(value: Any) -> bool:
    text = sanitize_text(value) or ""
    norm = normalize_text(text)
    norm_flat = re.sub(r"[^a-z0-9]+", " ", norm).strip()
    if len(norm) < 3:
        return True
    exact = {
        "devis client n",
        "devis n",
        "total net ht",
        "total t t c",
        "0 00 0 00 0 00",
        "les meilleures 0522",
    }
    if norm in exact or norm_flat in exact:
        return True
    prefixes = (
        "conseiller technique",
        "paiement",
        "total ht",
        "total ttc",
        "total t t c",
        "total entree db",
        "sortie db",
        "db ",
        "immeuble a etage",
        "vos ref",
        "faisant suite",
        "email ",
        "e mail",
        "fax ",
        "tel ",
        "telephone",
        "commercial ",
    )
    if norm.startswith(prefixes) or norm_flat.startswith(prefixes):
        return True
    fragments = (
        "conditions de paiement",
        "rib ",
        "iban ",
        "ice ",
        "cnss ",
        "taxe professionnelle",
        " page ",
    )
    if any(fragment in f" {norm} " for fragment in fragments):
        return True
    if re.fullmatch(r"\d\s+\d{3,4}\s+\d{3,4}", norm):
        return True
    if re.fullmatch(r"(?:\d+[,.]?\d*\s+){2,}\d+[,.]?\d*", norm) and not re.search(
        r"[a-z]{3,}", norm
    ):
        return True
    return False


def _has_reference_or_product_signal(designation: str) -> bool:
    norm = normalize_text(designation)
    return bool(
        re.search(r"\b[A-Z0-9]{3,}[-/][A-Z0-9-]{2,}\b", designation)
        or re.search(r"\b[A-Z]{2,}\d{2,}[A-Z0-9/-]*\b", designation)
        or any(marker in norm for marker in PRODUCT_ROW_MARKERS)
        or any(normalize_text(name) in norm for name in KNOWN_SUPPLIERS)
        or re.search(r"\b\d+(?:[,.]\d+)?\s*(?:kw|m3/h|m³/h|mm|pa|v|hz|dn)\b", norm)
    )


def _has_reviewable_numbers(line: dict[str, Any]) -> bool:
    qty = parse_numeric_value(line.get("quantite") or line.get("qty"), allow_zero=False)
    unit_price = parse_numeric_value(
        line.get("prix_unitaire_ht") or line.get("pu_ht") or line.get("unit_price_ht"),
        allow_zero=False,
    )
    total = parse_numeric_value(
        line.get("montant_ht") or line.get("total_ht") or line.get("line_total_ht"),
        allow_zero=False,
    )
    return bool(
        (qty.value is not None and (unit_price.value is not None or total.value is not None))
        or (qty.value is not None and _has_reference_or_product_signal(str(line.get("designation") or "")))
        or (total.value is not None and _has_reference_or_product_signal(str(line.get("designation") or "")))
    )


def is_reviewable_product_line(line: dict[str, Any]) -> bool:
    """Return True for product-like quote rows that should stay visible.

    This is intentionally more permissive than the classifier acceptance gate:
    uncertain product rows should be committed with review flags, not dropped.
    """
    designation = sanitize_text(line.get("designation") or line.get("description_raw"))
    if not designation or len(designation) < 3:
        return False
    if has_unrepaired_artifact(designation) or is_junk_row(designation):
        return False
    candidate = dict(line)
    candidate["designation"] = designation
    source_file = sanitize_text(line.get("file") or line.get("source_file"))
    signal_text = f"{designation} {source_file or ''}"
    return bool(
        _has_reviewable_numbers(candidate)
        or is_unpriced_technical_product_line(candidate)
        or (len(designation) >= 8 and _has_reference_or_product_signal(signal_text))
        or (source_file and re.search(r"\b[A-Z]?\d{4,}[A-Z0-9-]*\b", source_file, re.IGNORECASE))
    )


def classify_line_item(line: dict[str, Any], *, threshold: Decimal = Decimal("0.65")) -> LinePreparation:
    cleaned = dict(line)
    designation = sanitize_text(cleaned.get("designation") or cleaned.get("description_raw"))
    source_file = sanitize_text(cleaned.get("file") or cleaned.get("source_file"))
    if _is_generic_technical_title(designation) and source_file:
        designation = _title_from_source_file(source_file)
    cleaned["designation"] = designation
    reasons: list[str] = []
    confidence = Decimal("0.35")

    if not designation:
        return LinePreparation(False, cleaned, Decimal("0.00"), ["missing designation"])
    if has_unrepaired_artifact(designation):
        return LinePreparation(False, cleaned, Decimal("0.00"), ["unrepaired character artifact"])
    if is_junk_row(designation):
        return LinePreparation(False, cleaned, Decimal("0.00"), ["junk row"])
    if len(designation) < 3 and not _has_reviewable_numbers(cleaned):
        return LinePreparation(False, cleaned, Decimal("0.00"), ["short designation"])

    qty = parse_numeric_value(cleaned.get("quantite") or cleaned.get("qty"), allow_zero=False)
    unit_price = parse_numeric_value(
        cleaned.get("prix_unitaire_ht") or cleaned.get("pu_ht") or cleaned.get("unit_price_ht"),
        allow_zero=False,
    )
    total = parse_numeric_value(
        cleaned.get("montant_ht") or cleaned.get("total_ht") or cleaned.get("line_total_ht"),
        allow_zero=False,
    )
    if qty.value is not None:
        confidence += Decimal("0.18")
    if unit_price.value is not None:
        confidence += Decimal("0.18")
    if total.value is not None:
        confidence += Decimal("0.18")
    if re.search(r"\b[A-Z0-9]{3,}[-/][A-Z0-9-]{2,}\b", designation) or any(
        normalize_text(name) in normalize_text(designation) for name in KNOWN_SUPPLIERS
    ):
        confidence += Decimal("0.12")
    if _has_reference_or_product_signal(designation):
        confidence += Decimal("0.12")
    if is_unpriced_technical_product_line(cleaned):
        confidence += Decimal("0.14")
    if qty.error and unit_price.error and total.error:
        reasons.append("no usable quantity or price")
        confidence -= Decimal("0.25")
    if designation.endswith((" REF", " ref", " à", " sur", " N°:", " n°:")):
        reasons.append("truncated designation")
        confidence -= Decimal("0.20")

    accepted = confidence >= threshold
    if not accepted and is_reviewable_product_line(cleaned):
        accepted = True
        reasons.append("needs review: low classifier confidence")
    if not accepted and not reasons:
        reasons.append("low classifier confidence")
    return LinePreparation(accepted, cleaned, max(confidence, Decimal("0.00")), reasons)


def _is_generic_technical_title(value: Any) -> bool:
    norm = normalize_text(str(value or ""))
    return norm in {
        "fiche produit",
        "rapport tertiaire simple flux",
        "rapport",
        "catalogue",
        "catalogue 2025",
    } or norm.startswith("rapport ")


def _title_from_source_file(value: str) -> str:
    title = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", value).strip()
    title = re.sub(r"[_-]+", " ", title)
    return sanitize_text(title) or value


def is_unpriced_technical_product_line(line: dict[str, Any]) -> bool:
    designation = sanitize_text(line.get("designation") or line.get("description_raw"))
    if not designation or len(designation) <= 5 or is_junk_row(designation):
        return False
    if has_unrepaired_artifact(designation):
        return False
    qty = parse_numeric_value(line.get("quantite") or line.get("qty"), allow_zero=False)
    unit_price = parse_numeric_value(
        line.get("prix_unitaire_ht") or line.get("pu_ht") or line.get("unit_price_ht"),
        allow_zero=False,
    )
    total = parse_numeric_value(
        line.get("montant_ht") or line.get("total_ht") or line.get("line_total_ht"),
        allow_zero=False,
    )
    if unit_price.value is not None or total.value is not None:
        return False
    context = normalize_text(
        " ".join(
            str(value or "")
            for value in (
                line.get("category"),
                line.get("chapitre"),
                line.get("doc_type"),
                line.get("file"),
                line.get("source_file"),
                line.get("projet"),
                line.get("doc_ref"),
            )
        )
    )
    technical_markers = (
        "fiche technique",
        "fiche tech",
        "fiche produit",
        "product sheet",
        "etude",
        "étude",
        "rapport",
        "selection",
        "sélection",
        "catalogue",
        "brochure",
        " ft ",
        "technical",
        "easyvec",
        "protectone",
        "cta ",
        "vrf",
        "rooftop",
        "ria",
        "poteau",
        "extincteur",
        "coffret",
        "bac",
        "pelle",
        "co2",
        "ventilation",
        "incendie",
        "product_sheet",
        "study_report",
        # A DPGF/BPU/BOQ often contains valid work rows with quantities and
        # units but intentionally blank prices. Preserve those rows for the
        # estimator/review queue instead of treating the missing price as a
        # reason to drop the requirement.
        "dpgf",
        "bpu",
        "bpde",
        "boq",
        "bordereau",
        "brd_des_prix",
        "brd_prix",
        "devis",
        "quantitatif",
    )
    if not any(marker in f" {context} " for marker in technical_markers):
        return False
    unit = line.get("unite") or line.get("unit") or line.get("unit_code")
    if any(marker in f" {context} " for marker in ("dpgf", "bpu", "bpde", "boq", "bordereau", "brd_des_prix", "brd_prix", "quantitatif")):
        # A pricing schedule can contain a valid work description and unit
        # while the quantity column is blank (for example an estimate template
        # awaiting the estimator's take-off). Preserve that row as an
        # explicit review exception instead of dropping source evidence.
        return bool(str(unit or "").strip()) and len(designation) >= 8
    return qty.value is not None or bool(line.get("brand") or line.get("marque") or line.get("fournisseur"))


def normalize_line_for_commit(line: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    prepared = dict(line)
    issues: list[str] = []
    designation = sanitize_text(prepared.get("designation") or prepared.get("description_raw"))
    source_file = sanitize_text(prepared.get("file") or prepared.get("source_file"))
    if _is_generic_technical_title(designation) and source_file:
        designation = _title_from_source_file(source_file)
    if not designation or len(designation) < 3:
        issues.append("SHORT_NAME")
    if designation and has_unrepaired_artifact(designation):
        issues.append("BAD_NAME_CHARACTERS")
    prepared["designation"] = designation

    qty = parse_numeric_value(prepared.get("quantite") or prepared.get("qty"), allow_zero=False)
    unit_price = parse_numeric_value(
        prepared.get("prix_unitaire_ht") or prepared.get("pu_ht") or prepared.get("unit_price_ht"),
        allow_zero=False,
    )
    extracted_total = parse_numeric_value(
        prepared.get("montant_ht") or prepared.get("total_ht") or prepared.get("line_total_ht"),
        allow_zero=False,
    )
    if qty.error and qty.error != "missing":
        issues.append(f"BAD_QUANTITY:{qty.error}")
    if unit_price.error and unit_price.error != "missing":
        issues.append(f"BAD_PRICE:{unit_price.error}")
    if extracted_total.error and extracted_total.error != "missing":
        issues.append(f"BAD_TOTAL:{extracted_total.error}")

    if unit_price.value is None and qty.value and extracted_total.value:
        unit_price = ParsedNumber(money(extracted_total.value / qty.value), extracted_total.raw)
    if qty.value is None and unit_price.value and extracted_total.value:
        qty = ParsedNumber((extracted_total.value / unit_price.value).quantize(Decimal("0.0001")), extracted_total.raw)

    rounded_unit_price = money(unit_price.value) if unit_price.value is not None else None
    computed_total = money(qty.value * rounded_unit_price) if qty.value is not None and rounded_unit_price is not None else None
    if computed_total is None and not is_unpriced_technical_product_line(prepared):
        issues.append("BAD_PRICE:missing")
    elif extracted_total.value is not None and abs(extracted_total.value - computed_total) > Decimal("0.02"):
        issues.append(f"MATH_MISMATCH:expected {computed_total} got {extracted_total.value}")

    prepared["quantite"] = float(qty.value) if qty.value is not None else None
    prepared["prix_unitaire_ht"] = float(rounded_unit_price) if rounded_unit_price is not None else None
    prepared["raw_extracted_total"] = float(extracted_total.value) if extracted_total.value is not None else None
    prepared["montant_ht"] = float(computed_total) if computed_total is not None else None
    prepared["math_mismatch_note"] = "; ".join(issue for issue in issues if issue.startswith("MATH_MISMATCH")) or None
    return prepared, issues


def infer_supplier_profile(raw_doc: dict[str, Any], lines: list[dict[str, Any]], source_text: str = "") -> SupplierProfile:
    text_parts = [
        source_text[:500],
        source_text[-500:],
        str(raw_doc.get("fournisseur") or raw_doc.get("supplier_name") or ""),
        str(raw_doc.get("notes") or raw_doc.get("raw_text_excerpt") or ""),
        " ".join(str(line.get("marque") or line.get("brand") or "") for line in lines),
        " ".join(str(line.get("designation") or "") for line in lines[:25]),
    ]
    raw_haystack = "\n".join(str(part or "") for part in text_parts if part)
    haystack = sanitize_text(raw_haystack) or ""
    supplier_haystack = _supplier_only_text(raw_haystack)
    explicit = sanitize_text(raw_doc.get("fournisseur") or raw_doc.get("supplier_name"))
    if explicit and normalize_text(explicit) not in {"unknown", "non renseigne"} and not _is_client_side_value(explicit):
        name = explicit
        confidence = Decimal("0.90")
        source = "document field"
    else:
        counts: dict[str, int] = {}
        for line in lines:
            brand = sanitize_text(line.get("marque") or line.get("brand"))
            if brand and normalize_text(brand) != "unknown" and not _is_client_side_value(brand):
                counts[brand] = counts.get(brand, 0) + 1
        if counts:
            name, count = sorted(counts.items(), key=lambda item: (-item[1], normalize_text(item[0])))[0]
            confidence = Decimal("0.80") if count >= 2 else Decimal("0.72")
            source = "line item brand majority"
        else:
            name = None
            confidence = Decimal("0.00")
            source = None
            for known in KNOWN_SUPPLIERS:
                if re.search(rf"\b{re.escape(normalize_text(known))}\b", normalize_text(supplier_haystack)):
                    name = known
                    confidence = Decimal("0.76")
                    source = "known supplier text match"
                    break

    email = _first_non_client_match(_EMAIL_RE, supplier_haystack)
    phone = _first_non_client_match(_PHONE_RE, supplier_haystack)
    siret = _first_non_client_match(_SIRET_RE, supplier_haystack)
    website = _first_non_client_match(_WEBSITE_RE, supplier_haystack)
    address = _first_non_client_match(_ADDRESS_RE, supplier_haystack)
    city = None
    if address:
        city_match = re.search(r"\b\d{5}\s+([A-Z][A-Za-zÀ-ÿ' -]{2,40})$", address)
        if city_match:
            city = city_match.group(1).strip()
    return SupplierProfile(name, confidence, email, phone, siret, address, city, website, source)


def _first_match(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return sanitize_text(match.group(0)) if match else None


def _first_non_client_match(pattern: re.Pattern[str], text: str) -> str | None:
    for match in pattern.finditer(text):
        value = sanitize_text(match.group(0))
        if value and not _is_client_side_value(value):
            return value
    return None


def validate_document_before_commit(
    doc: dict[str, Any],
    line_items: list[dict[str, Any]],
    supplier: SupplierProfile,
) -> bool:
    errors: list[str] = []
    if not supplier.name or normalize_text(supplier.name) in {"unknown", "non renseigne"} or _is_client_side_value(supplier.name):
        errors.append("MISSING_SUPPLIER")
    elif supplier.confidence < Decimal("0.75"):
        errors.append(f"LOW_SUPPLIER_CONFIDENCE:{supplier.name}:{supplier.confidence}")

    if not line_items:
        errors.append("NO_VALID_LINE_ITEMS")

    computed_doc_total = Decimal("0.00")
    for idx, item in enumerate(line_items, start=1):
        name = sanitize_text(item.get("designation") or item.get("description_raw"))
        if not name or len(name) < 3:
            errors.append(f"SHORT_NAME:{idx}")
        if name and is_junk_row(name):
            errors.append(f"JUNK_ROW:{idx}")
        qty = parse_numeric_value(item.get("quantite"), allow_zero=False)
        unit_price = parse_numeric_value(item.get("prix_unitaire_ht"), allow_zero=False)
        total = parse_numeric_value(item.get("montant_ht"), allow_zero=False)
        if unit_price.value is None and not is_reviewable_product_line(item):
            errors.append(f"BAD_PRICE:{idx}")
        if qty.value is not None and unit_price.value is not None and total.value is not None:
            expected = money(qty.value * unit_price.value)
            if abs(total.value - expected) > Decimal("0.02"):
                errors.append(f"MATH_MISMATCH:{idx}:expected {expected} got {total.value}")
            computed_doc_total += total.value

    doc_total = parse_numeric_value(doc.get("montant_ht") or doc.get("doc_total_ht") or doc.get("total_ht"), allow_zero=False)
    if doc_total.value is not None and computed_doc_total > 0 and abs(doc_total.value - computed_doc_total) > Decimal("0.50"):
        errors.append(f"DOC_TOTAL_MISMATCH:expected {computed_doc_total} got {doc_total.value}")
    if errors:
        raise PipelineValidationError(errors)
    return True
