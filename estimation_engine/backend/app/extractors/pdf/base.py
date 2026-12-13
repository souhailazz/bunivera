from __future__ import annotations

from pathlib import Path
from typing import Any

from ..devise_pdf import extract_devise_pdf


def extract_clean_pdf(
    file_path: str | Path,
    *,
    api_key: str | None = None,
    model: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    """Fast/free PDF path for files with a usable text layer."""
    result = extract_devise_pdf(Path(file_path), api_key=api_key, model=model)
    result["extractor"] = {
        "name": "pdf_text_base",
        "gpu_used": False,
        "llm_used": bool(api_key),
    }
    return result
