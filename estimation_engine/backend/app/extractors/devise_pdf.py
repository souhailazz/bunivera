"""Extract devis (historical quote) from PDF files using Gemini.

Extracts both the header (reference, client, date, montant) and all
line items (chapitre, désignation, qté, PU HT, montant HT).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from .local_ocr import ocr_document
from .ocr_router import complex_mixed_pages, route_pages
from .normalizer import clean_str, normalize_text, normalize_unit, parse_float
from ..config import settings
from ..ai.providers import build_structured_service
from ..pipeline.quality import classify_line_item, normalize_line_for_commit, parse_numeric_value, sanitize_text
from ..customer_identity import is_customer_identity


# ---------------------------------------------------------------------------
# PDF text extraction (re-uses same cascade as fournisseur_pdf.py)
# ---------------------------------------------------------------------------

def _extract_pages(pdf_path: Path) -> list[str]:
    print(f"DEBUG: Extracting pages from {pdf_path}", flush=True)
    texts: list[str] = []
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(str(pdf_path)) as doc:
            texts = [page.get_text("text", sort=True) or "" for page in doc]
        print(f"DEBUG: fitz extracted {len(texts)} pages, total chars: {sum(len(t) for t in texts)}", flush=True)
        if sum(len(t.strip()) for t in texts) > 100:
            return texts
    except Exception as e:
        print(f"DEBUG: fitz failed: {e}", flush=True)
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path), strict=False)
        texts = []
        for page in reader.pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:
                texts.append("")
        print(f"DEBUG: pypdf extracted {len(texts)} pages, total chars: {sum(len(t) for t in texts)}", flush=True)
        if sum(len(t.strip()) for t in texts) > 100:
            return texts
    except Exception as e:
        print(f"DEBUG: pypdf failed: {e}", flush=True)
    try:
        import pdfplumber
        with pdfplumber.open(str(pdf_path)) as pdf:
            texts = [page.extract_text() or "" for page in pdf.pages]
        print(f"DEBUG: pdfplumber extracted {len(texts)} pages, total chars: {sum(len(t) for t in texts)}", flush=True)
    except Exception as e:
        print(f"DEBUG: pdfplumber failed: {e}", flush=True)
    return texts


def _ocr_meta_defaults() -> dict[str, Any]:
    return {
        "ocr_used": False,
        "ocr_engine": None,
        "ocr_device": None,
        "ocr_confidence": None,
    }


def _should_run_ocr(pages: list[str]) -> bool:
    total_chars = sum(len(page.strip()) for page in pages)
    non_empty_pages = sum(1 for page in pages if len(page.strip()) >= 40)
    if not pages:
        return True
    if total_chars < 120:
        return True
    return non_empty_pages == 0


def _extract_pages_with_ocr(pdf_path: Path) -> tuple[list[str], dict[str, Any]]:
    pages = _extract_pages(pdf_path)
    meta = _ocr_meta_defaults()
    if getattr(settings, "ocr_page_router_enabled", False):
        def surya_page(path: Path, page: int) -> str:
            from .local_ocr import ocr_page
            return ocr_page(path, page)

        def ocria_page(path: Path, page: int) -> str:
            from .local_ocr import ocria_page as run_ocria_page
            return run_ocria_page(path, page)

        routed, routing = route_pages(
            pdf_path, pages,
            min_native_chars=settings.ocr_min_native_chars,
            min_ocr_chars=settings.ocr_min_result_chars,
            ocria_enabled=settings.ocr_enabled and settings.ocria_enabled,
            high_risk_pages=complex_mixed_pages(pdf_path, pages),
            ocria_page=ocria_page if settings.ocr_enabled and settings.ocria_enabled else None,
            surya_page=surya_page if settings.ocr_enabled else None,
        )
        meta.update(routing)
        return routed, meta
    if not _should_run_ocr(pages):
        return pages, meta

    if not settings.ocr_enabled:
        return pages, meta

    try:
        print(f"DEBUG: Triggering OCR for {pdf_path}", flush=True)
        ocr_result = ocr_document(pdf_path)
    except Exception as e:
        print(f"DEBUG: OCR failed: {e}", flush=True)
        return pages, meta

    if not ocr_result:
        return pages, meta

    ocr_pages = [clean_str(page) or "" for page in (ocr_result.get("pages") or [])]
    native_chars = sum(len(page.strip()) for page in pages)
    ocr_chars = sum(len(page.strip()) for page in ocr_pages)
    if ocr_chars <= max(native_chars, 80):
        return pages, meta

    meta.update(
        {
            "ocr_used": bool(ocr_result.get("ocr_used")),
            "ocr_engine": ocr_result.get("ocr_engine"),
            "ocr_device": ocr_result.get("ocr_device"),
            "ocr_confidence": ocr_result.get("ocr_confidence"),
        }
    )
    return ocr_pages, meta


def _build_chunks(pages: list[str], max_chars: int = 12_000) -> list[str]:
    chunks: list[str] = []
    current = ""
    for page in pages:
        if len(current) + len(page) > max_chars and current:
            chunks.append(current)
            current = page
        else:
            current += "\n" + page
    if current.strip():
        chunks.append(current)
    return chunks


def _extract_pdf_metadata(pdf_path: Path) -> str:
    """Read PDF document properties that are not part of the page text."""
    lines: list[str] = []
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(str(pdf_path)) as doc:
            meta = doc.metadata or {}
            for key in ("title", "subject", "keywords", "author", "creator", "producer"):
                value = clean_str(meta.get(key))
                if value:
                    lines.append(f"{key.capitalize()}: {value}")
    except Exception:
        pass

    if not lines:
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(pdf_path), strict=False)
            info = reader.metadata or {}
            for key in ("/Title", "/Subject", "/Keywords", "/Author", "/Creator", "/Producer"):
                value = clean_str(info.get(key))
                if value:
                    lines.append(f"{key.lstrip('/')}: {value}")
        except Exception:
            pass
    return "\n".join(lines)


def _extract_headers_footers(pdf_path: Path, n_lines: int = 5, max_pages: int = 5) -> str:
    """Pull prominent page-edge text where supplier names often live."""
    snippets: list[str] = []
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(str(pdf_path)) as doc:
            for page_num in range(min(max_pages, len(doc))):
                page = doc[page_num]
                blocks = page.get_text("blocks", sort=True)
                page_lines: list[str] = []
                for block in blocks:
                    if len(block) >= 7 and block[6] == 0:
                        page_lines.extend(
                            clean_str(line) or ""
                            for line in str(block[4]).splitlines()
                            if clean_str(line)
                        )
                if page_lines:
                    edge = page_lines[:n_lines] + page_lines[-n_lines:]
                    snippets.append(f"[Page {page_num + 1}] " + " | ".join(dict.fromkeys(edge)))
    except Exception:
        pass

    if snippets:
        return "\n".join(snippets)

    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path), strict=False)
        for page_num, page in enumerate(list(reader.pages)[:max_pages]):
            text = page.extract_text() or ""
            page_lines = [clean_str(line) or "" for line in text.splitlines() if clean_str(line)]
            if page_lines:
                edge = page_lines[:n_lines] + page_lines[-n_lines:]
                snippets.append(f"[Page {page_num + 1}] " + " | ".join(dict.fromkeys(edge)))
    except Exception:
        pass
    return "\n".join(snippets)


def _build_pdf_context(file_path: Path) -> str:
    parts = [
        f"Filename: {_display_stem(file_path)}",
        _extract_pdf_metadata(file_path),
        _extract_headers_footers(file_path),
    ]
    return "\n".join(part for part in parts if clean_str(part))


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_DEVIS_FULL_PROMPT = """
Tu es expert en devis de construction BTP français et en fiches techniques de matériel (CVCD, Plomberie, Incendie).
Ton but est d'extraire les lignes de PRESTATION ou de MATÉRIEL uniquement.

CONSIGNES DE RIGUEUR (TRÈS IMPORTANT):
1. IGNORE TOTALEMENT les blocs suivants:
   - Coordonnées de contact (nom du vendeur, tel, email, adresse).
   - Informations bancaires (RIB, IBAN, SWIFT).
   - Tables de performance technique (ex: niveaux sonores dB, courbes de débit, tableaux de dimensions techniques).
   - Pieds de page et en-têtes.
   - Le destinataire identifié comme client ne doit jamais être extrait comme fournisseur.
2. S'il s'agit d'un DEVIS ou BORDEREAU:
   - Extrais uniquement les lignes d'articles avec désignation, prix et quantité.
   - Ne crée PAS de ligne pour les sous-totaux ou les taxes.
3. S'il s'agit d'une FICHE TECHNIQUE ou étude technique (sans prix):
   - Crée UNE SEULE LIGNE pour le produit principal.
   - Utilise le titre du document ou le nom du modèle comme désignation.
   - Quantité = 1, Prix = null.
   - Extrais les caractéristiques dans l'objet "specs".
4. Si le texte d'une ligne ne ressemble pas à un produit (ex: "Conseiller technique", "Sortie dB"), NE L'EXTRAIS PAS.

Retourne UNIQUEMENT un objet JSON valide:
{{
  "devis": {{
    "reference": null,
    "intitule": null,
    "fournisseur": null,
    "client": null,
    "date_devis": null,
    "montant_ht": null,
    "montant_ttc": null,
    "statut": "archivé",
    "lot": null,
    "localisation": null,
    "notes": null
  }},
  "lignes": [
    {{
      "numero_ligne": null,
      "chapitre": null,
      "sous_chapitre": null,
      "designation": "Nom précis du produit ou service",
      "marque": null,
      "unite": null,
      "quantite": null,
      "prix_unitaire_ht": null,
      "montant_ht": null,
      "tva_pct": null,
      "remise_pct": null,
      "specs": {{
        "power_kw": null,
        "flow_rate_m3h": null,
        "pressure_pa": null,
        "dimensions_mm": null,
        "weight_kg": null,
        "diameter_mm": null
      }}
    }}
  ]
}}

Texte à analyser:
{text}
"""

def _looks_like_technical_sheet(text: str, file_path: Path) -> bool:
    norm = normalize_text(f"{_display_stem(file_path)} {text[:6000]}")
    markers = (
        "fiche technique", "rapport", "donnees resultat", "caracteristiques",
        "dimensions", "poids", "debit", "pression", "puissance", "acoustique",
        "classement au feu", "compartimentage", "climaciat", "easyvec", "ft ",
        "fiche tech", "technical", "brochure", "product", "air conditioner",
        "free joint multi", "incendie", "ria", "poteau", "extincteur",
        "selection", "sélection", "cta", "coffret", "bac a sable",
        "pelle", "co2", "colonne seche", "colonne sèche", "prise de colonne",
    )
    return sum(1 for marker in markers if marker in norm) >= 2


def _looks_like_product_title(file_path: Path) -> bool:
    norm = normalize_text(_display_stem(file_path))
    if any(marker in norm for marker in ("devis", "offre de prix", " ao ")):
        return False
    product_markers = (
        "fiche technique", "fiche tech", "ft ", "brochure", "catalogue",
        "selection", "sélection", "easyvec", "protectone", "rooftop",
        "cta", "vrf", "ria", "poteau", "extincteur", "coffret",
        "bac a sable", "pelle", "co2", "colonne seche", "colonne sèche", "ventilation",
    )
    return any(marker in f" {norm} " for marker in product_markers)


_LIGNES_ONLY_PROMPT = """
Tu es expert en devis BTP français.
Extrais uniquement les lignes d'articles de matériel ou de prestation.

RIGUEUR EXTRÊME:
- IGNORE les tables de performance (dB, débits), contact, banque, etc.
- Chaque ligne doit être un article réel avec quantité et prix (si présents).
- Si une ligne ne ressemble pas à un produit (ex: "Conseiller technique", "Pression sonore"), IGNORE-LA.

Retourne UNIQUEMENT du JSON valide:
{{
  "lignes": [
    {{
      "numero_ligne": null,
      "chapitre": null,
      "sous_chapitre": null,
      "designation": "Nom précis de l'article",
      "marque": null,
      "unite": null,
      "quantite": null,
      "prix_unitaire_ht": null,
      "montant_ht": null,
      "tva_pct": null,
      "remise_pct": null
    }}
  ]
}}

Inclure TOUTES les lignes. Ne pas inventer. JSON valide uniquement. Pour tva_pct et remise_pct, mettre le nombre (ex: 20).

