
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..extractors.devise_excel import extract_devise_excel
from ..extractors.devise_pdf import extract_devise_pdf
from ..extractors.pdf.base import extract_clean_pdf
from ..extractors.pdf.layout_ai import extract_layout_pdf
from .classifier import ClassificationResult


def extract_data(
    file_path: str | Path,
    classification: ClassificationResult | str,
    *,
    api_key: str | None = None,
    model: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    if isinstance(classification, str):
        kind = classification
    else:
        kind = classification.kind

    path = Path(file_path)
    if kind == "clean_pdf":
        return extract_clean_pdf(path, api_key=api_key, model=model)
    if kind == "structured_pdf":
        return extract_layout_pdf(path, api_key=api_key, model=model)
    if kind == "scanned_pdf":
        result = extract_devise_pdf(path, api_key=api_key, model=model)
        result["extractor"] = {
            "name": "ocr_donut_surya_pdf",
            "gpu_used": True,
            "llm_used": bool(api_key),
        }
        return result
    if kind == "excel":
        result = extract_devise_excel(path)
        result["extractor"] = {
            "name": "excel_parser",
            "gpu_used": False,
            "llm_used": False,
        }
        return result
    return {"devis": {}, "lignes": [], "extractor": {"name": "unsupported"}}
