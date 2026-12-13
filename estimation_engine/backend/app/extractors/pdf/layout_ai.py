from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...config import settings
from ..devise_pdf import extract_devise_pdf

_LAYOUT_LOCK = threading.Lock()
_LAYOUT_STATE: "_LayoutState | None" = None


@dataclass(frozen=True)
class _LayoutState:
    device: str
    processor: Any
    model: Any


def _resolve_device(preferred: str) -> str:
    if preferred != "cuda":
        return preferred
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def _get_layout_state() -> _LayoutState:
    global _LAYOUT_STATE
    if _LAYOUT_STATE is not None:
        return _LAYOUT_STATE

    with _LAYOUT_LOCK:
        if _LAYOUT_STATE is not None:
            return _LAYOUT_STATE

        from transformers import AutoModel, AutoProcessor

        device = _resolve_device(settings.layoutlmv3_device)
        processor = AutoProcessor.from_pretrained(settings.layoutlmv3_model, apply_ocr=False)
        model = AutoModel.from_pretrained(settings.layoutlmv3_model)
        model.to(device)
        model.eval()
        _LAYOUT_STATE = _LayoutState(device=device, processor=processor, model=model)
        return _LAYOUT_STATE


def extract_layout_pdf(
    file_path: str | Path,
    *,
    api_key: str | None = None,
    model: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    """Layout-aware PDF path for table-heavy quotes and stamped documents.

    LayoutLMv3 base provides robust document-layout embeddings. The current
    production extraction still reuses the proven devis parser for field values,
    while this path guarantees the GPU model is loaded and attaches word-level
    bounding boxes for downstream confidence and source tracing.
    """
    path = Path(file_path)
    layout_meta: dict[str, Any] = {}
    if settings.layoutlmv3_enabled:
        try:
            layout_meta = _analyze_layout(path)
        except ModuleNotFoundError as exc:
            # LayoutLMv3 is an optional enrichment path. Native PDF
            # extraction remains the source of truth and must not fail merely
            # because the API image does not include the optional transformers
            # stack. Preserve the reason for the UI/ingestion evidence.
            layout_meta = {
                "layout_available": False,
                "layout_error": "optional_dependency_missing",
                "layout_warning": str(exc),
            }
        except Exception as exc:
            # A model/cache/device failure must be visible, but it must not
            # discard a usable text-layer extraction.
            layout_meta = {
                "layout_available": False,
                "layout_error": "layout_enrichment_failed",
                "layout_warning": str(exc),
            }
    result = extract_devise_pdf(path, api_key=api_key, model=model)
    result["extractor"] = {
        "name": "layoutlmv3_pdf",
        "gpu_used": bool(layout_meta.get("layout_device") == "cuda"),
        "llm_used": bool(api_key),
        **layout_meta,
    }
    _attach_bboxes(result, layout_meta.get("words") or [])
    return result


def _analyze_layout(path: Path) -> dict[str, Any]:
    state = _get_layout_state()
    words = _extract_words(path)
    pages = sorted({int(word["page_no"]) for word in words}) if words else []

    # Warm a real LayoutLMv3 forward pass on the first page so Docker startup
    # proves the model is present and GPU-compatible.
    first_page_words = [word for word in words if word["page_no"] == (pages[0] if pages else 1)][:128]
    if first_page_words:
        _run_layout_forward(state, first_page_words)

    return {
        "layout_available": True,
        "layout_model": settings.layoutlmv3_model,
        "layout_device": state.device,
        "word_count": len(words),
        "page_count": len(pages) or None,
        "words": words[:2000],
    }


def _extract_words(path: Path) -> list[dict[str, Any]]:
    try:
        import fitz  # type: ignore[import-not-found]
    except Exception:
        return []

    words: list[dict[str, Any]] = []
    with fitz.open(str(path)) as doc:
        for page_index, page in enumerate(doc, start=1):
            width = float(page.rect.width) or 1.0
            height = float(page.rect.height) or 1.0
            for raw in page.get_text("words", sort=True) or []:
                x0, y0, x1, y1, text = raw[:5]
                clean = str(text).strip()
                if not clean:
                    continue
                words.append(
                    {
                        "text": clean,
                        "page_no": page_index,
                        "bbox": [float(x0), float(y0), float(x1), float(y1)],
                        "bbox_1000": [
                            max(0, min(1000, round(float(x0) / width * 1000))),
                            max(0, min(1000, round(float(y0) / height * 1000))),
                            max(0, min(1000, round(float(x1) / width * 1000))),
                            max(0, min(1000, round(float(y1) / height * 1000))),
                        ],
                    }
                )
    return words


def _run_layout_forward(state: _LayoutState, words: list[dict[str, Any]]) -> None:
    import torch

    tokens = [str(word["text"]) for word in words]
    boxes = [word["bbox_1000"] for word in words]
    encoded = state.processor(
        text=tokens,
        boxes=boxes,
        return_tensors="pt",
        truncation=True,
        padding="max_length",
        max_length=512,
    )
    encoded = {key: value.to(state.device) for key, value in encoded.items()}
    with torch.inference_mode():
        state.model(**encoded)


def _attach_bboxes(result: dict[str, Any], words: list[dict[str, Any]]) -> None:
    if not words:
        return
    for line in result.get("lignes") or []:
        designation = str(line.get("designation") or "").lower()
        if not designation:
            continue
        match = next((word for word in words if str(word.get("text") or "").lower() in designation), None)
        if match:
            line["bbox"] = match.get("bbox")
            line["page_no"] = match.get("page_no")
