from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from .. import repo_unified
from ..ai.gemini import GeminiService  # compatibility for older tests/extensions
from ..ai.providers import TextProvider, build_chat_service
from ..config import settings
from ..search import product_search
from ..search.schemas import ChatRecommendationRequest, ExtractedRequirement

router = APIRouter()


@router.post("/recommendations")
async def recommend_products(request: ChatRecommendationRequest):
    response = build_recommendation_response(request)
    return JSONResponse(response)


def build_recommendation_response(request: ChatRecommendationRequest) -> dict[str, Any]:
    session = repo_unified.create_chat_session(
        session_id=request.session_id,
        user_id=request.user_id,
        title=_title_from_message(request.message),
    )
    session_id = str(session["id"])
    repo_unified.add_chat_message(session_id=session_id, role="user", content=request.message)

    service = build_chat_service(api_key=request.api_key)
    requirements = extract_requirements_from_message(request.message, service=service)
    if not requirements:
        requirements = [ExtractedRequirement(designation=request.message, confidence=0.35)]

    matched = []
    seen: set[tuple[str | None, int | None]] = set()
    for requirement in requirements:
        results = product_search.match_requirement(
            requirement.model_dump(),
            limit=request.limit,
            user_id=request.user_id,
            session_id=session_id,
        )
        for item in results:
            key = (item.product_id, item.line_item_id)
            if key in seen:
                continue
            seen.add(key)
            matched.append(item)
            if len(matched) >= request.limit:
                break
        if len(matched) >= request.limit:
            break

    reply = generate_grounded_reply(
        request.message,
        requirements=requirements,
        matched_products=[item.model_dump() for item in matched],
        service=service,
    )
    repo_unified.add_chat_message(
        session_id=session_id,
        role="assistant",
        content=reply,
        metadata={
            "requirements": [item.model_dump() for item in requirements],
            "matched_products": [item.model_dump() for item in matched],
        },
    )

    return {
        "session_id": session_id,
        "reply": reply,
        "context_used": bool(matched),
        "extracted_requirements": [item.model_dump() for item in requirements],
        "matched_products": [item.model_dump() for item in matched],
    }


def extract_requirements_from_message(
    message: str,
    *,
    service: TextProvider | None = None,
) -> list[ExtractedRequirement]:
    if service is not None and service.api_key:
        prompt = (
            "Extract 1 to 5 construction product requirements from the French user message. "
            "Return JSON only with key requirements, each item having designation, quantity, unit, "
            "location, confidence. Do not invent products.\n\n"
            f"Message:\n{message}"
        )
        try:
            raw = service.generate(prompt, temperature=0.0, max_tokens=1200, json_mode=True)
            parsed = _parse_requirements_json(raw)
            if parsed:
                return parsed
        except Exception:
            pass

    return _heuristic_requirements(message)


def generate_grounded_reply(
    message: str,
    *,
    requirements: list[ExtractedRequirement],
    matched_products: list[dict[str, Any]],
    service: TextProvider | None = None,
) -> str:
    if not matched_products:
        terms = ", ".join(req.designation for req in requirements[:3])
        return (
            "Je n'ai pas trouvé de produit correspondant dans la base. "
            f"Essaie avec des termes plus précis comme la marque, la référence, le diamètre ou l'unité. "
            f"Termes détectés: {terms or message}."
        )

    if service is not None and service.api_key:
        prompt = (
            "Tu es un assistant achat BTP. Recommande uniquement des produits présents dans le contexte DB. "
            "Si le contexte ne suffit pas, dis-le. Réponds en français, brièvement, avec les raisons du choix.\n\n"
            f"Question utilisateur:\n{message}\n\n"
            f"Exigences détectées:\n{json.dumps([r.model_dump() for r in requirements], ensure_ascii=False)}\n\n"
            f"Produits DB:\n{json.dumps(matched_products[:8], ensure_ascii=False, default=str)}"
        )
        try:
            generated = service.generate(prompt, temperature=0.1, max_tokens=1600)
            if generated:
                return generated
        except Exception:
            pass

    lines = ["Voici les meilleurs produits trouvés dans la base:"]
    for product in matched_products[:5]:
        bits = [product.get("designation") or "Produit"]
        if product.get("supplier_name"):
            bits.append(f"fournisseur: {product['supplier_name']}")
        if product.get("reference"):
            bits.append(f"ref: {product['reference']}")
        if product.get("price") is not None:
            currency = product.get("currency") or ""
            bits.append(f"prix: {product['price']} {currency}".strip())
        reasons = ", ".join(product.get("match_reasons") or [])
        if reasons:
            bits.append(f"raison: {reasons}")
        lines.append("- " + " | ".join(str(bit) for bit in bits if bit))
    return "\n".join(lines)


def _parse_requirements_json(raw: str) -> list[ExtractedRequirement]:
    if not raw:
        return []
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    try:
        parsed = json.loads(text)
    except Exception:
        return []
    items = parsed.get("requirements") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return []
    result: list[ExtractedRequirement] = []
    for item in items[:5]:
        if not isinstance(item, dict):
            continue
        designation = str(item.get("designation") or "").strip()
        if not designation:
            continue
        result.append(
            ExtractedRequirement(
                designation=designation,
                quantity=_safe_float(item.get("quantity")),
                unit=item.get("unit"),
                location=item.get("location"),
                confidence=_safe_float(item.get("confidence")),
            )
        )
    return result


def _heuristic_requirements(message: str) -> list[ExtractedRequirement]:
    text = re.sub(r"\s+", " ", message).strip()
    separators = r"\s*(?:,|;|\n|\bet\b|\bavec\b|\bplus\b)\s*"
    chunks = [chunk.strip(" .,:;") for chunk in re.split(separators, text, flags=re.IGNORECASE) if chunk.strip()]
    requirements: list[ExtractedRequirement] = []
    for chunk in chunks[:5]:
        quantity = None
        unit = None
        match = re.search(r"\b(\d+(?:[.,]\d+)?)\s*(u|unite|unités|ml|m2|m3|m²|m³|ens|ff|kg|kw)?\b", chunk, re.IGNORECASE)
        if match:
            quantity = _safe_float(match.group(1))
            unit = match.group(2)
        designation = re.sub(r"\bje cherche\b|\bbesoin de\b|\bil me faut\b|\bcherche\b", " ", chunk, flags=re.IGNORECASE)
        designation = re.sub(r"\b\d+(?:[.,]\d+)?\s*(u|unite|unités|ml|m2|m3|m²|m³|ens|ff|kg|kw)?\b", " ", designation, flags=re.IGNORECASE)
        designation = re.sub(r"\s+", " ", designation).strip(" .,:;")
        if len(designation) >= 3:
            requirements.append(ExtractedRequirement(designation=designation, quantity=quantity, unit=unit, confidence=0.45))
    return requirements


def _safe_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _title_from_message(message: str) -> str:
    title = re.sub(r"\s+", " ", message).strip()
    return title[:80] or "Nouvelle conversation"
