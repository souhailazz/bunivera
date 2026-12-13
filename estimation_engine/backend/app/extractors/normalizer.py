"""Shared normalisation utilities used by all extractors."""
from __future__ import annotations

import re
from typing import Any


# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------

_ACCENT_MAP = str.maketrans(
    "éèêëàâäîïôöùûüç",
    "eeeeaaaiioouuuc",
)

FRENCH_UNITS = {
    "u", "un", "ens", "ens.", "ensemb", "ensemble",
    "ml", "ml.", "m.l.", "ml",
    "m", "m.", "m²", "m2", "m3", "m³",
    "kg", "t", "tonne",
    "h", "heure", "heures",
    "ff", "f.f", "forfait",
    "lot",
}

_SPACE_RE = re.compile(r"[\s\u00a0\xa0]")


def _repair_ocr_duplicates(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\b([A-Za-zÀ-ÿ]{2,})(?:\1)\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(kW)(?:\1)+\b", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"\b(POS)\.(?:\1\.)+\b", r"\1.", text, flags=re.IGNORECASE)
        text = re.sub(r"(\d{1,3}(?:[ ,]\d{3})*(?:[.,]\d{2}))\1", r"\1", text)
        text = re.sub(r"\b(\d+(?:[.,]\d+)?)(?:\s+\1\b)+", r"\1", text)
        text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_text(value: str) -> str:
    """Lowercase, strip accents, collapse whitespace."""
    return re.sub(r"\s+", " ", str(value or "").lower().translate(_ACCENT_MAP)).strip()


def clean_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).replace("\u00a0", " ").replace("\xa0", " ").replace("\u2584", "U").strip()
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd\u25a1\u25a0\u2588]", " ", s)
    s = re.sub(r"\s+", " ", s)
    s = _repair_ocr_duplicates(s)
    return s if s else None


def parse_float(value: Any) -> float | None:
    """Convert a mixed-format price/qty string to float."""
    if value is None:
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*[-–]\s*\d+(?:[.,]\d+)?", text):
        return None
    text = re.sub(r"[€$£%]", "", text)
    text = re.sub(r"\b(?:MAD|DHS?|DIRHAMS?|EUR|EUROS?)\b", "", text, flags=re.IGNORECASE).strip()
    match = re.search(r"-?\d[\d\s\u00a0.,]*", text)
    if not match:
        return None
    text = match.group(0)
    text = _SPACE_RE.sub("", text)
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+", text):
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    elif "." in text and re.fullmatch(r"-?\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    try:
        result = float(text)
        return None if result != result else result  # NaN guard
    except (ValueError, TypeError):
        return None


def normalize_unit(value: str | None) -> str | None:
    if not value:
        return None
    norm = normalize_text(value)
    # Map common french variants
    MAP = {
        "ml": "ML", "m.l.": "ML", "ml.": "ML", "metre lineaire": "ML",
        "m": "M", "m.": "M", "metre": "M",
        "m2": "M²", "m²": "M²", "m3": "M³", "m³": "M³",
        "u": "U", "un": "U", "unite": "U", "unité": "U",
        "ens": "ENS", "ensemble": "ENS",
        "ff": "FF", "forfait": "FF",
        "kg": "KG", "t": "T", "tonne": "T",
        "h": "H", "heure": "H", "heures": "H",
        "lot": "LOT",
    }
    return MAP.get(norm, value.strip().upper())


# ---------------------------------------------------------------------------
# Column detection helpers (for Excel files with unknown structure)
# ---------------------------------------------------------------------------

_DESIGNATION_HINTS = (
    "designation", "désignation", "description", "libelle", "libellé",
    "article", "fourniture", "ouvrage", "prestation", "item", "désignation des prestations",
)
_REFERENCE_HINTS = (
    "reference", "réf", "ref.", "code", "code article", "n° article", "ref", "n°",
)
_PRIX_HINTS = (
    "prix unitaire", "pu ht", "p.u. ht", "prix ht", "tarif",
    "prix de vente", "prix public", "prix en",
)
_REMISE_HINTS = ("remise", "rabais", "taux remise", "% remise")
_MARQUE_HINTS = ("marque", "fabricant", "brand", "constructeur")
_UNITE_HINTS = ("unite", "unité", "unit", "u.")
_QTE_HINTS = ("quantite", "quantité", "qte", "qté", "qty")
_MONTANT_HINTS = ("montant", "total", "montant ht", "total ht", "amount")
_DEVISE_HINTS = ("devise", "currency", "monnaie", "currency code")
_CATEGORY_HINTS = ("categorie", "catégorie", "category", "famille", "lot")
_PRICE_TYPE_HINTS = ("price type", "price basis", "basis price", "type prix", "base prix")
_SOURCE_URL_HINTS = (
    "source url", "source_url", "url source", "url produit", "product url",
    "lien source", "lien produit",
)
_SPECS_HINTS = (
    "specification", "specifications", "spécification", "spécifications",
    "caracteristique", "caractéristiques", "technical specs", "technical specification",
)


def detect_column(header: str, hints: tuple[str, ...]) -> bool:
    # Accept both human headers and the canonical snake_case field names used
    # by local seed CSVs and exported catalogue files.
    norm = normalize_text(header).replace("_", " ")
    return any(hint in norm for hint in hints)


def map_columns(headers: list[str]) -> dict[str, int]:
    """Returns a mapping of semantic field name → column index."""
    mapping: dict[str, int] = {}
    for i, h in enumerate(headers):
        if "designation" not in mapping and detect_column(h, _DESIGNATION_HINTS):
            mapping["designation"] = i
        if "reference" not in mapping and detect_column(h, _REFERENCE_HINTS):
            mapping["reference"] = i
        if "prix_unitaire_ht" not in mapping and detect_column(h, _PRIX_HINTS):
            mapping["prix_unitaire_ht"] = i
        if "remise_pct" not in mapping and detect_column(h, _REMISE_HINTS):
            mapping["remise_pct"] = i
        if "marque" not in mapping and detect_column(h, _MARQUE_HINTS):
            mapping["marque"] = i
        if "unite" not in mapping and (
            detect_column(h, _UNITE_HINTS)
            or normalize_text(h) in {"u", "un"}
        ):
            mapping["unite"] = i
        if "quantite" not in mapping and detect_column(h, _QTE_HINTS):
            mapping["quantite"] = i
        if "montant_ht" not in mapping and detect_column(h, _MONTANT_HINTS):
            mapping["montant_ht"] = i
        if "devise" not in mapping and detect_column(h, _DEVISE_HINTS):
            mapping["devise"] = i
        if "categorie" not in mapping and detect_column(h, _CATEGORY_HINTS):
            mapping["categorie"] = i
        if "price_type" not in mapping and detect_column(h, _PRICE_TYPE_HINTS):
            mapping["price_type"] = i
        if "source_url" not in mapping and detect_column(h, _SOURCE_URL_HINTS):
            mapping["source_url"] = i
        if "specifications" not in mapping and detect_column(h, _SPECS_HINTS):
            mapping["specifications"] = i
    return mapping


# ---------------------------------------------------------------------------
# Category detection (French HVAC/BTP taxonomy)
# ---------------------------------------------------------------------------

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("pompe", ("pompe", "electropompe", "surpresseur", "circulateur")),
    ("vanne", ("vanne", "robinet", "clapet", "disconnecteur", "detendeur")),
    ("chaudiere", ("chaudiere", "chaudière", "generateur", "générateur")),
    ("climatisation", ("climatiseur", "split", "vrv", "vrf", "gainable", "cassette")),
    ("ventilation", ("vmc", "cta", "gaine", "grille", "bouche", "diffuseur", "volet", "clapet")),
    ("tuyauterie", ("tube", "tuyau", "raccord", "coude", "manchon", "reduction", "pvc", "ppr", "pehd", "cuivre")),
    ("isolation", ("calorifuge", "isolant", "laine", "polystyrene", "polyurethane")),
    ("incendie", ("extincteur", "ria", "sprinkler", "desenfumage", "coupe feu")),
    ("sanitaire", ("lavabo", "wc", "douche", "baignoire", "siphon", "robinetterie")),
    ("electricite", ("tableau", "coffret", "disjoncteur", "cable", "conducteur", "variateur")),
    ("regulation", ("regulation", "thermostat", "sonde", "capteur", "automate")),
    ("appareillage", ("filtre", "separateur", "echangeur", "collecteur", "nourrice")),
]


