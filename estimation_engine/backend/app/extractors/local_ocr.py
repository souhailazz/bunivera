from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import json
import shutil
import subprocess
import tempfile

from ..config import settings
from .normalizer import clean_str

_OCR_LOCK = threading.Lock()
_OCR_STATE: _SuryaState | None = None


@dataclass(frozen=True)
class _SuryaState:
    device: str
    detector: Any
    recognizer: Any


def _resolve_device(preferred: str) -> str:
    if preferred != "cuda":
        return preferred
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def _get_surya_state() -> _SuryaState:
    global _OCR_STATE
    if _OCR_STATE is not None:
        return _OCR_STATE

    with _OCR_LOCK:
        if _OCR_STATE is not None:
            return _OCR_STATE

        from surya.detection import DetectionPredictor
        from surya.foundation import FoundationPredictor
        from surya.recognition import RecognitionPredictor

        device = _resolve_device(settings.ocr_device)
        dtype = "float16" if device == "cuda" else None
        foundation = FoundationPredictor(device=device, dtype=dtype)
        detector = DetectionPredictor(device=device, dtype=dtype)
        recognizer = RecognitionPredictor(foundation)
        _OCR_STATE = _SuryaState(device=device, detector=detector, recognizer=recognizer)
        return _OCR_STATE


def _load_document_images(file_path: Path) -> list[Any]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        from surya.input.load import load_pdf

        images, _names = load_pdf(str(file_path), dpi=settings.ocr_pdf_dpi)
        return images

    from surya.input.load import load_image

    return [load_image(str(file_path))]


def ocr_document(file_path: Path) -> dict[str, Any] | None:
    if not settings.ocr_enabled or settings.ocr_engine.lower() != "surya":
        return None

    state = _get_surya_state()
    images = _load_document_images(file_path)
    if not images:
        print(f"DEBUG: OCR No images loaded for {file_path}", flush=True)
        return None
    print(f"DEBUG: OCR Loaded {len(images)} images for {file_path}", flush=True)

    results = state.recognizer(
        images,
        det_predictor=state.detector,
        detection_batch_size=settings.ocr_detection_batch_size,
        recognition_batch_size=settings.ocr_recognition_batch_size,
        sort_lines=True,
        math_mode=False,
        drop_repeated_text=True,
    )
    print(f"DEBUG: OCR Got {len(results)} page results", flush=True)

    pages: list[str] = []
    confidences: list[float] = []
    total_lines = 0

    for result in results:
        page_lines: list[str] = []
        for line in getattr(result, "text_lines", []) or []:
            text = clean_str(getattr(line, "text", None))
            if not text:
                continue
            page_lines.append(text)
            confidence = getattr(line, "confidence", None)
            if confidence is not None:
                try:
                    confidences.append(float(confidence))
                except (TypeError, ValueError):
                    pass
        total_lines += len(page_lines)
        pages.append("\n".join(page_lines))

    ocr_confidence = round(sum(confidences) / len(confidences), 4) if confidences else None
    return {
        "pages": pages,
        "ocr_used": total_lines > 0,
        "ocr_engine": settings.ocr_engine,
        "ocr_device": state.device,
        "ocr_confidence": ocr_confidence,
        "ocr_line_count": total_lines,
    }


def ocr_page(file_path: Path, page_number: int) -> str:
    """Surya OCR for one PDF page, retaining the loaded model across calls."""
    import fitz
    from PIL import Image

    state = _get_surya_state()
    with fitz.open(str(file_path)) as document:
        if page_number < 1 or page_number > len(document):
            raise IndexError(page_number)
        pix = document[page_number - 1].get_pixmap(dpi=settings.ocr_pdf_dpi, alpha=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    result = state.recognizer(
        [image], det_predictor=state.detector,
        detection_batch_size=settings.ocr_detection_batch_size,
        recognition_batch_size=settings.ocr_recognition_batch_size,
        sort_lines=True, math_mode=False, drop_repeated_text=True,
    )[0]
    return "\n".join(filter(None, (clean_str(line.text) for line in result.text_lines)))


def ocria_page(file_path: Path, page_number: int) -> str:
    """Experimental OCRia adapter; only called when both router flags are on."""
    with tempfile.TemporaryDirectory(prefix="bunivera-ocria-") as directory:
        output = Path(directory) / "page.json"
        parse_path = file_path
        if len(str(file_path)) >= 240:
            parse_path = Path(directory) / f"source{file_path.suffix}"
            shutil.copyfile(file_path, parse_path)
        command = ["lit", "parse", str(parse_path), "--format", "json", "--ocr-backend",
                   "ocria-nano", "--target-pages", str(page_number), "--output", str(output), "--quiet"]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=300, check=False)
        if completed.returncode:
            raise RuntimeError(f"OCRia returned {completed.returncode}")
        payload = json.loads(output.read_text(encoding="utf-8"))
        for page in payload.get("pages", []):
            if page.get("page") == page_number:
                return page.get("text") or ""
        raise ValueError("OCRia page missing")