Texte:
{text}
"""


# ---------------------------------------------------------------------------
# Groq API call (faster, higher rate limit)
# ---------------------------------------------------------------------------

def _call_groq(api_key: str, prompt: str, model: str = "llama-3.1-8b-instant") -> str:
    import time
    import urllib.request
    import urllib.error

    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 8192,
    }
    
    max_retries = 3
    base_wait = 1
    
    for attempt in range(max_retries):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                choices = raw.get("choices") or []
                if not choices:
                    raise RuntimeError("Aucune réponse Groq.")
                return choices[0].get("message", {}).get("content", "").strip()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
                raise RuntimeError(f"Groq HTTP {exc.code}: {body}") from exc
            if exc.code == 429 and attempt < max_retries - 1:
                wait_time = base_wait ** (attempt + 1)
                print(f"DEBUG: Groq rate limited (429). Retrying in {wait_time}s (attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
                continue
            
            body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
            raise RuntimeError(f"Groq HTTP {exc.code}: {body}") from exc
    
    raise RuntimeError("Groq: max retries exceeded")


# ---------------------------------------------------------------------------
# Gemini call (fallback)
# ---------------------------------------------------------------------------

def _call_gemini(api_key: str, prompt: str, model: str) -> str:
    import time
    import urllib.request
    import urllib.error

    model_path = model if model.startswith("models/") else f"models/{model}"
    url = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={api_key}"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192},
    }
    
    # Retry logic with exponential backoff for rate limits
    max_retries = 3
    base_wait = 2  # seconds
    
    for attempt in range(max_retries):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                candidates = raw.get("candidates") or []
                if not candidates:
                    raise RuntimeError("Aucune réponse Gemini.")
                parts = (candidates[0].get("content") or {}).get("parts") or []
                return "".join(p.get("text", "") for p in parts).strip()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
                raise RuntimeError(f"Gemini HTTP {exc.code}: {body}") from exc
            # Handle rate limit (429) with exponential backoff
            if exc.code == 429 and attempt < max_retries - 1:
                wait_time = base_wait ** (attempt + 1)  # 2s, 4s, 8s
                print(f"DEBUG: Rate limited (429). Retrying in {wait_time}s (attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
                continue
            
            body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
            raise RuntimeError(f"Gemini HTTP {exc.code}: {body}") from exc
    
    raise RuntimeError("Gemini: max retries exceeded")


def _call_local_llm(prompt: str, *, max_tokens: int = 4096) -> str:
    service = build_structured_service()
    return service.generate(prompt, temperature=0.0, max_tokens=max_tokens, json_mode=True)


def _parse_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        text = text[s : e + 1]
    
    try:
        # Basic cleanup: remove trailing commas before closing braces/brackets
        text_fixed = re.sub(r",\s*([}\]])", r"\1", text)
        return json.loads(text_fixed)
    except json.JSONDecodeError as exc:
        print(f"DEBUG: JSON Parse Error: {exc}\nRaw excerpt: {text[:500]}...", flush=True)
        # If it looks like it was truncated (no closing brace), try adding one
        if not text.endswith("}"):
            try:
                return json.loads(text + "}")
            except:
                pass
        return {}


def _is_provider_unavailable(exc: Exception) -> bool:
    message = normalize_text(str(exc))
    markers = (
        "http 401",
        "http 403",
        "http 429",
        "error code: 1010",
        "quota exceeded",
        "resource exhausted",
        "api key",
        "forbidden",
        "unauthorized",
    )
    return any(marker in message for marker in markers)


def _normalize_ligne(raw: dict[str, Any]) -> dict[str, Any]:
    designation = sanitize_text(raw.get("designation"))
    return {
        "numero_ligne": clean_str(raw.get("numero_ligne")),
        "chapitre": clean_str(raw.get("chapitre")),
        "sous_chapitre": clean_str(raw.get("sous_chapitre")),
        "designation": designation or "—",
        "marque": clean_str(raw.get("marque")),
        "unite": normalize_unit(clean_str(raw.get("unite"))),
        "quantite": _coerce(raw.get("quantite")),
        "prix_unitaire_ht": _coerce(raw.get("prix_unitaire_ht")),
        "montant_ht": _coerce(raw.get("montant_ht")),
        "vat_rate": _coerce(raw.get("tva_pct") or raw.get("vat_rate")),
        "remise_pct": _coerce(raw.get("remise_pct") or raw.get("discount_pct")),
        "attributes": _normalize_specs_to_attrs(raw.get("specs")),
    }


def _coerce(value: Any) -> float | None:
    parsed = parse_numeric_value(value, allow_zero=True)
    return float(parsed.value) if parsed.value is not None else None


def _validated_line(
    raw: dict[str, Any],
    *,
    source_file: str | None = None,
    is_technical: bool = False,
) -> dict[str, Any] | None:
    prepared = dict(raw)
    prepared["designation"] = sanitize_text(prepared.get("designation"))
    if source_file:
        prepared.setdefault("file", source_file)
        prepared.setdefault("source_file", source_file)
    if is_technical:
        if not prepared.get("doc_type"):
            prepared["doc_type"] = "product_sheet"
        if not prepared.get("chapitre") and not prepared.get("category"):
            prepared["chapitre"] = "Fiche technique / étude"
            prepared["category"] = "Fiche technique / étude"
        if not prepared.get("unite") and not prepared.get("unit"):
            prepared["unite"] = "U"
        if prepared.get("quantite") is None and prepared.get("qty") is None:
            prepared["quantite"] = 1
    classification = classify_line_item(prepared)
    if not classification.accepted and is_technical:
        classification = classify_line_item(prepared, threshold=Decimal("0.50"))
    if not classification.accepted:
        return None
    normalized, issues = normalize_line_for_commit(classification.line)
    fatal = [issue for issue in issues if issue.startswith(("SHORT_NAME", "BAD_NAME_CHARACTERS"))]
    if fatal:
        return None
    return normalized


def _normalize_specs_to_attrs(specs: Any) -> list[dict[str, Any]]:
    if not isinstance(specs, dict):
        return []
    attrs = []
    for k, v in specs.items():
        if v is not None and str(v).strip():
            attrs.append({
                "attribute_group": "technical",
                "attribute_name": normalize_text(k).replace(" ", "_"),
                "attribute_name_raw": str(k),
                "value_text": str(v),
                "value_number": _coerce(v),
            })
    return attrs


_AMOUNT_TOKEN_RE = re.compile(r"^-?\d[\d\s.,]*$")
_DATE_RE = re.compile(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b")
_REFERENCE_RE = re.compile(
    r"\b(?:devis|offre|quote)\s*(?:n[°ºo]\s*)?[:#\-]?\s*([A-Z0-9][A-Z0-9/_\-.]{1,}\d[A-Z0-9/_\-.]*)",
    re.IGNORECASE,
)
_REFERENCE_LABEL_RE = re.compile(
    r"\b(?:ref(?:erence)?|référence)\s*[:#\-]?\s*([A-Z0-9][A-Z0-9/_\-.]{1,}\d[A-Z0-9/_\-.]*)",
    re.IGNORECASE,
)
_NUMERO_DATE_REFERENCE_RE = re.compile(
    r"numero\s+date\s+reference\s+([A-Z0-9][A-Z0-9/_\-.]{1,}\d[A-Z0-9/_\-.]*)",
    re.IGNORECASE | re.DOTALL,
)
_FILENAME_REFERENCE_RE = re.compile(r"\b(?:DV|DVS|DEVIS|SAC|EMHDV)?[A-Z]{0,4}\d{4,}[\w/\-.]*\b", re.IGNORECASE)


def _extract_reference(text: str, file_path: Path) -> str | None:
    file_title = _display_stem(file_path)
    match = _REFERENCE_RE.search(file_title)
    if match:
        return clean_str(match.group(1))

    filename_match = _FILENAME_REFERENCE_RE.search(file_title)
    if filename_match:
        return clean_str(filename_match.group(0))

    for source in (text[:3000], file_title):
        match = _NUMERO_DATE_REFERENCE_RE.search(source)
        if match:
            return clean_str(match.group(1))
        match = _REFERENCE_RE.search(source)
        if match:
            return clean_str(match.group(1))
        match = _REFERENCE_LABEL_RE.search(source)
        if match:
            return clean_str(match.group(1))
    return None


def _display_stem(file_path: Path) -> str:
    stem = file_path.stem
    return re.sub(r"^[a-f0-9]{32}[\s_-]+", "", stem, flags=re.IGNORECASE)


def _extract_date(text: str) -> str | None:
    for match in _DATE_RE.finditer(text[:4000]):
        value = clean_str(match.group(1))
        if value and _valid_date_text(value):
            return value
    return None


def _valid_date_text(value: str) -> bool:
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", value)
    european = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$", value)
    if iso:
        year, month, day = (int(part) for part in iso.groups())
    elif european:
        day, month, year = (int(part) for part in european.groups())
        if year < 100:
            year += 2000
    else:
        return False
    return 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31


def _extract_total(text: str, label: str) -> float | None:
    line_pattern = re.compile(
        rf"^\s*(?:{label}|total\s+net|total\s+ht|montant\s+ht)\s*[:\-]?\s*"
        rf"([0-9][0-9\s.,]+)\s*(?:MAD|DHS?|DH|EUR|€)?\s*$",
        re.IGNORECASE,
    )
    for line in reversed(text.splitlines()):
        match = line_pattern.match(line)
        if match:
            value = parse_float(match.group(1))
            if value is not None:
                return value

    pattern = re.compile(
        rf"{label}\s*(?:ht|hors taxes|ttc)?\s*[:\-]?\s*([0-9][0-9\s.,]+)",
        re.IGNORECASE,
    )
    matches = pattern.findall(text)
    for raw in reversed(matches):
        value = parse_float(raw)
        if value is not None:
            return value
    return None


def _is_noise_line(line: str) -> bool:
    norm = normalize_text(line)
    noise_fragments = (
        "total ht", "total ttc", "montant total", "conditions", "validite",
        "page ", "email", "ice", "rc ", "rib", "iban", "compte bancaire",
        "taxe professionnelle", "cnss", "signature", "subtotal", "sous total",
        "modalite", "garantie", "meilleures salutations",
    )
    contact_line = re.match(r"^(tel|telephone|téléphone|contact)\s*[:\-]", norm)
    return (
        len(line) < 8
        or bool(contact_line)
        or norm.startswith(("total ", "subtotal ", "sous-total ", "sous total "))
        or any(fragment in norm for fragment in noise_fragments)
    )


def _number_tokens(tokens: list[str]) -> list[float]:
    values: list[float] = []
    for token in tokens:
        if not _AMOUNT_TOKEN_RE.match(token):
            return []
        value = parse_float(token)
        if value is None:
            return []
        values.append(value)
    return values


_FR_AMOUNT = r"(?:\d{1,3}(?:[.\s]\d{3})*,\d{2}|\d+,\d{2})"
_DV_PREFIX_RE = re.compile(rf"^({_FR_AMOUNT})({_FR_AMOUNT})({_FR_AMOUNT})(.+)$")
_UNIT_OFFER_RE = re.compile(rf"^([A-Z])(.+?)\s+({_FR_AMOUNT})\s+({_FR_AMOUNT})(\d+,\d{{2}})$")
_PRICE_ON_REQUEST_RE = re.compile(r"sur\s+dem(?:ande)?\.?", re.IGNORECASE)
_NUMERIC_PIECE_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
_PRODUCT_SIGNAL_RE = re.compile(
    r"\b(?:accessoire|bac|bouche|caisson|cartouche|centrale|clapet|co2|coffret|diffuseur|"
    r"easyvec|echangeur|extincteur|fantom|filtre|gaine|gainable|grille|inova|isolation|lavabo|mitigeur|modele|modèle|module|moteur|"
    r"pelle|pompe|poteau|protectone|ria|robinet|rooftop|split|tube|vanne|variateur|"
    r"ventilateur|visiere|visière|vrf|wc)\b",
    re.IGNORECASE,
)


def _looks_like_product_designation(value: str) -> bool:
    norm = normalize_text(value)
    return bool(
        len(value.strip()) >= 8
        and not _is_noise_line(value)
        and (
            _PRODUCT_SIGNAL_RE.search(value)
            or re.search(r"\b[A-Z0-9]{3,}[-/][A-Z0-9-]{2,}\b", value)
            or re.search(r"\b[A-Z]{2,}\d{2,}[A-Z0-9/-]*\b", value)
            or re.search(r"^\d{5,}\s+\S.{4,}", value)
            or re.search(r"\bprix\s+n[°ºo]?\s*\d", norm)
            or re.search(r"\b\d+(?:[,.]\d+)?\s*(?:kw|m3/h|m³/h|mm|pa|v|hz|dn)\b", norm)
        )
    )


def _clean_table_description(value: str) -> str | None:
    text = clean_str(value)
    if not text:
        return None
    text = re.sub(r"^\d+(?:\.\d+)*\s+", "", text)
    text = re.sub(r"^(?:N[°ºo]\s*)?\d{1,4}\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" -:")
    return sanitize_text(text)


def _make_quote_line(
    *,
    numero_ligne: str | None,
    designation: str,
    quantite: float | None,
    prix_unitaire_ht: float | None,
    montant_ht: float | None,
    chapitre: str | None = None,
    unite: str | None = "U",
    attributes: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    designation = sanitize_text(designation)
    if not designation or not _looks_like_product_designation(designation):
        return None
    line = {
        "numero_ligne": clean_str(numero_ligne),
        "chapitre": chapitre,
        "sous_chapitre": None,
        "designation": designation,
        "marque": _guess_brand(designation),
        "unite": normalize_unit(unite) if unite else "U",
        "quantite": quantite,
        "prix_unitaire_ht": prix_unitaire_ht,
        "montant_ht": montant_ht,
        "attributes": attributes if attributes is not None else _extract_inline_attributes(designation),
    }
    return line


def _parse_price_or_request(value: str) -> float | None:
    if _PRICE_ON_REQUEST_RE.search(value):
        return None
    return parse_float(value)


def _parse_dab_quote_line(line: str, current_section: str | None) -> dict[str, Any] | None:
    amount_or_request = rf"(?:{_FR_AMOUNT}|0(?:[,.]00)?|Sur\s+dem\.?|Sur\s+demande)"
    match = re.match(
        rf"^(?P<num>\d+(?:\.\d+)*)\s+(?P<ref>[A-Z0-9-]{{1,}})\s+"
        rf"(?P<desc>.+?)\s+(?P<qty>\d+(?:[,.]\d+)?)\s+"
        rf"(?P<pu>{amount_or_request})\s+(?P<total>{amount_or_request})\s*$",
        line,
        re.IGNORECASE,
    )
    if not match:
        match = re.match(
            rf"^(?P<num>\d+(?:\.\d+)*)\s+(?P<ref>-)\s+(?P<desc>.+?)\s+"
            rf"(?P<qty>\d+(?:[,.]\d+)?)\s+(?P<pu>{amount_or_request})\s+"
            rf"(?P<total>{amount_or_request})\s*$",
            line,
            re.IGNORECASE,
        )
    if not match:
        return None
    desc = _clean_table_description(f"{match.group('ref')} {match.group('desc')}")
    if not desc:
        return None
    return _make_quote_line(
        numero_ligne=match.group("num"),
        chapitre=current_section,
        designation=desc,
        quantite=parse_float(match.group("qty")),
        prix_unitaire_ht=_parse_price_or_request(match.group("pu")),
        montant_ht=_parse_price_or_request(match.group("total")),
        unite="U",
    )


def _parse_aerem_quote_line(line: str, current_section: str | None) -> dict[str, Any] | None:
    amount = _FR_AMOUNT
    match = re.match(
        rf"^(?P<flow>\d+(?:[,.]\d+)?)\s+(?P<pressure>\d+(?:[,.]\d+)?)\s+"
        rf"(?P<qty>\d+(?:[,.]\d+)?)\s+(?P<pu>{amount})\s+"
        rf"(?P<total>{amount})(?P<desc>[A-Z0-9/ -].+)$",
        line,
        re.IGNORECASE,
    )
    if match:
        desc = _clean_table_description(match.group("desc"))
        if not desc:
            return None
        attrs = [
            _attr("technical", "flow_rate", "Débit", match.group("flow"), parse_float(match.group("flow")), "m3/h"),
            _attr("technical", "pressure", "Pression", match.group("pressure"), parse_float(match.group("pressure")), "Pa"),
            *_extract_inline_attributes(desc),
        ]
        return _make_quote_line(
            numero_ligne=None,
            chapitre=current_section,
            designation=desc,
            quantite=parse_float(match.group("qty")),
            prix_unitaire_ht=parse_float(match.group("pu")),
            montant_ht=parse_float(match.group("total")),
            unite="U",
            attributes=attrs,
        )

    match = re.match(
        rf"^(?P<qty>\d+(?:[,.]\d+)?)\s+(?P<pu>{amount})\s+"
        rf"(?P<total>{amount})(?P<desc>[A-Z0-9/ -].+)$",
        line,
        re.IGNORECASE,
    )
    if not match:
        return None
    desc = _clean_table_description(match.group("desc"))
    if not desc:
        return None
    return _make_quote_line(
        numero_ligne=None,
        chapitre=current_section,
        designation=desc,
        quantite=parse_float(match.group("qty")),
        prix_unitaire_ht=parse_float(match.group("pu")),
        montant_ht=parse_float(match.group("total")),
        unite="U",
    )


def _parse_fipromat_quote_line(
    line: str,
    current_section: str | None,
    pending_designation: str | None,
) -> dict[str, Any] | None:
    amount = r"\d[\d\s]*,\d{2}"
    match = re.match(
        rf"^(?P<pos>\d{{1,4}})\s+(?P<ref>\d{{5,}})\s*(?P<desc>.*?)\s+"
        rf"(?P<qty>\d+(?:[,.]\d+)?)\s+(?P<unit>[A-Z]{{1,5}})\s+"
        rf"(?P<pu>{amount})\s*(?:€|EUR)?\s+(?P<total>{amount})(?:\s+.+)?$",
        line,
        re.IGNORECASE,
    )
    if not match:
        return None
    desc = _clean_table_description(match.group("desc") or pending_designation or match.group("ref"))
    if not desc:
        return None
    if desc == match.group("ref") and pending_designation:
        desc = pending_designation
    return _make_quote_line(
        numero_ligne=match.group("pos"),
        chapitre=current_section,
        designation=f"{match.group('ref')} {desc}",
        quantite=parse_float(match.group("qty")),
        prix_unitaire_ht=parse_float(match.group("pu")),
        montant_ht=parse_float(match.group("total")),
        unite=match.group("unit"),
    )


def _numeric_piece(value: str) -> bool:
    return bool(_NUMERIC_PIECE_RE.match(value.replace("\u00a0", " ")))


def _parse_grouped_number(parts: list[str]) -> float | None:
    if not parts or not all(_numeric_piece(part) for part in parts):
        return None
    return parse_float(" ".join(parts))


def _best_tail_price_split(numeric_tail: list[str]) -> tuple[float, float, float] | None:
    best: tuple[float, float, float, float] | None = None
    max_parts = min(len(numeric_tail), 8)
    tail = numeric_tail[-max_parts:]
    for qty_end in range(1, min(3, len(tail) - 1) + 1):
        qty = _parse_grouped_number(tail[:qty_end])
        if qty is None or qty <= 0 or qty > 10000:
            continue
        for pu_end in range(qty_end + 1, len(tail)):
            pu = _parse_grouped_number(tail[qty_end:pu_end])
            total = _parse_grouped_number(tail[pu_end:])
            if pu is None or total is None or pu < 0 or total < 0:
                continue
            expected = qty * pu
            tolerance = max(5.0, abs(total) * 0.03)
            error = abs(expected - total)
            if error <= tolerance:
                candidate = (error, qty, pu, total)
                if best is None or candidate < best:
                    best = candidate
    if best is None:
        return None
    _, qty, pu, total = best
    return qty, pu, total


def _parse_trailing_price_quote_line(line: str, current_section: str | None) -> dict[str, Any] | None:
    stripped = re.sub(r"\s+", " ", line).strip()
    if not stripped or _is_noise_line(stripped):
        return None
    tokens = stripped.split()
    while tokens and normalize_text(tokens[-1]) in {"mad", "dh", "dhs", "eur", "euro", "euros", "€"}:
        tokens.pop()
    numeric_tail: list[str] = []
    idx = len(tokens) - 1
    while idx >= 0 and _numeric_piece(tokens[idx]):
        numeric_tail.insert(0, tokens[idx])
        idx -= 1
    if len(numeric_tail) < 3:
        return None
    split = _best_tail_price_split(numeric_tail)
    if split is None:
        return None
    qty, pu, total = split
    desc_tokens = tokens[: idx + 1]
    if not desc_tokens:
        return None
    desc = _clean_table_description(" ".join(desc_tokens))
    if not desc:
        return None
    return _make_quote_line(
        numero_ligne=None,
        chapitre=current_section,
        designation=desc,
        quantite=qty,
        prix_unitaire_ht=pu,
        montant_ht=total,
        unite="U",
    )


def _extract_structured_quote_table_lines(text: str, max_lines: int = 500) -> list[dict[str, Any]]:
    norm_head = normalize_text(text[:8000])
    if not (
        _looks_like_quote_table_header(norm_head)
        or "pos.n" in norm_head
        or "p u net montant ht" in norm_head
        or "pu / eur total / eur" in norm_head
        or "p.u (ht)" in norm_head
    ):
        return []

    lines: list[dict[str, Any]] = []
    current_section: str | None = None
    pending_designation: str | None = None
    continuation_target_index: int | None = None
    inside_quote_area = False
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        norm = normalize_text(line)
        if _looks_like_quote_table_header(norm) or "pos.n" in norm or "p u net montant ht" in norm:
            inside_quote_area = True
            pending_designation = None
            continue
        if not inside_quote_area and not re.match(r"^\d+(?:\.\d+)?\s+", line):
            continue
        if norm.startswith(("total ", "total ht", "tva", "total ttc", "net a payer", "conditions", "validite")):
            continue
        if (
            re.match(r"^(lot|chapitre|section|prix)\b", norm)
            and not re.search(_FR_AMOUNT, line)
            and _parse_trailing_price_quote_line(line, current_section) is None
        ):
            current_section = line[:180]
            pending_designation = None
            continue
        if (
            line.isupper()
            and len(line) <= 120
            and not re.search(_FR_AMOUNT, line)
            and _parse_trailing_price_quote_line(line, current_section) is None
        ):
            current_section = line
            pending_designation = line if _looks_like_product_designation(line) else None
            continue

        parsed = (
            _parse_dab_quote_line(line, current_section)
            or _parse_aerem_quote_line(line, current_section)
            or _parse_fipromat_quote_line(line, current_section, pending_designation)
            or _parse_trailing_price_quote_line(line, current_section)
        )
        if parsed:
            lines.append(parsed)
            continuation_target_index = (
                len(lines) - 1
                if any(
                    attr.get("attribute_name") == "flow_rate"
                    for attr in (parsed.get("attributes") or [])
                    if isinstance(attr, dict)
                )
                else None
            )
            pending_designation = parsed.get("designation")
            if len(lines) >= max_lines:
                break
            continue

        if (
            continuation_target_index is not None
            and 0 <= continuation_target_index < len(lines)
            and len(line) <= 160
            and not re.search(_FR_AMOUNT, line)
            and not norm.startswith(("debit", "débit", "rc ", "page "))
            and not _looks_like_quote_table_header(norm)
            and not _is_noise_line(line)
        ):
            previous = lines[continuation_target_index]
            extra = sanitize_text(line)
            if extra and _looks_like_product_designation(f"{previous.get('designation')} {extra}"):
                previous["designation"] = sanitize_text(f"{previous.get('designation')} {extra}")
                previous["attributes"] = _extract_inline_attributes(previous["designation"])
                pending_designation = previous["designation"]
                continue

        if (
            len(line) >= 8
            and len(line) <= 180
            and not _looks_like_quote_table_header(norm)
            and _looks_like_product_designation(line)
            and not re.search(_FR_AMOUNT, line)
        ):
            pending_designation = line

    return _dedupe_lines(lines)[:max_lines]


def _extract_special_quote_lines(text: str, max_lines: int = 300) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    lines.extend(_extract_structured_quote_table_lines(text, max_lines=max_lines))
    if len(lines) >= max_lines:
        return _dedupe_lines(lines)[:max_lines]
    lines.extend(_extract_koolair_offer_lines(text, max_lines=max_lines))
    if len(lines) >= max_lines:
        return _dedupe_lines(lines)[:max_lines]
    lines.extend(_extract_block_column_quote_lines(text, max_lines=max_lines))
    if len(lines) >= max_lines:
        return _dedupe_lines(lines)[:max_lines]
    lines.extend(_extract_amount_prefixed_quote_lines(text, max_lines=max_lines))
    if len(lines) < max_lines:
        lines.extend(_extract_unit_prefixed_offer_lines(text, max_lines=max_lines - len(lines)))
    if len(lines) < max_lines:
        lines.extend(_extract_ventilation_selection_lines(text, max_lines=max_lines - len(lines)))
    return _dedupe_lines(lines)[:max_lines]


def _extract_block_column_quote_lines(text: str, max_lines: int = 100) -> list[dict[str, Any]]:
    norm = normalize_text(text[:5000])
    if "designation qte p u ht montant ht" not in norm and "designation qte p u" not in norm:
        return []
    clean_lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    clean_lines = [line for line in clean_lines if line]
    try:
        header_idx = next(i for i, line in enumerate(clean_lines) if "Désignation" in line and "Montant" in line)
    except StopIteration:
        return []

    desc_lines: list[str] = []
    number_lines: list[str] = []
    in_numbers = False
    for line in clean_lines[header_idx + 1:]:
        norm_line = normalize_text(line)
        if norm_line.startswith(("total ht", "tva", "total ttc", "validite")):
            break
        if norm_line in {"fourniture", "fourniture :"}:
            continue
        if re.fullmatch(r"\d[\d\s.,]*", line):
            in_numbers = True
            number_lines.append(line)
        elif not in_numbers:
            desc_lines.append(line)

    descriptions = _group_block_descriptions(desc_lines)
    if not descriptions or len(number_lines) < len(descriptions) * 3:
        return []
    count = min(len(descriptions), len(number_lines) // 3, max_lines)
    quantities = number_lines[:count]
    prices = number_lines[count: count * 2]
    totals = number_lines[count * 2: count * 3]
    lines: list[dict[str, Any]] = []
    for idx in range(count):
        description = descriptions[idx]
        lines.append(
            {
                "numero_ligne": None,
                "chapitre": "Fourniture",
                "sous_chapitre": None,
                "designation": sanitize_text(description),
                "marque": _guess_brand(description),
                "unite": "U",
                "quantite": parse_float(quantities[idx]),
                "prix_unitaire_ht": parse_float(prices[idx]),
                "montant_ht": parse_float(totals[idx]),
                "attributes": _extract_inline_attributes(description),
            }
        )
    return lines


def _group_block_descriptions(desc_lines: list[str]) -> list[str]:
    starts = (
        "RIA ", "Extincteur ", "Poteau ", "Coffret ", "Bac ", "Pelle ",
        "Clapet ", "Caisson ", "CTA ", "Grille ",
    )
    groups: list[str] = []
    current = ""
    for line in desc_lines:
        if line.startswith(starts) and current:
            groups.append(current.strip())
            current = line
        else:
            current = f"{current} {line}".strip()
    if current:
        groups.append(current.strip())
    return groups


def _extract_amount_prefixed_quote_lines(text: str, max_lines: int = 200) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    current_section: str | None = None
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        section_match = re.search(r"Sec\s*tion\s*:\s*([^0]+.+)$", line, re.IGNORECASE)
        if section_match:
            current_section = clean_str(section_match.group(0))
        match = _DV_PREFIX_RE.match(line)
        if not match:
            continue
        amount = parse_float(match.group(1))
        unit_price = parse_float(match.group(2))
        quantity = parse_float(match.group(3))
        description = clean_str(match.group(4))
        if not description or not amount or amount <= 0:
            continue
        lines.append(
            {
                "numero_ligne": None,
                "chapitre": current_section,
                "sous_chapitre": None,
                "designation": sanitize_text(description),
                "marque": _guess_brand(description),
                "unite": "U",
                "quantite": quantity,
                "prix_unitaire_ht": unit_price,
                "montant_ht": amount,
                "attributes": _extract_inline_attributes(description),
            }
        )
        if len(lines) >= max_lines:
            break
    return lines


def _extract_unit_prefixed_offer_lines(text: str, max_lines: int = 200) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    current_section: str | None = None
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if line.startswith("***"):
            current_section = clean_str(line.strip("* "))
            continue
        match = _UNIT_OFFER_RE.match(line)
        if not match:
            continue
        unit, description, unit_price_raw, amount_raw, quantity_raw = match.groups()
        description = clean_str(description)
        amount = parse_float(amount_raw)
        unit_price = parse_float(unit_price_raw)
        quantity = parse_float(quantity_raw)
        if not description or not amount or amount <= 0:
            continue
        lines.append(
            {
                "numero_ligne": None,
                "chapitre": current_section,
                "sous_chapitre": None,
                "designation": sanitize_text(description),
                "marque": _guess_brand(description),
                "unite": normalize_unit(unit),
                "quantite": quantity,
                "prix_unitaire_ht": unit_price,
                "montant_ht": amount,
                "attributes": _extract_inline_attributes(description),
            }
        )
        if len(lines) >= max_lines:
            break
    return lines


def _extract_ventilation_selection_lines(text: str, max_lines: int = 200) -> list[dict[str, Any]]:
    norm = normalize_text(text[:5000])
    if "reference flux pression name" not in norm:
        return []
    pattern = re.compile(
        r"(?P<flow>\d{3,6})\s*m[³3\?/]*h\s+"
        r"(?P<pressure>\d{2,5})\s*Pa\s+"
        r"(?P<ref>[A-Z0-9]{6,})\s+"
        r"(?P<name>[A-Z][^\n]+?)\n"
        r"(?:\([^\n]+\)\n)?"
        r"(?P<qty>\d+(?:,\d+)?)",
        re.IGNORECASE,
    )
    lines: list[dict[str, Any]] = []
    for match in pattern.finditer(text):
        description = clean_str(match.group("name"))
        if not description:
            continue
        excerpt_before = text[max(0, match.start() - 220):match.start()]
        chapter = _guess_selection_chapter(excerpt_before)
        flow = parse_float(match.group("flow"))
        pressure = parse_float(match.group("pressure"))
        attrs = [
            _attr("technical", "flow_rate", "Flux", match.group("flow"), flow, "m3/h"),
            _attr("technical", "pressure", "Pression", match.group("pressure"), pressure, "Pa"),
        ]
        power_match = re.search(r"(\d+(?:,\d+)?)\s*kW", description, re.IGNORECASE)
        if power_match:
            attrs.append(_attr("electrical", "power", "Puissance", power_match.group(1), parse_float(power_match.group(1)), "kW"))
        lines.append(
            {
                "numero_ligne": clean_str(match.group("ref")),
                "chapitre": chapter,
                "sous_chapitre": None,
                "designation": sanitize_text(description),
                "marque": "Casals",
                "unite": "U",
                "quantite": parse_float(match.group("qty")),
                "prix_unitaire_ht": None,
                "montant_ht": None,
                "attributes": attrs,
            }
        )
        if len(lines) >= max_lines:
            break
    return lines


def _extract_cta_selection_lines(text: str, max_lines: int = 50) -> list[dict[str, Any]]:
    norm = normalize_text(text[:6000])
    if "item n" not in norm or "code" not in norm or "description" not in norm:
        return []
    pattern = re.compile(
        r"^\s*(?P<item>\d{3})\s+"
        r"(?P<code>CTA\s+\d{2}\s*-\s*Q(?P<flow>\d{3,6})\s*M3/H)\s+"
        r"(?P<qty>\d+(?:[.,]\d+)?)\s+"
        r"(?P<desc>.+?)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    lines: list[dict[str, Any]] = []
    brand = _guess_brand(text[:6000]) or "Ciat"
    for match in pattern.finditer(text):
        code = clean_str(match.group("code"))
        desc = clean_str(match.group("desc"))
        if not code or not desc:
            continue
        lines.append(
            {
                "numero_ligne": clean_str(match.group("item")),
                "chapitre": "Sélections CTA",
                "sous_chapitre": None,
                "designation": sanitize_text(f"{code} {desc}"),
                "marque": brand,
                "unite": "U",
                "quantite": parse_float(match.group("qty")),
                "prix_unitaire_ht": None,
                "montant_ht": None,
                "attributes": [
                    _attr("technical", "flow_rate", "Débit", match.group("flow"), parse_float(match.group("flow")), "m3/h"),
                ],
            }
        )
        if len(lines) >= max_lines:
            break
    return lines


def _guess_selection_chapter(excerpt: str) -> str | None:
    for marker in ("CAISSON D'EXTRACTION", "CAISSON D'AIR NEUF", "DESENFUMAGE", "VENTILATION MECANIQUE"):
        if marker in excerpt.upper():
            return marker.title()
    return None


def _extract_koolair_offer_lines(text: str, max_lines: int = 100) -> list[dict[str, Any]]:
    norm = normalize_text(text[:4000])
    if "mad/unite" not in norm and "mad/unité" not in norm:
        return []
    amount = r"\d{1,3}(?:\s\d{3})*,\d{2}|\d+,\d{2}"
    pattern = re.compile(
        rf"^\s*(?P<pos>\d{{1,3}})\s+"
        rf"(?:(?P<ref>Prix\s+N[°ºo]\s*[\d.]+|[A-Z]{{1,3}}-\d+[A-Za-z0-9-]*|PM)\s+)?"
        rf"(?P<desc>.*?)\s+"
        rf"(?P<qty>\d+(?:[.,]\d+)?)\s+"
        rf"(?P<unit>{amount})\s+MAD\s+"
        rf"(?P<total>{amount})\s+MAD(?:\s+.*)?$",
        re.IGNORECASE,
    )
    lines: list[dict[str, Any]] = []
    pending_designation: str | None = None
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        parsed = _parse_koolair_amount_line(line, pending_designation)
        if parsed:
            lines.append(parsed)
            pending_designation = None
            if len(lines) >= max_lines:
                break
            continue
        match = pattern.match(line)
        if not match:
            if re.match(r"^\s*\d{1,3}\s+", line) and re.search(r"\bPM\b", line, re.IGNORECASE):
                pending_designation = None
                continue
            if (
                line
                and not _looks_like_quote_table_header(normalize_text(line))
                and not _is_noise_line(line)
                and _looks_like_product_designation(line)
            ):
                pending_designation = line
            continue
        ref = clean_str(match.group("ref")) or f"Prix N°{match.group('pos')}"
        inline_desc = clean_str(match.group("desc"))
        designation_parts = [pending_designation, inline_desc, ref]
        designation = clean_str(" ".join(part for part in designation_parts if part)) or ref
        pending_designation = None
        lines.append(
            {
                "numero_ligne": clean_str(match.group("pos")),
                "chapitre": "Offre Koolair",
                "sous_chapitre": None,
                "designation": sanitize_text(designation),
                "marque": "Koolair",
                "unite": "U",
                "quantite": parse_float(match.group("qty")),
                "prix_unitaire_ht": parse_float(match.group("unit")),
                "montant_ht": parse_float(match.group("total")),
                "attributes": [],
            }
        )
        if len(lines) >= max_lines:
            break
    return lines


def _parse_koolair_amount_line(line: str, pending_designation: str | None) -> dict[str, Any] | None:
    if " MAD" not in line.upper() or not re.match(r"^\s*\d{1,3}\s+", line):
        return None
    amount_match = list(re.finditer(r"(\d[\d\s]*,\d{2})\s+MAD", line, re.IGNORECASE))
    if len(amount_match) < 2:
        return None
    total_raw = amount_match[-1].group(1)
    total = parse_float(total_raw)
    if total is None:
        return None
    before_total = line[: amount_match[-1].start()].rstrip()
    before_unit = re.sub(r"\s+MAD\s*$", "", before_total, flags=re.IGNORECASE).strip()
    head = re.match(r"^\s*(?P<pos>\d{1,3})\s+(?P<rest>.+)$", before_unit)
    if not head:
        return None
    pos = head.group("pos")
    tokens = head.group("rest").split()
    tail_start = len(tokens)
    while tail_start > 0 and _numeric_piece(tokens[tail_start - 1]):
        tail_start -= 1
    numeric_tail = tokens[tail_start:]
    if len(numeric_tail) < 2:
        return None
    best: tuple[float, int, int, float, float] | None = None
    for suffix_start in range(0, max(1, len(numeric_tail) - 1)):
        suffix = numeric_tail[suffix_start:]
        for qty_end in range(1, min(3, len(suffix)) + 1):
            qty = _parse_grouped_number(suffix[:qty_end])
            unit = _parse_grouped_number(suffix[qty_end:])
            if qty is None or unit is None or qty <= 0 or unit <= 0:
                continue
            error = abs(qty * unit - total)
            if error <= max(5.0, abs(total) * 0.03):
                candidate = (error, suffix_start, qty_end, qty, unit)
                if best is None or candidate < best:
                    best = candidate
    if best is None:
        return None
    _, suffix_start, _qty_end, qty, unit = best
    desc_tokens = tokens[:tail_start] + numeric_tail[:suffix_start]
    ref = None
    if desc_tokens and re.fullmatch(r"Prix\s*", desc_tokens[0], re.IGNORECASE):
        pass
    if desc_tokens:
        maybe_ref = " ".join(desc_tokens[:2]) if len(desc_tokens) >= 2 and normalize_text(desc_tokens[0]) == "prix" else desc_tokens[0]
        if re.fullmatch(r"Prix\s*N[°ºo]?\s*[\d.]+", maybe_ref, re.IGNORECASE) or re.fullmatch(
            r"[A-Z]{1,3}-\d+[A-Za-z0-9-]*|PM", maybe_ref, re.IGNORECASE
        ):
            ref = maybe_ref
            desc_tokens = desc_tokens[2:] if " " in maybe_ref else desc_tokens[1:]
    inline_desc = clean_str(" ".join(desc_tokens))
    if not ref and not pending_designation and not inline_desc:
        ref = f"Prix N°{pos}"
    designation = clean_str(" ".join(part for part in (pending_designation, inline_desc, ref) if part))
    if not designation:
        return None
    return _make_quote_line(
        numero_ligne=pos,
        chapitre="Offre Koolair",
        designation=designation,
        quantite=qty,
        prix_unitaire_ht=unit,
        montant_ht=total,
        unite="U",
    )


def _looks_like_quote_table_header(norm: str) -> bool:
    return (
        ("designation" in norm or "désignation" in norm or "description" in norm)
        and any(marker in norm for marker in ("qte", "quantite", "qté"))
        and any(marker in norm for marker in ("pu", "p u", "p.u", "prix unitaire", "unitaire", "mad unite", "mad/unite"))
        and any(marker in norm for marker in ("total", "montant"))
    )


def _strip_trailing_currency(parts: list[str]) -> list[str]:
    cleaned = list(parts)
    while cleaned and normalize_text(cleaned[-1]) in {"mad", "dh", "dhs", "eur", "euro", "euros"}:
        cleaned.pop()
    return cleaned


def _extract_local_lines(text: str, max_lines: int = 200) -> list[dict[str, Any]]:
    special_lines = _extract_special_quote_lines(text, max_lines=max_lines)
    if len(special_lines) >= 5:
        return special_lines

    lines: list[dict[str, Any]] = []
    current_chapter: str | None = None
    pending_designation: str | None = None
    pending_brand: str | None = None
    header_norm = normalize_text(text[:5000])
    has_table_header = "code article designation" in header_norm or any(
        _looks_like_quote_table_header(normalize_text(line))
        for line in text[:5000].splitlines()
    )
    inside_table = not has_table_header

    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        norm = normalize_text(line)
        if not inside_table:
            if "code article" in norm and "designation" in norm or _looks_like_quote_table_header(norm):
                inside_table = True
            continue
        if _looks_like_quote_table_header(norm):
            pending_designation = None
            continue
        if re.search(r"\bPM\b\s*$", line, re.IGNORECASE):
            pending_designation = None
            continue
        if _is_noise_line(line):
            continue

        if ("sous-total" in norm or "sous total" in norm) and len(line) <= 140:
            current_chapter = re.sub(r"\s+Sous-?total.*$", "", line, flags=re.IGNORECASE).strip() or line[:180]
            pending_designation = None
            continue

        if re.match(r"^(lot|chapitre|poste)\b", norm) or (
            line.isupper() and not any(char.isdigit() for char in line) and len(line) <= 80
        ):
            if not any(char.isdigit() for char in line[-12:]):
                current_chapter = line[:180]
                pending_brand = _guess_brand(line) or pending_brand
                continue

        structured_line = _parse_trailing_price_quote_line(line, current_chapter)
        if structured_line:
            lines.append(structured_line)
            pending_designation = None
            if len(lines) >= max_lines:
                break
            continue

        if pending_designation and re.fullmatch(r"[\d\s.,]+", line):
            amount_tokens = re.findall(_FR_AMOUNT, line)
            if len(amount_tokens) >= 3:
                qte = parse_float(amount_tokens[-3])
                prix_unitaire = parse_float(amount_tokens[-2])
                montant = parse_float(amount_tokens[-1])
                lines.append(
                    {
                        "numero_ligne": None,
                        "chapitre": current_chapter,
                        "sous_chapitre": None,
                        "designation": sanitize_text(pending_designation),
                        "marque": pending_brand or _guess_brand(pending_designation),
                        "unite": "U",
                        "quantite": qte,
                        "prix_unitaire_ht": prix_unitaire,
                        "montant_ht": montant,
                        "attributes": _extract_inline_attributes(pending_designation),
                    }
                )
                pending_designation = None
                if len(lines) >= max_lines:
                    break
                continue

        parts = _strip_trailing_currency(line.split())
        if len(parts) < 3:
            if not _AMOUNT_TOKEN_RE.match(line):
                pending_designation = f"{pending_designation or ''} {line}".strip()
            continue

        tail_len = 3 if len(parts) >= 6 else 2
        values = _number_tokens(parts[-tail_len:])
        if not values:
            numeric_values = _number_tokens(parts)
            if len(numeric_values) >= 3 and pending_designation:
                qte, prix_unitaire, montant = numeric_values[-3], numeric_values[-2], numeric_values[-1]
                lines.append(
                    {
                        "numero_ligne": None,
                        "chapitre": current_chapter,
                        "sous_chapitre": None,
                        "designation": sanitize_text(pending_designation),
                        "marque": pending_brand or _guess_brand(pending_designation),
                        "unite": "U",
                        "quantite": qte,
                        "prix_unitaire_ht": prix_unitaire,
                        "montant_ht": montant,
                        "attributes": _extract_inline_attributes(pending_designation),
                    }
                )
                pending_designation = None
                if len(lines) >= max_lines:
                    break
            elif not any(char.isdigit() for char in line) or len(line) > 12:
                pending_designation = f"{pending_designation or ''} {line}".strip()
            continue

        unit = None
        description_parts = parts[:-tail_len]
        if description_parts:
            maybe_unit = normalize_unit(description_parts[-1])
            if maybe_unit in {"U", "ENS", "ML", "M", "M²", "M³", "KG", "T", "H", "FF", "LOT"}:
                unit = maybe_unit
                description_parts = description_parts[:-1]

        designation = clean_str(" ".join(description_parts))
        if pending_designation:
            designation = clean_str(f"{pending_designation} {designation or ''}") or pending_designation
        if not designation or len(designation) < 8:
            continue

        quantite = values[-3] if len(values) == 3 else None
        prix_unitaire = values[-2] if len(values) >= 2 else None
        montant = values[-1]

        lines.append(
            {
                "numero_ligne": None,
                "chapitre": current_chapter,
                "sous_chapitre": None,
                "designation": sanitize_text(designation),
                "marque": pending_brand or _guess_brand(designation),
                "unite": unit,
                "quantite": quantite,
                "prix_unitaire_ht": prix_unitaire,
                "montant_ht": montant,
                "attributes": _extract_inline_attributes(designation),
            }
        )
        pending_designation = None
        if len(lines) >= max_lines:
            break

    if len(special_lines) > len(lines):
        return special_lines
    if special_lines:
        seen = {
            (
                normalize_text(str(line.get("designation") or "")),
                str(line.get("quantite")),
                str(line.get("prix_unitaire_ht")),
                str(line.get("montant_ht")),
            )
            for line in lines
        }
        for line in special_lines:
            key = (
                normalize_text(str(line.get("designation") or "")),
                str(line.get("quantite")),
                str(line.get("prix_unitaire_ht")),
                str(line.get("montant_ht")),
            )
            if key not in seen:
                lines.append(line)
                seen.add(key)
    return lines[:max_lines]


def _field_value(text: str, label: str) -> str | None:
    pattern = re.compile(rf"^{re.escape(label)}\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
    match = pattern.search(text)
    if match:
        value_lines = [match.group(1).strip()]
        tail = text[match.end():].splitlines()
        for line in tail[:3]:
            clean = line.strip()
            if not clean:
                continue
            if ":" in clean:
                break
            if re.match(r"^[\d\s.,%]+$", clean):
                break
            value_lines.append(clean)
        return clean_str(" ".join(value_lines))

    stop_labels = (
        "Nom produit", "Code article", "Numéro EAN", "Numero EAN", "Prix",
        "Technique", "Matériaux", "Materiaux", "Installation", "Liquide",
        "Donnée électrique", "Donnee electrique", "Réservoir", "Reservoir",
        "Autres", "Rendement moteur",
    )
    flat = re.sub(r"\s+", " ", text)
    stop = "|".join(re.escape(item) for item in stop_labels if item != label)
    pattern = re.compile(
        rf"{re.escape(label)}\s*:\s*(.+?)(?=\s+(?:{stop})\s*:|$)",
        re.IGNORECASE,
    )
    flat_match = pattern.search(flat)
    if flat_match:
        return clean_str(flat_match.group(1).strip(" :-"))
    return None


def _looks_like_product_sheet(text: str) -> bool:
    norm = normalize_text(text[:6000])
    return "description valeur" in norm and "nom produit" in norm and "prix" in norm


def _extract_product_sheet_line(file_path: Path, text: str) -> dict[str, Any] | None:
    if not _looks_like_product_sheet(text):
        return None

    title = re.sub(r"[_\-]+", " ", _display_stem(file_path)).strip()
    product_name = _clean_product_name(_field_value(text, "Nom produit") or title)
    code_article = _field_value(text, "Code article")
    if code_article and "sur demande" in normalize_text(code_article):
        code_article = _extract_reference("", file_path)

    price = None
    price_match = re.search(r"Prix\s*:\s*(?:[A-Z]{3}|MAD|EUR)?\s*([0-9][0-9.,]*)", text, re.IGNORECASE)
    if price_match:
        price = parse_float(price_match.group(1))

    brand = "Grundfos" if "grundfos" in normalize_text(text[:2000]) else None
    return {
        "numero_ligne": code_article,
        "chapitre": "Fiche technique produit",
        "sous_chapitre": None,
        "designation": product_name,
        "marque": brand,
        "unite": "U",
        "quantite": 1.0,
        "prix_unitaire_ht": price,
        "montant_ht": price,
        "attributes": _extract_product_sheet_attributes(text),
    }


def _clean_product_name(value: str) -> str:
    text = re.sub(r"\s+", " ", value).strip()
    match = re.match(r"(.+?\bU2)\s+\d{2,3}\s+([A-Z](?:-[A-Z]){4})(?:\s+\d{2,3})?$", text)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return re.sub(r"\s+\d{2,3}$", "", text)


def _extract_product_sheet_attributes(text: str) -> list[dict[str, Any]]:
    field_map = [
        ("Nom produit", "commercial", "product_name"),
        ("Code article", "commercial", "article_code"),
        ("Numéro EAN", "commercial", "ean"),
        ("Prix", "commercial", "price"),
        ("Débit", "technical", "flow_rate"),
        ("Débit nominal", "technical", "nominal_flow_rate"),
        ("H maxi", "technical", "max_head"),
        ("Hauteur maxi", "technical", "max_head"),
        ("Pression", "technical", "pressure"),
        ("Puissance", "electrical", "power"),
        ("P1", "electrical", "input_power"),
        ("P2", "electrical", "output_power"),
        ("Tension", "electrical", "voltage"),
        ("Fréquence", "electrical", "frequency"),
        ("Intensité", "electrical", "current"),
        ("Indice de protection", "electrical", "ip_rating"),
        ("Classe d'isolation", "electrical", "insulation_class"),
        ("Poids net", "logistics", "net_weight"),
        ("Poids brut", "logistics", "gross_weight"),
        ("Dimensions", "logistics", "dimensions"),
        ("Matériaux", "material", "materials"),
        ("Materiaux", "material", "materials"),
        ("Installation", "installation", "installation"),
        ("Liquide", "technical", "liquid"),
        ("Température liquide", "technical", "liquid_temperature"),
        ("Raccordement tuyauterie", "installation", "pipe_connection"),
    ]
    attrs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for label, group, name in field_map:
        value = _field_value(text, label)
        if not value:
            continue
        key = (name, value)
        if key in seen:
            continue
        seen.add(key)
        number, unit = _split_number_unit(value)
        attrs.append(
            {
                "attribute_group": group,
                "attribute_name": name,
                "attribute_name_raw": label,
                "value_text": value,
                "value_number": number,
                "unit_code": unit,
                "source_excerpt": value[:300],
            }
        )
    return attrs


def _split_number_unit(value: str) -> tuple[float | None, str | None]:
    match = re.search(r"(-?\d[\d\s.,]*)\s*([A-Za-zµ°/%³².\-/]+)?", value)
    if not match:
        return None, None
    number = parse_float(match.group(1))
    unit = clean_str(match.group(2))
    return number, unit


def _attr(
    group: str,
    name: str,
    raw_name: str,
    value_text: Any,
    value_number: float | None = None,
    unit: str | None = None,
) -> dict[str, Any]:
    value = clean_str(value_text)
    return {
        "attribute_group": group,
        "attribute_name": name,
        "attribute_name_raw": raw_name,
        "value_text": value,
        "value_number": value_number,
        "unit_code": unit,
        "source_excerpt": value,
    }


_KNOWN_SUPPLIER_ALIASES: tuple[tuple[str, str], ...] = (
    ("ATLAS COPCO MAROC", "Atlas Copco Maroc"),
    ("GRUPO DE INCENDIOS", "Grupo de Incendios"),
    ("JACOB DELAFON", "Jacob Delafon"),
    ("DAB PUMPS", "DAB Pumps"),
    ("TOTAL PROTECTION", "Total Protection"),
    ("SANITAIRE AMINE", "AR'CHIC / Sanitaire Amine"),
    ("AR'CHIC", "AR'CHIC / Sanitaire Amine"),
    ("CAPITALE CERAMIQUE", "Capitale Céramique"),
    ("CAPITALE CÉRAMIQUE", "Capitale Céramique"),
    ("SOGETHERM", "SOGETHERM"),
    ("AEREM", "AEREM"),
    ("OUEST ISOL & VENTIL", "Ouest Isol & Ventil"),
    ("OUEST ISOL", "Ouest Isol & Ventil"),
    ("FIPROMATE", "Fipromat"),
    ("FIPROMAT", "Fipromat"),
    ("GRUNDFOS", "Grundfos"),
    ("SAMSUNG", "Samsung"),
    ("KOOLAIR", "Koolair"),
    ("VM DISTRIBUTION", "VM Distribution"),
    ("V.M DISTRIBUTION", "VM Distribution"),
    ("CARRIER", "Carrier"),
    ("TRANE", "Trane"),
    ("CIAT", "Ciat"),
    ("ALDES", "Aldes"),
    ("CASALS", "Casals"),
    ("GIWEE", "Giwee"),
    ("SWEGON", "Swegon"),
    ("BAYARD", "Bayard"),
    ("OCAKLAR", "Ocaklar"),
    ("GRUPO", "Grupo"),
    ("TECE", "Tece"),
    ("HANSGROHE", "Hansgrohe"),
    ("SANYCCES", "Sanycces"),
    ("ECOWELL", "Ecowell"),
    ("ROCA", "Roca"),
    ("LG", "LG"),
    ("ATLAS COPCO", "Atlas Copco Maroc"),
)

_SUPPLIER_DOMAIN_ALIASES: tuple[tuple[str, str], ...] = (
    ("vmdistribution.ma", "VM Distribution"),
    ("koolair.com", "Koolair"),
    ("koolair.", "Koolair"),
    ("fipromate.com", "Fipromat"),
    ("fipromat.", "Fipromat"),
    ("ecowell.", "Ecowell"),
    ("atlascopco.", "Atlas Copco Maroc"),
    ("samsung.", "Samsung"),
    ("grundfos.", "Grundfos"),
    ("jacobdelafon.", "Jacob Delafon"),
    ("roca.", "Roca"),
    ("dabpumps.", "DAB Pumps"),
    ("carrier.", "Carrier"),
    ("ciat.", "Ciat"),
    ("aldes.", "Aldes"),
    ("casals.", "Casals"),
    ("grupoincendios.", "Grupo de Incendios"),
    ("totalprotection.", "Total Protection"),
    ("winatec.", "Winatec"),
    ("sogetherm.", "SOGETHERM"),
    ("aerem.", "AEREM"),
    ("lg.com", "LG"),
)

_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_LABEL_RE = re.compile(
    r"\b(?:t[ée]l(?:[ée]phone)?|phone|gsm|mobile|fax)\b\s*[:\-]?\s*"
    r"((?:\+?\d[\d\s()./\-]{6,}\d))",
    re.IGNORECASE,
)
_WEBSITE_RE = re.compile(r"\b(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)

_SUPPLIER_STOPWORDS = {
    "client", "destinataire", "itx", "benguerir", "casa", "green", "town", "p653", "projet",
    "project", "devis", "offre", "prix", "rapport", "selection", "sélection",
    "fiche", "technique", "catalogue", "client", "maroc", "casablanca",
    "rooftop", "clapets", "caissons", "double", "simple", "peau", "cta",
    "total", "montant", "description", "designation", "désignation",
}


def _is_placeholder_supplier(value: Any) -> bool:
    norm = normalize_text(str(value or ""))
    return not norm or norm in {"unknown", "inconnu", "n/a", "na", "none", "null", "-"}


def _is_client_side_value(value: Any) -> bool:
    return is_customer_identity(value)


def _non_client_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if not _is_client_side_value(line)]


def _domain_supplier(value: Any) -> str | None:
    norm = normalize_text(str(value or "")).replace(" ", "")
    if not norm or is_customer_identity(norm):
        return None
    for fragment, supplier in _SUPPLIER_DOMAIN_ALIASES:
        if fragment and fragment in norm:
            return supplier or None
    return None


def _guess_brand(text: str) -> str | None:
    norm = normalize_text(text)
    matches: list[tuple[int, str]] = []
    for alias, canonical in _KNOWN_SUPPLIER_ALIASES:
        alias_norm = normalize_text(alias)
        match = re.search(rf"\b{re.escape(alias_norm)}\b", norm)
        if match:
            matches.append((match.start(), canonical))
    if matches:
        return sorted(matches, key=lambda item: item[0])[0][1]
    return None


def _clean_supplier_candidate(value: Any) -> str | None:
    text = clean_str(value)
    if not text:
        return None
    if _is_client_side_value(text):
        return None
    text = re.sub(r"^[\W_]+|[\W_]+$", "", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(
        r"\b(?:sarl|sa|sas|s\.a\.r\.l|s\.a|ltd|llc|holding|a/s|gmbh|inc|corp|co\.?)\b\.?",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" -_/|,.;:")
    if not text:
        return None

    domain_supplier = _domain_supplier(text)
    if domain_supplier:
        return domain_supplier

    known = _guess_brand(text)
    if known:
        return known

    norm = normalize_text(text)
    if re.match(r"^(date|m|mr|mme|mlle|monsieur|madame|contact|commercial|charge|chargé)\b", norm):
        return None
    tokens = [token for token in norm.split() if token]
    if not tokens or any(token in _SUPPLIER_STOPWORDS for token in tokens):
        return None
    if len(text) > 48 or re.search(r"\d", text):
        return None
    return text.title() if text.isupper() else text


def _supplier_from_labeled_text(text: str) -> str | None:
    text = "\n".join(_non_client_lines(text))
    patterns = (
        r"\b(?:fournisseur|supplier|vendeur|vendor|prestataire|fabricant|manufacturer|marque|soci[ée]t[ée]|societe|company)\s*[:\-]\s*([^\n|;]{2,80})",
        r"\b(?:emetteur|émetteur)\s*[:\-]\s*([^\n|;]{2,80})",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text[:8000], re.IGNORECASE):
            candidate = _clean_supplier_candidate(match.group(1))
            if candidate:
                return candidate

    for line in text[:10000].splitlines():
        line_clean = clean_str(line)
        if not line_clean:
            continue
        match = re.match(
            r"^([A-Z][A-Z0-9&.'’ \-]{2,40})\s+(?:offre|devis|quote|catalogue|rapport)\b",
            line_clean,
            re.IGNORECASE,
        )
        if match:
            candidate = _clean_supplier_candidate(match.group(1))
            if candidate:
                return candidate
    return None


def _supplier_from_filename(file_path: Path) -> str | None:
    title = re.sub(r"[_]+", " ", _display_stem(file_path))
    title = re.sub(r"\s+", " ", title).strip()

    known = _guess_brand(title)
    if known:
        return known

    filename_patterns = (
        r"^new\s+([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ&.'’ \-]{2,35})\b",
        r"-\s*([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ&.'’ \-]{2,35})$",
    )
    norm_title = normalize_text(title)
    for pattern in filename_patterns:
        match = re.search(pattern, norm_title, re.IGNORECASE)
        if not match:
            continue
        candidate = _clean_supplier_candidate(match.group(1))
        if candidate:
            return candidate
    return None


def _supplier_from_domain_text(text: str) -> str | None:
    for token in [*(_EMAIL_RE.findall(text) or []), *(_WEBSITE_RE.findall(text) or [])]:
        supplier = _domain_supplier(token)
        if supplier:
            return supplier
    return None


def _supplier_from_model_codes(text: str) -> str | None:
    norm = normalize_text(text[:12000])
    carrier_codes = (
        r"\b50fc\d+", r"\b48fc\d+", r"\b53q[a-z0-9-]*\b",
        r"\b42q[a-z0-9_-]*\b", r"\b38q[a-z0-9_-]*\b",
    )
    if any(re.search(pattern, norm) for pattern in carrier_codes):
        return "Carrier"
    return None


def _infer_supplier_with_source(file_path: Path, text: str) -> tuple[str | None, str | None]:
    searchable_text = "\n".join(_non_client_lines(text))
    for source, label in ((searchable_text, "known supplier pattern in parsed/OCR text"), (_display_stem(file_path), "known supplier pattern in filename")):
        known = _guess_brand(source)
        if known:
            return known, label

    domain_supplier = _supplier_from_domain_text(searchable_text)
    if domain_supplier:
        return domain_supplier, "supplier inferred from issuer email/website domain"

    labeled = _supplier_from_labeled_text(searchable_text)
    if labeled:
        return labeled, "supplier parsed from issuer/header/footer label"

    filename_supplier = _supplier_from_filename(file_path)
    if filename_supplier:
        return filename_supplier, "supplier inferred from filename"

    model_supplier = _supplier_from_model_codes(f"{_display_stem(file_path)}\n{searchable_text}")
    if model_supplier:
        return model_supplier, "supplier inferred from known model/code pattern"

    return None, None


def _infer_supplier(file_path: Path, text: str) -> str | None:
    supplier, _source = _infer_supplier_with_source(file_path, text)
    return supplier


def _infer_currency_from_text(text: str, default: str = "MAD") -> str:
    norm = normalize_text(text[:8000])
    if re.search(r"\bEUR\b|€|\beuro\b", text, re.IGNORECASE) or "eur " in norm:
        return "EUR"
    if re.search(r"\bMAD\b|\bDH\b|\bDHS\b|\bdirham", text, re.IGNORECASE):
        return "MAD"
    return default


def _infer_flat_doc_type(file_path: Path, text: str, lignes: list[dict[str, Any]], *, is_tech: bool) -> str:
    norm = normalize_text(f"{_display_stem(file_path)} {text[:5000]}")
    has_priced_lines = any(line.get("montant_ht") or line.get("prix_unitaire_ht") for line in lignes)
    if has_priced_lines and any(marker in norm for marker in ("devis", "offre de prix", "total ht", "prix unitaire")):
        return "quote"
    if "catalogue" in norm or "catalog" in norm:
        return "catalog"
    if is_tech:
        if any(marker in norm for marker in ("selection", "sélection", "rapport", "study", "performance")):
            return "study_report"
        return "product_sheet"
    return "quote"


def _extract_supplier_contact_info(
    text: str,
    *,
    supplier: str | None,
    file_path: Path,
) -> dict[str, str | None]:
    lines = [clean_str(line) or "" for line in _non_client_lines(text)]
    lines = [line for line in lines if line]
    info: dict[str, str | None] = {
        "supplier_contact_person": None,
        "supplier_role_title": None,
        "supplier_email": None,
        "supplier_phone": None,
        "supplier_fax": None,
        "supplier_website": None,
        "supplier_contact_note": None,
    }

    for email in _EMAIL_RE.findall("\n".join(lines)):
        if not _is_client_side_value(email):
            info["supplier_email"] = clean_str(email)
            break

    website_text = _EMAIL_RE.sub(" ", "\n".join(lines))
    for site in _WEBSITE_RE.findall(website_text):
        if not _is_client_side_value(site) and "@" not in site:
            info["supplier_website"] = clean_str(site)
            break
    if not info["supplier_website"] and info["supplier_email"]:
        domain = str(info["supplier_email"]).split("@", 1)[-1]
        if domain and not _is_client_side_value(domain):
            info["supplier_website"] = clean_str(domain)

    role_re = re.compile(
        r"\b(conseiller technique(?: de ventes?)?|responsable cellule chiffrage|"
        r"commercial(?:e)?|charg[ée] d'affaires|d[ée]l[ée]gu[ée]|sales|contact)\b",
        re.IGNORECASE,
    )
    contact_patterns = (
        r"\b(?:votre contact|contact|commercial(?:e)?|d[ée]l[ée]gu[ée])\s*[:\-]\s*([^|:\n]{2,80})",
        r"\b(?:envoy[ée] par|from)\s*[:\-]\s*([^|:\n]{2,80})",
    )
    for idx, line in enumerate(lines):
        norm_line = normalize_text(line)
        if info["supplier_fax"] is None and "fax" in norm_line:
            match = _PHONE_LABEL_RE.search(line)
            if match:
                info["supplier_fax"] = clean_str(match.group(1))
        if info["supplier_phone"] is None and any(label in norm_line for label in ("tel", "telephone", "téléphone", "gsm", "mobile", "phone")) and "fax" not in norm_line:
            match = _PHONE_LABEL_RE.search(line)
            if match:
                info["supplier_phone"] = clean_str(match.group(1))
        if info["supplier_role_title"] is None:
            role_match = role_re.search(line)
            if role_match:
                info["supplier_role_title"] = clean_str(role_match.group(1))
        if info["supplier_contact_person"] is None:
            for pattern in contact_patterns:
                match = re.search(pattern, line, re.IGNORECASE)
                if not match:
                    continue
                candidate = re.split(r"\b(?:email|e-mail|mail|tel|t[ée]l|phone|gsm|fax)\b", match.group(1), flags=re.IGNORECASE)[0]
                candidate = clean_str(candidate)
                if candidate and not _is_client_side_value(candidate) and not _EMAIL_RE.search(candidate):
                    info["supplier_contact_person"] = candidate
                    break
        if info["supplier_contact_person"] is None and info["supplier_role_title"] and idx + 1 < len(lines):
            candidate = clean_str(lines[idx + 1])
            if (
                candidate
                and not _is_client_side_value(candidate)
                and not _EMAIL_RE.search(candidate)
                and not re.search(r"\d", candidate)
                and len(candidate) <= 80
            ):
                info["supplier_contact_person"] = candidate

    has_contact = any(info.get(key) for key in ("supplier_contact_person", "supplier_email", "supplier_phone", "supplier_fax"))
    is_unpriced_sheet = _looks_like_product_title(file_path) or _looks_like_technical_sheet(text, file_path) or _looks_like_product_sheet(text)
    if supplier and not has_contact and is_unpriced_sheet:
        info["supplier_contact_person"] = "Not found"
        info["supplier_contact_note"] = "Supplier identified, but no supplier contact block found in parsed text/OCR."
    return info


def _repair_pdf_metadata(
    *,
    file_path: Path,
    text: str,
    devis: dict[str, Any],
    lignes: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fill obvious header/filename facts that an LLM or regex pass missed."""
    haystack = f"{file_path.stem}\n{text[:4000]}\n" + "\n".join(
        str(line.get("designation") or "") for line in lignes[:10]
    )
    brand = _guess_brand("\n".join(_non_client_lines(haystack)))
    inferred_supplier, supplier_source = _infer_supplier_with_source(file_path, text)
    inferred_supplier = inferred_supplier or brand
    if inferred_supplier and not supplier_source:
        supplier_source = "known supplier pattern in parsed/OCR text"
    currency = _infer_currency_from_text(text, str(devis.get("devise") or "MAD"))

    fixed_devis = dict(devis)
    # Business rule: client-side identities must never populate supplier fields.
    detected_client = clean_str(fixed_devis.get("client"))
    if _is_client_side_value(fixed_devis.get("fournisseur")):
        detected_client = detected_client or clean_str(fixed_devis.get("fournisseur"))
        fixed_devis["fournisseur"] = None
    if _is_client_side_value(fixed_devis.get("supplier_name")):
        detected_client = detected_client or clean_str(fixed_devis.get("supplier_name"))
        fixed_devis["supplier_name"] = None
    fixed_devis["client"] = detected_client

    if inferred_supplier and _is_placeholder_supplier(fixed_devis.get("fournisseur")):
        fixed_devis["fournisseur"] = inferred_supplier
    if inferred_supplier and _is_placeholder_supplier(fixed_devis.get("supplier_name")):
        fixed_devis["supplier_name"] = inferred_supplier
    fixed_devis["devise"] = currency
    if inferred_supplier:
        fixed_devis["supplier_detection_note"] = supplier_source or "supplier inferred from known supplier pattern"

    contact_info = _extract_supplier_contact_info(text, supplier=inferred_supplier, file_path=file_path)
    for key, value in contact_info.items():
        if value and not fixed_devis.get(key):
            fixed_devis[key] = value

    if not clean_str(fixed_devis.get("reference")):
        fixed_devis["reference"] = _extract_reference(text, file_path) or _display_stem(file_path)
    if not clean_str(fixed_devis.get("date_devis")):
        fixed_devis["date_devis"] = _extract_date(text)

    fixed_lines: list[dict[str, Any]] = []
    for line in lignes:
        fixed = dict(line)
        if brand and not clean_str(fixed.get("marque")):
            fixed["marque"] = brand
        if not clean_str(fixed.get("numero_ligne")):
            fixed["numero_ligne"] = fixed_devis.get("reference")
        unit = clean_str(fixed.get("unite") or fixed.get("unit"))
        if unit and unit.upper() in {"EUR", "MAD", "DH", "DHS", "€"}:
            fixed["devise"] = "EUR" if unit.upper() in {"EUR", "€"} else "MAD"
            fixed["unite"] = "U"
        elif not unit:
            fixed["unite"] = "U" if _looks_like_product_sheet(text) else fixed.get("unite")
        if not fixed.get("devise"):
            fixed["devise"] = currency
        fixed_lines.append(fixed)

    return fixed_devis, fixed_lines


