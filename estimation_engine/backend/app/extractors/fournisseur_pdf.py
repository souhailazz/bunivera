"""Extract fournisseur + product catalogue from PDF files using Gemini.

Strategy:
  1. Extract raw text from each page (multi-engine cascade).
  2. Build chunks of ≤ 12 000 chars.
  3. For the FIRST chunk: extract fournisseur contact info + first products.
  4. For subsequent chunks: extract products only.
  5. Merge all results.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .normalizer import clean_str, detect_category, normalize_text, normalize_unit, parse_float
from .ocr_router import complex_mixed_pages, route_pages
from ..config import settings
from ..ai.providers import build_structured_service


# ---------------------------------------------------------------------------
# PDF text extraction  (mirrors the cascade in pdf_enrichment.py)
# ---------------------------------------------------------------------------

def _extract_text_pages(pdf_path: Path) -> list[str]:
    texts: list[str] = []

    # 1. PyMuPDF
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(str(pdf_path)) as doc:
            texts = [page.get_text("text", sort=True) or "" for page in doc]
        if sum(len(t.strip()) for t in texts) > 100:
            return texts
    except Exception:
        pass

    # 2. pypdf
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path), strict=False)
        texts = []
        for page in reader.pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:
                texts.append("")
        if sum(len(t.strip()) for t in texts) > 100:
            return texts
    except Exception:
        pass

    # 3. pdfplumber
    try:
        import pdfplumber
        with pdfplumber.open(str(pdf_path)) as pdf:
            texts = []
            for page in pdf.pages:
                try:
                    texts.append(page.extract_text() or "")
                except Exception:
                    texts.append("")
        return texts
    except Exception:
        pass

    return []


def _extract_text_pages_with_optional_ocr(pdf_path: Path) -> tuple[list[str], dict[str, Any]]:
    pages = _extract_text_pages(pdf_path)
    if not settings.ocr_page_router_enabled or not pages:
        return pages, {"ocr_used": False, "ocr_attempted": False, "review_required": False}

    def surya_page(path: Path, page: int) -> str:
        from .local_ocr import ocr_page
        return ocr_page(path, page)

    def ocria_page(path: Path, page: int) -> str:
        from .local_ocr import ocria_page as run_ocria_page
        return run_ocria_page(path, page)

    return route_pages(
        pdf_path, pages,
        min_native_chars=settings.ocr_min_native_chars,
        min_ocr_chars=settings.ocr_min_result_chars,
        ocria_enabled=settings.ocr_enabled and settings.ocria_enabled,
        ocria_page=ocria_page if settings.ocr_enabled and settings.ocria_enabled else None,
        surya_page=surya_page if settings.ocr_enabled else None,
        high_risk_pages=complex_mixed_pages(pdf_path, pages),
    )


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
    """Extract document properties (Title, Subject, Keywords, Author, Creator).

    These fields frequently contain the supplier reference / catalog code and
    are completely separate from the page body text — which is why the ref
    was never found when we only sent body text to Gemini.
    """
    lines: list[str] = []

    # PyMuPDF: richest metadata source
    try:
        import fitz
        with fitz.open(str(pdf_path)) as doc:
            meta = doc.metadata or {}
            for key in ("title", "subject", "keywords", "author", "creator", "producer"):
                val = (meta.get(key) or "").strip()
                if val:
                    lines.append(f"{key.capitalize()}: {val}")
    except Exception:
        pass

    # pypdf fallback
    if not lines:
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(pdf_path), strict=False)
            info = reader.metadata or {}
            for key in ("/Title", "/Subject", "/Keywords", "/Author", "/Creator"):
                val = str(info.get(key) or "").strip()
                if val:
                    lines.append(f"{key.lstrip('/')}: {val}")
        except Exception:
            pass

    return "\n".join(lines)


def _extract_headers_footers(pdf_path: Path, n_lines: int = 4) -> str:
    """Extract the top-N and bottom-N text lines from each page using fitz blocks.

    Supplier reference numbers, catalog codes, and company identifiers are
    very frequently placed in page headers or footers and would otherwise be
    diluted inside the 12 000-char body chunk sent to Gemini.
    """
    snippets: list[str] = []
    try:
        import fitz
        with fitz.open(str(pdf_path)) as doc:
            for page_num, page in enumerate(doc):
                blocks = page.get_text("blocks", sort=True)  # sorted top->bottom
                # Each block: (x0, y0, x1, y1, text, block_no, block_type)
                text_blocks = [
                    b[4].strip() for b in blocks
                    if b[6] == 0 and b[4].strip()  # type 0 = text
                ]
                if not text_blocks:
                    continue
                all_lines = []
                for blk in text_blocks:
                    all_lines.extend(ln.strip() for ln in blk.splitlines() if ln.strip())
                header_lines = all_lines[:n_lines]
                footer_lines = all_lines[-n_lines:] if len(all_lines) > n_lines else []
                combined = header_lines + (footer_lines if footer_lines != header_lines else [])
                if combined:
                    snippets.append(f"[Page {page_num + 1}] " + " | ".join(combined))
    except Exception:
        pass
    return "\n".join(snippets)




_FOURNISSEUR_PROMPT = """\
Tu es expert en catalogues fournisseurs BTP français.
Analyse le texte ci-dessous extrait d'un PDF catalogue. Le texte inclut:
- Les métadonnées du document (Title, Subject, Keywords, Author, Creator)
- Les en-têtes et pieds de page de chaque page (lignes [Page N])
- Le contenu principal du document

