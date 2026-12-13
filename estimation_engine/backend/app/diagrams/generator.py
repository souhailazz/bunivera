from __future__ import annotations

import base64
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from ..ai.providers import build_code_service
from ..config import settings
from ..storage import exports_root, slugify


DiagramFormat = Literal["mermaid", "plantuml", "drawio"]

_BLANK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lx1VygAAAABJRU5ErkJggg=="
)


def generate_a4_diagram(
    prompt: str,
    *,
    diagram_format: DiagramFormat = "mermaid",
    title: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    service = build_code_service()
    source = service.generate(
        _diagram_prompt(prompt, diagram_format),
        temperature=0.1,
        max_tokens=2048,
        model=model,
    )
    source = _clean_source(source, diagram_format)
    folder = exports_root() / "a4-diagrams" / f"{slugify(title or 'diagram')}-{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    ext = {"mermaid": "mmd", "plantuml": "puml", "drawio": "drawio"}[diagram_format]
    source_path = folder / f"diagram.{ext}"
    svg_path = folder / "diagram.svg"
    png_path = folder / "diagram.png"
    pdf_path = folder / "diagram.pdf"
    source_path.write_text(source, encoding="utf-8")
    svg_path.write_text(_svg_document(title or "Diagram", source), encoding="utf-8")
    png_path.write_bytes(_BLANK_PNG)
    pdf_path.write_bytes(_pdf_document(title or "Diagram", source))
    return {
        "format": diagram_format,
        "model": model or settings.local_code_model,
        "folder": str(folder),
        "source_path": str(source_path),
        "svg_path": str(svg_path),
        "png_path": str(png_path),
        "pdf_path": str(pdf_path),
        "source": source,
    }


def _diagram_prompt(prompt: str, diagram_format: str) -> str:
    return (
        f"Generate only {diagram_format} diagram source for an A4 construction/engineering document. "
        "No markdown fences, no commentary. Keep labels concise and readable.\n\n"
        f"Request:\n{prompt}"
    )


def _clean_source(raw: str, diagram_format: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:mermaid|plantuml|xml|drawio)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    if diagram_format == "mermaid" and not re.search(r"^(graph|flowchart|sequenceDiagram|stateDiagram|erDiagram|gantt)\b", text, re.I):
        text = "flowchart LR\n" + "\n".join(f'  A["{line.strip()}"]' for line in text.splitlines() if line.strip())
    if diagram_format == "plantuml" and not text.lstrip().startswith("@startuml"):
        text = "@startuml\n" + text + "\n@enduml"
    return text


def _svg_document(title: str, source: str) -> str:
    safe_title = _xml_escape(title)
    lines = [_xml_escape(line) for line in source.splitlines()[:34]]
    tspans = "\n".join(
        f'<tspan x="48" dy="{22 if i else 0}">{line}</tspan>'
        for i, line in enumerate(lines)
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="794" height="1123" viewBox="0 0 794 1123">
<rect width="794" height="1123" fill="white"/>
<text x="48" y="64" font-family="Arial" font-size="24" font-weight="700">{safe_title}</text>
<rect x="40" y="96" width="714" height="960" fill="none" stroke="#1f2937" stroke-width="1"/>
<text x="48" y="132" font-family="Consolas, monospace" font-size="14" fill="#111827">{tspans}</text>
</svg>
"""


def _pdf_document(title: str, source: str) -> bytes:
    text = (title + "\n\n" + source).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    text = text[:3000]
    stream = f"BT /F1 10 Tf 40 800 Td 14 TL ({text}) Tj ET"
    objects = [
        "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj",
        "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj",
        "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj",
        "4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj",
        f"5 0 obj << /Length {len(stream.encode('latin-1', errors='ignore'))} >> stream\n{stream}\nendstream endobj",
    ]
    body = "%PDF-1.4\n" + "\n".join(objects) + "\ntrailer << /Root 1 0 R >>\n%%EOF\n"
    return body.encode("latin-1", errors="ignore")


def _xml_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