def detect_category(designation: str) -> str | None:
    norm = normalize_text(designation)
    for category, keywords in _CATEGORY_RULES:
        if any(kw in norm for kw in keywords):
            return category
    return None

def extract_inline_attributes(description: str) -> list[dict[str, Any]]:
    """Extract common technical specs from a string using regex."""
    if not description:
        return []
    attrs: list[dict[str, Any]] = []
    # Note: we use local imports or pass dependencies to avoid circular imports if needed, 
    # but here we just need re and parse_float which are already in normalizer.py
    for label, name, unit_pattern, unit in [
        ("Puissance", "power", r"kW", "kW"),
        ("Débit", "flow_rate", r"m\s*[³3]\s*/?\s*h", "m3/h"),
        ("Pression", "pressure", r"Pa", "Pa"),
        ("Température", "temperature", r"(?:°\s*C|º\s*C|o\s*C\b|deg\s*C|degr[ée]s?\s*C)", "°C"),
    ]:
        for match in re.finditer(rf"([0-9][0-9\s.,]*)\s*(?:{unit_pattern})", description, re.IGNORECASE):
            val_str = match.group(1)
            attrs.append({
                "attribute_group": "technical",
                "attribute_name": name,
                "attribute_name_raw": label,
                "value_text": val_str,
                "value_number": parse_float(val_str),
                "unit_code": unit,
                "raw_match": match.group(0),
            })
    
    for match in re.finditer(r"\b(?:EI|CF)\s*\d{2,3}\s*S?\b", description, re.IGNORECASE):
        attrs.append({
            "attribute_group": "technical",
            "attribute_name": "fire_rating",
            "attribute_name_raw": "Classement feu",
            "value_text": match.group(0).replace(" ", "").upper(),
            "unit_code": None,
            "raw_match": match.group(0),
        })

    # Dimensions: 100x200 or 100x200x300
    dim_match = re.search(r"(\d{2,5})\s*x\s*(\d{2,5})(?:\s*x\s*(\d{2,5}))?", description, re.IGNORECASE)
    if dim_match:
        attrs.append({
            "attribute_group": "logistics",
            "attribute_name": "dimensions",
            "attribute_name_raw": "Dimensions",
            "value_text": dim_match.group(0),
            "unit_code": "mm",
        })
    return attrs