Retourne UNIQUEMENT un objet JSON valide, sans aucun texte autour, avec cette structure exacte:
{{
  "fournisseur": {{
    "nom": "...",
    "ref_fournisseur": null,
    "siret": null,
    "adresse": null,
    "ville": null,
    "code_postal": null,
    "telephone": null,
    "email": null,
    "site_web": null,
    "domaines": []
  }},
  "produits": [
    {{
      "reference": null,
      "designation": "...",
      "marque": null,
      "categorie": null,
      "unite": null,
      "prix_unitaire_ht": null,
      "specifications": {{}}
    }}
  ]
}}

Règles pour ref_fournisseur:
- C'est le code ou numéro de référence propre au fournisseur (pas la référence produit).
- Cherche dans les métadonnées (Title, Subject, Keywords), les en-têtes/pieds de page, et la première page.
- Exemples de formes possibles: "REF: FOUR-2024", "N° Fournisseur: 12345", "Code fournisseur: CF-001",
  "Réf. catalogue: CAT-2024", "Vendor ID: V-789", un code alphanumérique court en haut/bas de page,
  ou une référence mentionnée après les mots "référence", "réf.", "code", "n°", "identifiant".
- Si aucune référence fournisseur explicite n'est trouvée, mettre null.

Règles pour les produits:
- Extrais chaque ligne de produit visible avec sa référence catalogue (code article du fournisseur).
- prix_unitaire_ht doit être un nombre décimal ou null.
- specifications doit être un objet JSON avec les caractéristiques techniques (puissance, débit, etc.).

Texte à analyser:
{text}
"""

_PRODUITS_ONLY_PROMPT = """\
Tu es expert en catalogues fournisseurs BTP français.
Extrais tous les produits visibles dans le texte ci-dessous.

Retourne UNIQUEMENT un objet JSON valide:
{{
  "produits": [
    {{
      "reference": null,
      "designation": "...",
      "marque": null,
      "categorie": null,
      "unite": null,
      "prix_unitaire_ht": null,
      "specifications": {{}}
    }}
  ]
}}

Règles:
- reference est le code article / référence catalogue du fournisseur pour ce produit.
- prix_unitaire_ht doit être un nombre décimal ou null.
- specifications contient les caractéristiques techniques (puissance kW, débit m³/h, pression Pa, dimensions, etc.).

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
# Gemini API call (fallback)
# ---------------------------------------------------------------------------

def _call_gemini(api_key: str, prompt: str, model: str) -> str:
    import time
    import urllib.error
    import urllib.request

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
                    raise RuntimeError("Aucune réponse renvoyée par Gemini.")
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


def _parse_json_response(raw: str) -> dict[str, Any]:
    text = raw.strip()
    # Strip markdown fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("JSON non-objet reçu de Gemini.")
    return parsed


def _normalize_produit(raw: dict[str, Any]) -> dict[str, Any]:
    designation = clean_str(raw.get("designation")) or "—"
    categorie = clean_str(raw.get("categorie")) or detect_category(designation)
    specs = raw.get("specifications")
    if not isinstance(specs, dict):
        specs = {}
    return {
        "reference": clean_str(raw.get("reference")),
        "designation": designation,
        "marque": clean_str(raw.get("marque")),
        "categorie": categorie,
        "unite": normalize_unit(clean_str(raw.get("unite"))),
        "prix_unitaire_ht": _coerce_float(raw.get("prix_unitaire_ht")),
        "specifications": specs if specs else None,
    }