def _dedupe_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for line in lines:
        key = (
            str(line.get("numero_ligne") or ""),
            normalize_text(str(line.get("designation") or ""))[:120],
            str(line.get("montant_ht") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique


def _extract_inline_attributes(description: str) -> list[dict[str, Any]]:
    attrs: list[dict[str, Any]] = []
    for label, name, unit_pattern, unit in [
        ("Puissance", "power", r"kW", "kW"),
        ("Débit", "flow_rate", r"m\s*[³3]\s*/?\s*h", "m3/h"),
        ("Pression", "pressure", r"Pa", "Pa"),
        ("Température", "temperature", r"(?:°\s*C|º\s*C|o\s*C\b|deg\s*C|degr[ée]s?\s*C)", "°C"),
    ]:
        for match in re.finditer(rf"([0-9][0-9\s.,]*)\s*(?:{unit_pattern})", description, re.IGNORECASE):
            attr = _attr("technical", name, label, match.group(1), parse_float(match.group(1)), unit)
            attr["raw_match"] = match.group(0)
            attrs.append(attr)
    for match in re.finditer(r"\b(?:EI|CF)\s*\d{2,3}\s*S?\b", description, re.IGNORECASE):
        attr = _attr("technical", "fire_rating", "Classement feu", match.group(0).replace(" ", "").upper(), None, None)
        attr["raw_match"] = match.group(0)
        attrs.append(attr)
    dim_match = re.search(r"(\d{2,5})\s*x\s*(\d{2,5})(?:\s*x\s*(\d{2,5}))?", description, re.IGNORECASE)
    if dim_match:
        attrs.append(_attr("logistics", "dimensions", "Dimensions", dim_match.group(0), None, "mm"))
    return attrs





def _extract_technical_sheet_line(file_path: Path, text: str) -> dict[str, Any] | None:
    if not _looks_like_technical_sheet(text, file_path):
        return None
    title = _technical_title(file_path, text)
    attrs = _extract_technical_attributes(text)
    brand = _guess_brand(f"{title} {text[:3000]}")
    return {
        "numero_ligne": _extract_reference(text, file_path),
        "chapitre": "Fiche technique / étude",
        "sous_chapitre": None,
        "designation": title,
        "marque": brand,
        "unite": "U",
        "quantite": 1.0,
        "prix_unitaire_ht": None,
        "montant_ht": None,
        "attributes": attrs,
    }


def _technical_title(file_path: Path, text: str) -> str:
    title = re.sub(r"[_\-]+", " ", _display_stem(file_path)).strip()
    for pattern in (
        r"^\s*([A-Z][A-Z0-9 /\-]{4,80})\s*$",
        r"Technique\s*:\s*(.+)$",
        r"Nom du projet\s*\n(.+)$",
    ):
        match = re.search(pattern, text[:2000], re.IGNORECASE | re.MULTILINE)
        if match:
            value = clean_str(match.group(1))
            if value and len(value) >= 4 and "page" not in normalize_text(value):
                return title if len(title) > len(value) else value[:160]
    return title


def _extract_technical_attributes(text: str) -> list[dict[str, Any]]:
    attrs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(group: str, name: str, raw: str, value: Any, number: float | None = None, unit: str | None = None) -> None:
        value_clean = clean_str(value)
        if not value_clean:
            return
        key = (name, value_clean)
        if key in seen:
            return
        seen.add(key)
        attrs.append(_attr(group, name, raw, value_clean, number, unit))

    label_patterns = [
        ("technical", "flow_rate", "Débit", r"D.bit\s*:\s*([0-9][0-9\s.,]*)\s*(m[³3\?/]*h)"),
        ("technical", "pressure", "Pression", r"Pression(?: disponible)?[^:\n]*:\s*([0-9][0-9\s.,]*)\s*(Pa|bar)?"),
        ("electrical", "power", "Puissance", r"Puissance(?: min|max)?[^:\n]*:\s*([0-9][0-9\s.,]*)\s*(W|kW)?"),
        ("electrical", "voltage", "Tension", r"Tensions?\s*(?:Standard)?\s*:?\s*([0-9/]+V(?:\s*[0-9]+Hz)?)"),
        ("logistics", "length", "Longueur", r"Longueur\s*:\s*([0-9][0-9\s.,]*)\s*(mm|m)?"),
        ("logistics", "width", "Largeur", r"Largeur\s*:\s*([0-9][0-9\s.,]*)\s*(mm|m)?"),
        ("logistics", "height", "Hauteur", r"Hauteur\s*:\s*([0-9][0-9\s.,]*)\s*(mm|m)?"),
        ("logistics", "weight", "Poids", r"Poids\s*([0-9][0-9\s.,]*)\s*(kg)"),
        ("technical", "fire_rating", "Classement au feu", r"(EI\s*\d{2,3}\s*\([^)]+\)\s*S\s*-\s*\([^)]+\))"),
        ("installation", "usage", "Utilisation", r"Utilisation\s+(.{20,260})"),
    ]
    for group, name, raw, pattern in label_patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            value = match.group(1)
            unit = match.group(2) if len(match.groups()) >= 2 else None
            add(group, name, raw, value, parse_float(value), clean_str(unit))

    study = re.search(
        r"QminRT.*?QmaxRT.*?Puissance min.*?Puissance max.*?\n\s*"
        r"([0-9][0-9\s.,]*)\s+([0-9][0-9\s.,]*)\s+([0-9][0-9\s.,]*)\s+"
        r"([0-9][0-9\s.,]*)\s+([0-9][0-9\s.,]*)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if study:
        add("technical", "qmin_rt", "QminRT", study.group(1), parse_float(study.group(1)), "m3/h")
        add("technical", "qmax_rt", "QmaxRT", study.group(2), parse_float(study.group(2)), "m3/h")
        add("electrical", "power_min", "Puissance min", study.group(3), parse_float(study.group(3)), "W")
        add("electrical", "power_max", "Puissance max", study.group(4), parse_float(study.group(4)), "W")
        add("electrical", "power_thc", "Puissance WThC", study.group(5), parse_float(study.group(5)), "WThC")

    pressure = re.search(
        r"Pression min.*?Pression max.*?Taux de fuite.*?\n\s*"
        r"([0-9][0-9\s.,]*)\s+([0-9][0-9\s.,]*)\s+([0-9][0-9\s.,]*)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if pressure:
        add("technical", "pressure_min", "Pression min", pressure.group(1), parse_float(pressure.group(1)), "Pa")
        add("technical", "pressure_max", "Pression max", pressure.group(2), parse_float(pressure.group(2)), "Pa")
        add("technical", "leak_rate", "Taux de fuite", pressure.group(3), parse_float(pressure.group(3)), "%")

    technique = re.search(r"Technique\s*:\s*([^\n]+)", text, re.IGNORECASE)
    if technique:
        add("technical", "technique", "Technique", technique.group(1))
    return attrs[:80]


def _looks_like_quote(text: str, file_path: Path) -> bool:
    norm = normalize_text(f"{_display_stem(file_path)}\n{text[:5000]}")
    if (
        any(_looks_like_quote_table_header(normalize_text(line)) for line in text[:5000].splitlines())
        or "pos.n" in norm
        or "pu / eur total / eur" in norm
        or "p u net montant ht" in norm
        or "p.u (ht)" in norm
    ):
        return True
    quote_markers = (
        "devis", "offre de prix", "total ht", "montant ht",
        "prix unitaire", "pu ht", "p.u.h.t", "p.t.h.t",
        "liste de produits", "quantite", "qté", "qte",
    )
    technical_markers = (
        "courbe de performance", "fiche technique", "data booklet",
        "technical data", "installation", "dimensions", "performance curve",
    )
    score = sum(1 for marker in quote_markers if marker in norm)
    penalty = sum(1 for marker in technical_markers if marker in norm)
    return score >= 2 and score > penalty


def _extract_devise_pdf_local(file_path: Path, pages: list[str]) -> dict[str, Any]:
    text = "\n".join(pages)
    title = re.sub(r"[_\-]+", " ", _display_stem(file_path)).strip()
    quote_like = _looks_like_quote(text, file_path)
    table_lines = _extract_structured_quote_table_lines(text)
    is_tech_doc = not quote_like and not table_lines and (
        _looks_like_technical_sheet(text, file_path)
        or _looks_like_product_sheet(text)
        or _looks_like_product_title(file_path)
    )
    product_sheet_line = None if quote_like or table_lines else _extract_product_sheet_line(file_path, text)
    if product_sheet_line:
        lines = [product_sheet_line]
    elif len(table_lines) >= 5:
        lines = table_lines
    elif is_tech_doc:
        lines = _extract_ventilation_selection_lines(text)
        if not lines:
            lines = _extract_cta_selection_lines(text)
        if not lines:
            technical_line = _extract_technical_sheet_line(file_path, text)
            lines = [technical_line] if technical_line else []
    else:
        lines = _extract_special_quote_lines(text)
        if table_lines and len(table_lines) > len(lines):
            lines = table_lines
        if len(lines) < 5 and _looks_like_quote(text, file_path):
            local_lines = _extract_local_lines(text)
            if len(local_lines) > len(lines):
                lines = local_lines
        if not lines:
            technical_line = _extract_technical_sheet_line(file_path, text)
            lines = [technical_line] if technical_line else []

    if not lines:
        excerpt = re.sub(r"\s+", " ", text).strip()[:700]
        chapter = "Fiche technique / étude" if is_tech_doc else "Document PDF importé"
        lines.append(
            {
                "numero_ligne": None,
                "chapitre": chapter,
                "sous_chapitre": None,
                "designation": title,
                "marque": _guess_brand(f"{title} {text[:2000]}"),
                "unite": "U" if is_tech_doc else None,
                "quantite": 1.0 if is_tech_doc else None,
                "prix_unitaire_ht": None,
                "montant_ht": None,
                "attributes": _extract_technical_attributes(text) if is_tech_doc else [],
            }
        )
    else:
        excerpt = None

    total = _extract_total(text, "total") or _extract_total(text, "montant")
    computed_total = sum(lg["montant_ht"] for lg in lines if lg.get("montant_ht")) or None
    if is_tech_doc and not computed_total:
        total = None
    if computed_total and (total is None or total <= 0 or total < computed_total * 0.5 or total > computed_total * 1.5):
        total = computed_total

    devis_meta = {
        "reference": _extract_reference(text, file_path),
        "intitule": title,
        "client": None,
        "date_devis": _extract_date(text),
        "montant_ht": round(total, 2) if total else None,
        "montant_ttc": _extract_total(text, "ttc"),
        "statut": "archivé",
        "lot": None,
        "localisation": None,
        "notes": excerpt,
    }
    return {"devis": devis_meta, "lignes": lines}


def _empty_pdf_result(file_path: Path) -> dict[str, Any]:
    title = re.sub(r"[_\-]+", " ", _display_stem(file_path)).strip()
    return {
        "needs_ocr": True,
        "devis": {
            "reference": _extract_reference("", file_path),
            "intitule": title,
        "client": None,
            "date_devis": None,
            "montant_ht": None,
            "montant_ttc": None,
            "statut": "archivé",
            "lot": None,
            "localisation": None,
            "notes": "PDF sans texte extractible: OCR nécessaire.",
        },
        "lignes": [
            {
                "numero_ligne": None,
                "chapitre": "OCR nécessaire",
                "sous_chapitre": None,
                "designation": title,
                "marque": _guess_brand(title),
                "unite": None,
                "quantite": None,
                "prix_unitaire_ht": None,
                "montant_ht": None,
                "attributes": [
                    _attr("ingestion", "ocr_needed", "OCR", "true"),
                ],
            }
        ],
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_devise_pdf(
    file_path: Path,
    api_key: str | None = None,
    model: str = "gemini-2.5-flash",
    groq_api_key: str | None = None,
    groq_model: str = "llama-3.1-8b-instant",
) -> dict[str, Any]:
    """Extract devis header + all line items from a PDF using Groq or Gemini.

    Returns:
        {
          "devis": { reference, intitule, client, ... },
          "lignes": [ { designation, unite, quantite, pu_ht, montant_ht, ... } ]
        }
    """
    warnings = []
    confidence = 1.0

    pages, ocr_meta = _extract_pages_with_ocr(file_path)
    pdf_context = _build_pdf_context(file_path)
    is_tech = False
    if not pages:
        result = _empty_pdf_result(file_path)
        result.update(ocr_meta)
        extraction_method = "empty"
        devis = result["devis"]
        lignes = result["lignes"]
    else:
        chunks = _build_chunks(pages, max_chars=12_000)
        if pdf_context and chunks:
            chunks[0] = (
                "Métadonnées, nom de fichier, en-têtes et pieds de page:\n"
                f"{pdf_context}\n\nContenu principal:\n{chunks[0]}"
            )
        print(f"DEBUG: Pages: {len(pages)}, Chunks: {len(chunks)}", flush=True)
        full_page_text = "\n".join(pages)
        quote_like = _looks_like_quote(full_page_text, file_path) or bool(
            _extract_structured_quote_table_lines(full_page_text, max_lines=1)
        )
        is_tech = not quote_like and (
            _looks_like_technical_sheet(full_page_text, file_path)
            or _looks_like_product_sheet(full_page_text)
            or _looks_like_product_title(file_path)
        )
        print(f"DEBUG: is_tech: {is_tech}", flush=True)
        
        # Prefer configured remote providers, then fallback to local Ollama.
        has_api = groq_api_key or api_key or settings.llm_provider == "ollama"
        if has_api:
            extraction_method = "groq" if groq_api_key else ("gemini" if api_key else "ollama")
        else:
            # Fallback to local if no API key
            local_res = _extract_devise_pdf_local(file_path, pages)
            print(f"DEBUG: Local extraction lines: {len(local_res.get('lignes', []))}", flush=True)
            result = local_res
            result.update(ocr_meta)
            extraction_method = "local" if result.get("lignes") else "empty"
            devis = result["devis"]
            lignes = result["lignes"]
            print(f"DEBUG: Using local fallback: {extraction_method}", flush=True)

        if extraction_method in ("groq", "gemini", "ollama"):
            print(f"DEBUG: Starting {extraction_method.upper()} extraction for {file_path.name}", flush=True)
            devis_meta: dict[str, Any] = {
                "reference": None, "intitule": re.sub(r"[_\-]+", " ", file_path.stem).strip(),
                "fournisseur": None, "client": None, "date_devis": None, "montant_ht": None,
                "montant_ttc": None, "statut": "archivé", "lot": None,
                "localisation": None, "notes": None,
            }

            all_lignes: list[dict[str, Any]] = []
            groq_available = bool(groq_api_key and settings.llm_provider != "ollama")
            gemini_available = bool(api_key and settings.llm_provider not in {"ollama", "groq"})
            ollama_available = bool(settings.llm_provider == "ollama" or not (groq_available or gemini_available))
            local_fallback_triggered = False

            for idx, chunk in enumerate(chunks):
                try:
                    if is_tech:
                        prompt = _DEVIS_FULL_PROMPT.format(text=chunk) if idx == 0 else _LIGNES_ONLY_PROMPT.format(text=chunk)
                        if idx == 0:
                            prompt = "CECI EST UNE FICHE TECHNIQUE. APPLIQUE LA REGLE 'UNE SEULE LIGNE'. IGNORE TOUS LES TABLEAUX DE PERFORMANCE.\n\n" + prompt
                    else:
                        prompt = _DEVIS_FULL_PROMPT.format(text=chunk) if idx == 0 else _LIGNES_ONLY_PROMPT.format(text=chunk)

                    raw: str | None = None
                    if groq_available and groq_api_key:
                        try:
                            print(f"DEBUG: Calling Groq for chunk {idx} (length {len(chunk)})", flush=True)
                            raw = _call_groq(groq_api_key, prompt, groq_model)
                            extraction_method = "groq"
                        except Exception as groq_err:
                            print(f"DEBUG: Groq chunk {idx} failed: {groq_err}", flush=True)
                            if _is_provider_unavailable(groq_err):
                                groq_available = False
                                warnings.append(f"Groq disabled: {groq_err}")

                    if raw is None and gemini_available and api_key:
                        try:
                            print(f"DEBUG: Calling Gemini for chunk {idx} (length {len(chunk)})", flush=True)
                            raw = _call_gemini(api_key, prompt, model)
                            extraction_method = "gemini"
                        except Exception as gemini_err:
                            print(f"DEBUG: Gemini chunk {idx} failed: {gemini_err}", flush=True)
                            if _is_provider_unavailable(gemini_err):
                                gemini_available = False
                                warnings.append(f"Gemini disabled: {gemini_err}")

                    if raw is None and ollama_available:
                        try:
                            print(f"DEBUG: Calling Ollama for chunk {idx} (length {len(chunk)})", flush=True)
                            raw = _call_local_llm(prompt, max_tokens=1024 if is_tech else 4096)
                            extraction_method = "ollama"
                        except Exception as ollama_err:
                            print(f"DEBUG: Ollama chunk {idx} failed: {ollama_err}", flush=True)
                            ollama_available = False
                            warnings.append(f"Ollama disabled: {ollama_err}")

                    if raw is None and not groq_available and not gemini_available and not ollama_available:
                        print("DEBUG: No LLM provider available, switching to local extraction", flush=True)
                        local_res = _extract_devise_pdf_local(file_path, pages)
                        result = local_res
                        result.update(ocr_meta)
                        extraction_method = "local" if result.get("lignes") else "empty"
                        devis = result["devis"]
                        lignes = result["lignes"]
                        local_fallback_triggered = True
                        break

                    if raw is None:
                        raise RuntimeError("Aucun provider LLM disponible pour ce chunk")
                    
                    print(f"DEBUG: {extraction_method.upper()} raw response length: {len(raw)}", flush=True)
                    parsed = _parse_json(raw)
                    print(f"DEBUG: Parsed {len(parsed.get('lignes', []))} lines from chunk {idx}", flush=True)
                except Exception as exc:
                    print(f"DEBUG: {extraction_method.upper()} chunk {idx} failed: {exc}", flush=True)
                    warnings.append(f"Chunk {idx} ignoré: {exc}")
                    continue

                if is_tech:
                    # For technical sheets, one chunk is enough to get the product + specs
                    print("DEBUG: Tech sheet detected, stopping after chunk 0", flush=True)
                    # We still need to process the parsed result before breaking
                    if "devis" in parsed and isinstance(parsed["devis"], dict):
                        raw_d = parsed["devis"]
                        for field in devis_meta:
                            if raw_d.get(field) is not None:
                                devis_meta[field] = raw_d[field]
                    for rl in parsed.get("lignes") or []:
                        if isinstance(rl, dict) and rl.get("designation"):
                            normalized = _validated_line(
                                _normalize_ligne(rl),
                                source_file=file_path.name,
                                is_technical=True,
                            )
                            if normalized:
                                all_lignes.append(normalized)
                    break

                if idx == 0 and "devis" in parsed and isinstance(parsed["devis"], dict):
                    raw_d = parsed["devis"]
                    for field in devis_meta:
                        if raw_d.get(field) is not None:
                            devis_meta[field] = raw_d[field]

                for rl in parsed.get("lignes") or []:
                    if isinstance(rl, dict) and rl.get("designation"):
                        normalized = _validated_line(
                            _normalize_ligne(rl),
                            source_file=file_path.name,
                            is_technical=is_tech,
                        )
                        if normalized:
                            all_lignes.append(normalized)

            if local_fallback_triggered:
                pass
            else:
                local_quote_lines = _extract_structured_quote_table_lines(full_page_text)
                if len(local_quote_lines) > len(all_lignes):
                    warnings.append(
                        f"Local quote table parser kept {len(local_quote_lines)} rows; "
                        f"LLM returned {len(all_lignes)}."
                    )
                    all_lignes = local_quote_lines
                if is_tech and not all_lignes:
                    local_res = _extract_devise_pdf_local(file_path, pages)
                    all_lignes = local_res.get("lignes") or []
                    for field, value in (local_res.get("devis") or {}).items():
                        if devis_meta.get(field) is None and value is not None:
                            devis_meta[field] = value
                # Recalculate total if missing
                if devis_meta.get("montant_ht") is None:
                    total = sum(lg["montant_ht"] for lg in all_lignes if lg.get("montant_ht"))
                    if total:
                        devis_meta["montant_ht"] = round(total, 2)

                devis = devis_meta
                lignes = all_lignes

    full_text = "\n".join(part for part in [pdf_context, *pages] if part)
    devis, lignes = _repair_pdf_metadata(
        file_path=file_path,
        text=full_text,
        devis=devis,
        lignes=lignes,
    )

    # Confidence: penalize for missing critical fields
    critical_fields = ["reference", "intitule", "client", "date_devis", "montant_ht"]
    missing = [f for f in critical_fields if not devis.get(f)]
    if missing:
        confidence -= 0.2 * len(missing)
        warnings.append(f"Missing fields: {', '.join(missing)}")

    # Add parse_warnings and confidence_score
    devis["parse_warnings"] = "; ".join(warnings)
    devis["confidence_score"] = max(0.0, round(confidence, 2))
    devis["extraction_method"] = extraction_method

    # Build flat schema for each line
    file_name = str(file_path.name)
    doc_type = _infer_flat_doc_type(file_path, full_text, lignes, is_tech=is_tech)
    doc_ref = devis.get("reference")
    doc_total_ht = devis.get("montant_ht")
    currency = devis.get("devise") or "MAD"
    date_document = devis.get("date_devis")
    validity_date = devis.get("validity_date")
    projet = devis.get("intitule")
    fournisseur = devis.get("fournisseur") or devis.get("supplier_name") or "Unknown"
    client = devis.get("client")
    supplier_contact_person = devis.get("supplier_contact_person")
    supplier_role_title = devis.get("supplier_role_title")
    supplier_email = devis.get("supplier_email")
    supplier_phone = devis.get("supplier_phone")
    supplier_fax = devis.get("supplier_fax")
    supplier_website = devis.get("supplier_website")
    supplier_detection_note = devis.get("supplier_detection_note")
    supplier_contact_note = devis.get("supplier_contact_note")
    confidence_score = devis.get("confidence_score")
    parse_warnings = devis.get("parse_warnings")
    tva_pct = devis.get("tva_pct")
    total_ttc = devis.get("montant_ttc")

    # Compose flat lines
    flat_lines = []
    for idx, lg in enumerate(lignes, 1):
        specs = lg.get("attributes") or []
        specs_dict = {a.get("attribute_name"): a.get("value_number") or a.get("value_text") for a in specs if a.get("attribute_name")}
        flat_lines.append({
            "file": file_name,
            "doc_type": doc_type,
            "date_document": date_document,
            "validity_date": validity_date,
            "projet": projet,
            "fournisseur": fournisseur,
            "client": client,
            "supplier_contact_person": supplier_contact_person,
            "supplier_role_title": supplier_role_title,
            "supplier_email": supplier_email,
            "supplier_phone": supplier_phone,
            "supplier_fax": supplier_fax,
            "supplier_website": supplier_website,
            "supplier_detection_note": supplier_detection_note,
            "supplier_contact_note": supplier_contact_note,
            "doc_ref": doc_ref,
            "line_number": idx,
            "ref_fournisseur": lg.get("numero_ligne"),
            "designation": lg.get("designation"),
            "brand": lg.get("marque"),
            "category": lg.get("chapitre"),
            "quantite": lg.get("quantite") or lg.get("qty"),
            "unite": lg.get("unite") or lg.get("unit"),
            "prix_unitaire_ht": lg.get("prix_unitaire_ht") or lg.get("pu_ht"),
            "montant_ht": lg.get("montant_ht") or lg.get("total_ht"),
            "discount_pct": lg.get("remise_pct") or lg.get("discount_pct"),
            "vat_rate": lg.get("vat_rate") or lg.get("tva_pct") or tva_pct,
            "total_ttc": lg.get("montant_ttc") or total_ttc,
            "currency": lg.get("devise") or lg.get("currency") or currency,
            "specs": {
                "power_kw": specs_dict.get("power") or specs_dict.get("power_kw"),
                "dimensions_mm": specs_dict.get("dimensions") or specs_dict.get("dimensions_mm"),
                "flow_rate_m3h": specs_dict.get("flow_rate") or specs_dict.get("flow_rate_m3h"),
                "pressure_pa": specs_dict.get("pressure") or specs_dict.get("pressure_pa"),
            },
            "attributes": specs,
            "doc_total_ht": doc_total_ht,
            "confidence_score": confidence_score,
            "parse_warnings": parse_warnings,
        })

    # Compose flat document
    flat_doc = {
        "file": file_name,
        "doc_type": doc_type,
        "date_document": date_document,
        "validity_date": validity_date,
        "projet": projet,
        "fournisseur": fournisseur,
        "client": client,
        "supplier_contact_person": supplier_contact_person,
        "supplier_role_title": supplier_role_title,
        "supplier_email": supplier_email,
        "supplier_phone": supplier_phone,
        "supplier_fax": supplier_fax,
        "supplier_website": supplier_website,
        "supplier_detection_note": supplier_detection_note,
        "supplier_contact_note": supplier_contact_note,
        "doc_ref": doc_ref,
        "doc_total_ht": doc_total_ht,
        "currency": currency,
        "confidence_score": confidence_score,
        "parse_warnings": parse_warnings,
    }
    flat_doc["raw_text_excerpt"] = "\n".join(
        part
        for part in (
            f"Filename: {_display_stem(file_path)}",
            pdf_context,
            full_text[:12000],
            full_text[-4000:],
        )
        if clean_str(part)
    )
    # Narrative requirements need the complete native-text page sequence,
    # not only the short quote-oriented excerpt above. Keep this bounded and
    # scoped to dossier narrative documents so large quote payloads do not
    # grow, while preserving page evidence for RC/CPS/CCTP/CCAP review.
    if str(doc_type or "").lower() in {"rc", "cps", "cctp", "ccap"}:
        narrative_text = "\n".join(
            f"[Page {page_no}]\n{page_text}"
            for page_no, page_text in enumerate(pages, start=1)
            if clean_str(page_text)
        )
        flat_doc["narrative_text"] = narrative_text[:100_000]
    result = {"devis": flat_doc, "lignes": flat_lines}
    result.update(ocr_meta)
    return result
