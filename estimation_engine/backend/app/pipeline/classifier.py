
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal


DocumentKind = Literal["clean_pdf", "structured_pdf", "scanned_pdf", "excel", "unknown"]


@dataclass(frozen=True)
class ClassificationResult:
    kind: DocumentKind
    extension: str
    text_chars: int = 0
    page_count: int | None = None
    has_text_layer: bool = False
    table_marker_count: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


TABLE_MARKERS = (
    "designation",
    "désignation",
    "quantite",
    "quantité",
    "qte",
    "qté",
    "prix",
    "p.u",
    "pu ht",
    "montant",
    "total ht",
    "cachet",
    "signature",
)


def classify_file(file_path: str | Path) -> ClassificationResult:
    """Classify an uploaded document before choosing the extractor.

    The heuristic is intentionally explainable: extension first, then the PDF
    text layer, then table/stamp markers that usually mean a layout-aware pass
    is worth the GPU time.
    """
    path = Path(file_path)
    ext = path.suffix.lower()
    if ext in {".xls", ".xlsx", ".xlsm", ".csv"}:
        return ClassificationResult(kind="excel", extension=ext, reason="spreadsheet extension")
    if ext != ".pdf":
        return ClassificationResult(kind="unknown", extension=ext, reason="unsupported extension")

    pages = _read_pdf_text_layer(path)
    text = "\n".join(pages)
    text_chars = sum(len(page.strip()) for page in pages)
    page_count = len(pages) or None
    if text_chars < 120:
        return ClassificationResult(
            kind="scanned_pdf",
            extension=ext,
            text_chars=text_chars,
            page_count=page_count,
            has_text_layer=False,
            reason="little or no extractable text layer",
        )

    lowered = text.lower()
    marker_count = sum(1 for marker in TABLE_MARKERS if marker in lowered)
    if marker_count >= 4:
        return ClassificationResult(
            kind="structured_pdf",
            extension=ext,
            text_chars=text_chars,
            page_count=page_count,
            has_text_layer=True,
            table_marker_count=marker_count,
            reason="table/signature markers detected",
        )

    return ClassificationResult(
        kind="clean_pdf",
        extension=ext,
        text_chars=text_chars,
        page_count=page_count,
        has_text_layer=True,
        table_marker_count=marker_count,
        reason="usable text layer with simple layout",
    )


def _read_pdf_text_layer(path: Path) -> list[str]:
    try:
        import fitz  # type: ignore[import-not-found]

        with fitz.open(str(path)) as doc:
            return [page.get_text("text", sort=True) or "" for page in doc]
    except Exception:
        pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path), strict=False)
        return [(page.extract_text() or "") for page in reader.pages]
    except Exception:
        return []