_SPURIOUS_DESIGNATION_MARKERS = (
    "ref designation brand unit qty pu ht total ht specs",
    "description m³/h pa qté p.u. net montant ht",
    "description",
    "designation",
    "désignation",
    "brand",
    "unit",
    "qty",
    "qté",
    "pu ht",
    "p.u. ht",
    "total ht",
    "montant ht",
    "specs",
    "temperature",
    "pressure",
    "immeuble",
    "etage",
    "étage",
    "casablanca",
    "taxe professionnelle",
    "cnss",
    "commercial",
    "adresse",
    "telephone",
    "téléphone",
    "email",
    "site web",
)


def _looks_like_spurious_product(raw: dict[str, Any]) -> bool:
    designation = clean_str(raw.get("designation"))
    if not designation:
        return True

    norm = re.sub(r"\s+", " ", designation).strip().lower()
    letters = sum(1 for char in norm if char.isalpha())
    if letters < 3:
        return True
    if not re.search(r"[a-zàâäçéèêëîïôöùûüÿ]", norm):
        return True
    if re.fullmatch(r"[0-9\s,./+\-°]+", norm):
        return True
    if any(marker in norm for marker in _SPURIOUS_DESIGNATION_MARKERS):
        return True
    return False


def _product_signature(product: dict[str, Any]) -> str:
    reference = clean_str(product.get("reference"))
    designation = clean_str(product.get("designation"))
    key = designation or reference or ""
    return re.sub(r"\s+", " ", key).strip().lower()


def _merge_product(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)

    for field in ("reference", "marque", "categorie", "unite", "prix_unitaire_ht"):
        if merged.get(field) is None and incoming.get(field) is not None:
            merged[field] = incoming[field]

    current_designation = clean_str(merged.get("designation")) or ""
    incoming_designation = clean_str(incoming.get("designation")) or ""
    if len(incoming_designation) > len(current_designation):
        merged["designation"] = incoming_designation

    current_specs = merged.get("specifications") if isinstance(merged.get("specifications"), dict) else {}
    incoming_specs = incoming.get("specifications") if isinstance(incoming.get("specifications"), dict) else {}
    merged_specs: dict[str, Any] = dict(current_specs)
    for key, value in incoming_specs.items():
        if value not in (None, "") and key not in merged_specs:
            merged_specs[key] = value
    merged["specifications"] = merged_specs or None
    return merged


def _collect_products(raw_produits: list[Any]) -> list[dict[str, Any]]:
    products_by_signature: dict[str, dict[str, Any]] = {}
    ordered_signatures: list[str] = []

    for rp in raw_produits:
        if not isinstance(rp, dict):
            continue

        normalized = _normalize_produit(rp)
        if _looks_like_spurious_product(normalized):
            continue

        signature = _product_signature(normalized)
        if not signature:
            continue

        if signature in products_by_signature:
            products_by_signature[signature] = _merge_product(products_by_signature[signature], normalized)
        else:
            products_by_signature[signature] = normalized
            ordered_signatures.append(signature)

    return [products_by_signature[signature] for signature in ordered_signatures]


