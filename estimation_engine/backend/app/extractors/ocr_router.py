"""Conservative page-level OCR routing; OCRia remains opt-in."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)
TABLE_TERMS = re.compile(r"(?i)\b(?:BPU|DPGF|DQE|bordereau|prix\s+unitaires?|quantit[eé]s?|montant\s+HT|d[eé]composition\s+du\s+prix)\b")


def complex_mixed_pages(path: Path, native_pages: list[str]) -> set[int]:
    """Flag mixed image/text table pages even when the native text is long."""
    try:
        import fitz
        with fitz.open(str(path)) as pdf:
            return {i + 1 for i, page in enumerate(pdf)
                    if i < len(native_pages) and bool(page.get_images(full=True))
                    and bool(TABLE_TERMS.search(native_pages[i]))}
    except Exception as exc:
        log.warning("ocr_risk_scan_failed path=%s error=%s", path, type(exc).__name__)
        return set()


def route_pages(
    path: Path,
    native_pages: list[str],
    *,
    min_native_chars: int = 80,
    min_ocr_chars: int = 80,
    ocria_enabled: bool = False,
    high_risk_pages: set[int] | None = None,
    ocria_page: Callable[[Path, int], str] | None = None,
    surya_page: Callable[[Path, int], str] | None = None,
) -> tuple[list[str], dict]:
    """Return page-aligned text and routing metadata, preserving readable native text.

    A sparse page is never silently accepted as accurate. An OCR failure leaves the
    native text in place and marks that page for human review.
    """
    if min_native_chars < 1 or min_ocr_chars < 1:
        raise ValueError("OCR thresholds must be positive")
    output = list(native_pages)
    events = []
    high_risk_pages = high_risk_pages or set()
    for index, native in enumerate(native_pages):
        page_no = index + 1
        if len(native.strip()) >= min_native_chars and page_no not in high_risk_pages:
            continue
        high_risk = page_no in high_risk_pages or bool(TABLE_TERMS.search(native))
        preserve_native = len(native.strip()) >= min_native_chars
        event = {"page": page_no, "native_chars": len(native.strip()), "engine": "native", "review_required": True,
                 "high_risk": high_risk, "reason": "complex_mixed_table" if page_no in high_risk_pages else "sparse",
                 "decision": "retain_native_pending_review" if preserve_native else "ocr_candidate"}
        for engine, enabled, reader in (
            ("ocria", ocria_enabled, ocria_page),
            ("surya", True, surya_page),
        ):
            if not enabled or reader is None:
                continue
            try:
                event[f"{engine}_attempted"] = True
                candidate = reader(path, page_no) or ""
                if len(candidate.strip()) < min_ocr_chars:
                    event[f"{engine}_reason"] = "insufficient_text"
                    continue
                if engine == "ocria" and TABLE_TERMS.search(candidate):
                    high_risk = True
                    event["high_risk"] = True
                if engine == "ocria" and high_risk and surya_page is not None:
                    event["ocria_reason"] = "critical_table_or_price_terms"
                    continue
                if preserve_native:
                    event["candidate_engine"] = engine
                    event["candidate_chars"] = len(candidate.strip())
                else:
                    output[index] = candidate
                    event["engine"] = engine
                    event["decision"] = "ocr_used_pending_review"
                # Numbers and BOQ cells are unverified until source review.
                event["review_required"] = True
                break
            except Exception as exc:
                event[f"{engine}_attempted"] = True
                event[f"{engine}_reason"] = type(exc).__name__
        events.append(event)
        log.info("ocr_route %s", json.dumps(event, sort_keys=True))
    return output, {"ocr_used": any(e["engine"] != "native" for e in events),
                    "ocr_attempted": any(e.get("ocria_attempted") or e.get("surya_attempted") for e in events),
                    "ocr_route": events,
                    "review_required": bool(events)}
