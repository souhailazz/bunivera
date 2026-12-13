from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..diagrams import generate_a4_diagram

router = APIRouter()


class DiagramRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)
    title: str | None = None
    format: str = Field(default="mermaid", pattern="^(mermaid|plantuml|drawio)$")
    model: str | None = None


@router.post("/a4")
async def create_a4_diagram(request: DiagramRequest):
    try:
        result = generate_a4_diagram(
            request.prompt,
            diagram_format=request.format,  # type: ignore[arg-type]
            title=request.title,
            model=request.model,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return JSONResponse(result)