def _coerce_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        f = float(str(value).replace(",", "."))
        return f if f == f else None
    except (ValueError, TypeError):
        return None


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


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_fournisseur_pdf(
    file_path: Path,
    api_key: str,
    model: str = "gemini-2.5-flash-lite",
    groq_api_key: str | None = None,
    groq_model: str = "llama-3.1-8b-instant",
) -> dict[str, Any]:
    """Extract fournisseur metadata + product catalogue from a PDF using Groq or Gemini.

    Returns:
        {
          "fournisseur": { nom, ref_fournisseur, siret, adresse, ... },
          "produits": [ { designation, reference, ... }, ... ]
        }
    """
    pages, ocr_meta = _extract_text_pages_with_optional_ocr(file_path)
    if not pages:
        raise ValueError(f"Impossible d'extraire du texte du PDF: {file_path.name}")

    chunks = _build_chunks(pages, max_chars=12_000)
    if not chunks:
        raise ValueError(f"PDF vide ou illisible: {file_path.name}")

    # Build a metadata+header/footer preamble and prepend it to the first chunk.
    meta_text = _extract_pdf_metadata(file_path)
    hf_text = _extract_headers_footers(file_path)
    preamble_parts = []
    if meta_text:
        preamble_parts.append(f"=== MÉTADONNÉES DU DOCUMENT ===\n{meta_text}")
    if hf_text:
        preamble_parts.append(f"=== EN-TÊTES ET PIEDS DE PAGE ===\n{hf_text}")
    preamble = "\n\n".join(preamble_parts)

    fournisseur: dict[str, Any] = {}
    all_produits: list[dict[str, Any]] = []
    
    # Determine which API to use
    use_groq = bool(groq_api_key and settings.llm_provider != "ollama")
    api_method = "groq" if use_groq else ("gemini" if api_key and settings.llm_provider != "ollama" else "ollama")
    groq_available = use_groq
    gemini_available = bool(api_key and settings.llm_provider not in {"ollama", "groq"})
    ollama_available = bool(settings.llm_provider == "ollama" or not (groq_available or gemini_available))

    for idx, chunk in enumerate(chunks):
        if idx == 0:
            full_text = (preamble + "\n\n=== CONTENU ===\n" + chunk) if preamble else chunk
            prompt = _FOURNISSEUR_PROMPT.format(text=full_text)
        else:
            prompt = _PRODUITS_ONLY_PROMPT.format(text=chunk)

        try:
            raw_response: str | None = None
            if groq_available and groq_api_key:
                try:
                    print(f"DEBUG: Calling Groq for chunk {idx}", flush=True)
                    raw_response = _call_groq(groq_api_key, prompt, groq_model)
                    api_method = "groq"
                except Exception as groq_err:
                    print(f"DEBUG: Groq chunk {idx} failed: {groq_err}", flush=True)
                    if _is_provider_unavailable(groq_err):
                        groq_available = False

            if raw_response is None and gemini_available and api_key:
                try:
                    print(f"DEBUG: Calling Gemini for chunk {idx}", flush=True)
                    raw_response = _call_gemini(api_key, prompt, model)
                    api_method = "gemini"
                except Exception as gemini_err:
                    print(f"DEBUG: Gemini chunk {idx} failed: {gemini_err}", flush=True)
                    if _is_provider_unavailable(gemini_err):
                        gemini_available = False

            if raw_response is None and ollama_available:
                try:
                    print(f"DEBUG: Calling Ollama for chunk {idx}", flush=True)
                    raw_response = _call_local_llm(prompt)
                    api_method = "ollama"
                except Exception as ollama_err:
                    print(f"DEBUG: Ollama chunk {idx} failed: {ollama_err}", flush=True)
                    ollama_available = False

            if raw_response is None and not groq_available and not gemini_available and not ollama_available:
                print("DEBUG: No LLM provider available, stopping fournisseur extraction early", flush=True)
                break

            if raw_response is None:
                raise RuntimeError("Aucun provider LLM disponible pour ce chunk")
            
            print(f"DEBUG: {api_method.upper()} response received, parsing...", flush=True)
            parsed = _parse_json_response(raw_response)
        except Exception as exc:
            import warnings
            warnings.warn(f"Chunk {idx} ignoré ({exc})", stacklevel=2)
            continue

        if idx == 0 and "fournisseur" in parsed:
            raw_f = parsed["fournisseur"] or {}
            fournisseur = {
                "nom": clean_str(raw_f.get("nom")),
                "ref_fournisseur": clean_str(raw_f.get("ref_fournisseur")),
                "siret": clean_str(raw_f.get("siret")),
                "adresse": clean_str(raw_f.get("adresse")),
                "ville": clean_str(raw_f.get("ville")),
                "code_postal": clean_str(raw_f.get("code_postal")),
                "telephone": clean_str(raw_f.get("telephone")),
                "email": clean_str(raw_f.get("email")),
                "site_web": clean_str(raw_f.get("site_web")),
                "domaines": raw_f.get("domaines") if isinstance(raw_f.get("domaines"), list) else [],
            }

        raw_produits = parsed.get("produits") or []
        all_produits.extend(_collect_products(raw_produits))

    all_produits = _collect_products(all_produits)

    parse_warnings = []
    if not fournisseur.get("nom"):
        fournisseur["nom"] = None
        parse_warnings.append("Supplier name not found")
    if not fournisseur.get("ref_fournisseur"):
        parse_warnings.append("ref_fournisseur not found in metadata, headers, footers, or body text")

    for field in ["nom", "ref_fournisseur", "siret", "adresse", "ville", "code_postal",
                  "telephone", "email", "site_web", "domaines"]:
        if field not in fournisseur:
            fournisseur[field] = None if field != "domaines" else []

    fournisseur["parse_warnings"] = "; ".join(parse_warnings)
    return {"fournisseur": fournisseur, "produits": all_produits, **ocr_meta}
