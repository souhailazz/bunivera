"""Search-oriented French text normalization.

The extractor normalizer keeps source text readable. This module goes a step
further for matching: accents, punctuation variants, and common unit spellings
are collapsed into stable tokens while numeric tokens are preserved.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable

try:  # Reuse the existing cleanup for PDF encoding artifacts when available.
    from ..extractors.normalizer import clean_str as _clean_str
except Exception:  # pragma: no cover - import safety for isolated tests
    _clean_str = None


_APOSTROPHES = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u2032": "'",
    "`": "'",
    "\u00b4": "'",
})

_PUNCT_RE = re.compile(r"[^a-z0-9.+/%-]+")
_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]+")
_SPACE_RE = re.compile(r"\s+")

_UNIT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bm[\. ]?l\b"), " ml "),
    (re.compile(r"\bmetres?\s+lineaires?\b"), " ml "),
    (re.compile(r"\bmetres?\s+carres?\b"), " m2 "),
    (re.compile(r"\bmetres?\s+cubes?\b"), " m3 "),
    (re.compile(r"\bm\s*[²2]\b"), " m2 "),
    (re.compile(r"\bm\s*[³3]\b"), " m3 "),
    (re.compile(r"\b(unites?|unite|pcs?|pieces?)\b"), " u "),
    (re.compile(r"\bensembles?\b"), " ens "),
    (re.compile(r"\bforfaits?\b"), " ff "),
    (re.compile(r"\bkilowatts?\b"), " kw "),
    (re.compile(r"\bwatts?\b"), " w "),
    (re.compile(r"\bdiam(?:etre)?\b"), " dn "),
)

_TOKEN_SYNONYMS = {
    "chaudieres": "chaudiere",
    "climatiseurs": "climatiseur",
    "extincteurs": "extincteur",
    "filtres": "filtre",
    "gaines": "gaine",
    "pompes": "pompe",
    "raccords": "raccord",
    "robinets": "robinet",
    "tubes": "tube",
    "vannes": "vanne",
}


def strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_search_text(value: object) -> str:
    text = str(value or "")
    if _clean_str is not None:
        text = _clean_str(text) or ""

    text = text.translate(_APOSTROPHES)
    text = _DASH_RE.sub("-", text)
    text = text.replace("\u00b2", "2").replace("\u00b3", "3").replace("\u00d8", " diam ").replace("\u00f8", " diam ")
    text = strip_accents(text).lower()
    text = text.replace("'", " ")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)

    for pattern, replacement in _UNIT_REPLACEMENTS:
        text = pattern.sub(replacement, text)

    text = text.replace("/", " ").replace("-", " ")
    text = _PUNCT_RE.sub(" ", text)
    text = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return " ".join(_normalize_token(token) for token in text.split())


def search_tokens(value: object) -> list[str]:
    return [token for token in normalize_search_text(value).split() if token]


def token_set(value: object) -> set[str]:
    return set(search_tokens(value))


def normalized_contains_all(haystack: object, needles: Iterable[str]) -> bool:
    haystack_tokens = token_set(haystack)
    return all(token in haystack_tokens for token in needles)


def _normalize_token(token: str) -> str:
    if token in _TOKEN_SYNONYMS:
        return _TOKEN_SYNONYMS[token]
    if len(token) > 4 and token.endswith("es"):
        return token[:-2]
    if len(token) > 4 and token.endswith("s") and not token.endswith(("ss", "is")):
        return token[:-1]
    return token
