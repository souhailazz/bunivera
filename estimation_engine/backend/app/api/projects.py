
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .. import repo_unified
from ..exporters.estimate_xlsx import write_estimate_xlsx
from ..pipeline.estimation import EstimateConfig, build_preliminary_estimate, build_pricing_gap_inventory
from ..pricing.public_materials import search_materials

router = APIRouter()


class EstimateRequest(BaseModel):
    target_currency: str | None = Field(default=None, min_length=3, max_length=3)
    labor_pct: float = Field(default=0, ge=0, le=100)
    transport_pct: float = Field(default=0, ge=0, le=100)
    overhead_pct: float = Field(default=0, ge=0, le=100)
    margin_pct: float = Field(default=0, ge=0, lt=100)
    min_match_score: float = Field(default=40, ge=0, le=1000)


class EstimateAlternativeApprovalRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=200)
    reviewer_id: str = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)
    confirm_technical_compatibility: bool = False


class RequirementReviewRequest(BaseModel):
    action: Literal["correct", "approve", "reject", "needs_correction"]
    reviewer_id: str = Field(min_length=1, max_length=200)
    designation: str | None = Field(default=None, min_length=1, max_length=4000)
    quantity: float | None = Field(default=None, ge=0)
    unit: str | None = Field(default=None, max_length=80)
    location: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=2000)


class DocumentReprocessRequest(BaseModel):
    """Explicit source confirmation for a bounded maintenance reprocess."""

    expected_source_sha256: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-fA-F]{64}$",
    )
    confirm: bool = False


class NarrativeRefreshRequest(BaseModel):
    """Explicit source confirmation for native-only narrative refresh."""

    expected_source_sha256: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-fA-F]{64}$",
    )
    confirm: bool = False


@router.get("/")
async def get_projects(
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """List project groups with real database rollups."""
    return JSONResponse({"items": repo_unified.list_projects(limit=limit, offset=offset)})


@router.get("/{project_id}/summary")
async def get_project_summary(project_id: int):
    """Return summary statistics for a project."""
    summary = repo_unified.get_project_summary(project_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return JSONResponse(summary)


@router.post("/{project_id}/estimate")
async def create_project_estimate(project_id: int, request: EstimateRequest):
    """Build and persist a preliminary estimate from real project lines."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    config = EstimateConfig(
        target_currency=request.target_currency.upper() if request.target_currency else None,
        labor_pct=Decimal(str(request.labor_pct)),
        transport_pct=Decimal(str(request.transport_pct)),
        overhead_pct=Decimal(str(request.overhead_pct)),
        margin_pct=Decimal(str(request.margin_pct)),
        min_match_score=request.min_match_score,
    )
    lines = repo_unified.list_project_estimate_lines(project_id)
    estimate = build_preliminary_estimate(lines, config=config)
    estimate["project_id"] = project_id
    stored = repo_unified.create_estimate_run(
        project_id,
        estimate,
        config=estimate.get("config"),
    )
    return JSONResponse(stored)


@router.get("/{project_id}/estimate/latest")
async def get_latest_project_estimate(project_id: int):
    """Return the last persisted preliminary estimate for a project."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    estimate = repo_unified.get_latest_estimate(project_id)
    if estimate is None:
        raise HTTPException(status_code=404, detail="Aucune estimation générée.")
    return JSONResponse(estimate)


@router.get("/{project_id}/pricing-gap")
async def get_project_pricing_gap(project_id: int):
    """Return the exact unresolved pricing inventory for a project."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    estimate = repo_unified.get_latest_estimate(project_id)
    if estimate is None:
        estimate = build_preliminary_estimate(repo_unified.list_project_estimate_lines(project_id))
    inventory = build_pricing_gap_inventory(estimate)
    reference_line_count = 0
    for item in inventory.get("items") or []:
        if item.get("pricing_scope") != "supplier_catalogue":
            item["reference_candidates"] = []
            continue
        references = search_materials(str(item.get("designation") or ""), limit=3)
        item["reference_candidates"] = references
        if references:
            reference_line_count += 1
    inventory["public_reference_candidate_line_count"] = reference_line_count
    inventory["public_reference_pricing_role"] = "reference_only_not_automatic"
    return JSONResponse(inventory)


@router.post("/{project_id}/estimate/latest/lines/{estimate_line_id}/approve-alternative")
async def approve_project_estimate_alternative(
    project_id: int,
    estimate_line_id: int,
    request: EstimateAlternativeApprovalRequest,
):
    """Approve a persisted candidate as a reviewed exception, never as automatic pricing."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    try:
        estimate = repo_unified.approve_estimate_alternative(
            project_id,
            estimate_line_id,
            request.product_id,
            reviewer_id=request.reviewer_id,
            reason=request.reason,
            confirm_technical_compatibility=request.confirm_technical_compatibility,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(estimate)


@router.get("/{project_id}/estimate/latest.xlsx")
async def export_latest_project_estimate(project_id: int):
    """Export the persisted preliminary estimate, including unresolved rows."""
    project = repo_unified.get_project_summary(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    estimate = repo_unified.get_latest_estimate(project_id)
    if estimate is None:
        raise HTTPException(status_code=404, detail="Aucune estimation générée.")
    path = write_estimate_xlsx(project, estimate)
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"bunivera-estimate-{project_id}.xlsx",
    )


@router.get("/{project_id}/automation")
async def get_project_automation(project_id: int):
    """Return project-level document coverage and conflict signals."""
    snapshot = repo_unified.get_project_automation_snapshot(project_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return JSONResponse(snapshot)


@router.post("/{project_id}/requirements/{requirement_id}/review")
async def review_project_requirement(
    project_id: int,
    requirement_id: str,
    request: RequirementReviewRequest,
):
    """Correct or approve a source-grounded requirement for this dossier."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    changes = request.model_dump(exclude_unset=True, exclude={"action", "reviewer_id", "reason"})
    try:
        result = repo_unified.update_project_requirement(
            project_id,
            requirement_id,
            reviewer_id=request.reviewer_id,
            action=request.action,
            changes=changes,
            reason=request.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(result)


@router.get("/{project_id}/documents/{document_id}/reprocess-plan")
async def get_project_document_reprocess_plan(project_id: int, document_id: int):
    """Return a source-hash and review-state preflight for Excel reprocessing."""
    plan = repo_unified.get_document_reprocess_info(project_id, document_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Document introuvable pour ce dossier.")
    return JSONResponse({key: value for key, value in plan.items() if key != "path"})


@router.post("/{project_id}/documents/{document_id}/reprocess")
async def reprocess_project_document(
    project_id: int,
    document_id: int,
    request: DocumentReprocessRequest,
):
    """Safely reprocess one unreviewed local Excel document from its source."""
    if not request.confirm:
        raise HTTPException(
            status_code=422,
            detail="Set confirm=true after reviewing the source hash and reprocess plan.",
        )
    try:
        result = repo_unified.reprocess_excel_document(
            project_id,
            document_id,
            expected_source_sha256=request.expected_source_sha256,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(result)


@router.get("/{project_id}/documents/{document_id}/narrative-refresh-plan")
async def get_project_narrative_refresh_plan(project_id: int, document_id: int):
    """Return the guard state for a native-only narrative refresh."""
    plan = repo_unified.get_narrative_refresh_info(project_id, document_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Document introuvable pour ce dossier.")
    return JSONResponse(plan)


@router.post("/{project_id}/documents/{document_id}/narrative-refresh")
async def refresh_project_narrative_requirements(
    project_id: int,
    document_id: int,
    request: NarrativeRefreshRequest,
):
    """Refresh narrative requirements from verified native PDF text only."""
    if not request.confirm:
        raise HTTPException(
            status_code=422,
            detail="Set confirm=true after reviewing the narrative refresh plan.",
        )
    try:
        result = repo_unified.refresh_native_narrative_requirements(
            project_id,
            document_id,
            expected_source_sha256=request.expected_source_sha256,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(result)


@router.post("/{project_id}/automation/run")
async def run_project_automation(project_id: int, request: EstimateRequest):
    """Run the persisted project fusion, matching and estimate stages together."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    config = EstimateConfig(
        target_currency=request.target_currency.upper() if request.target_currency else None,
        labor_pct=Decimal(str(request.labor_pct)),
        transport_pct=Decimal(str(request.transport_pct)),
        overhead_pct=Decimal(str(request.overhead_pct)),
        margin_pct=Decimal(str(request.margin_pct)),
        min_match_score=request.min_match_score,
    )
    result = repo_unified.run_project_automation(project_id, config=config)
    if result is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return JSONResponse(result)


@router.get("/{project_id}/automation/runs/latest")
async def get_latest_project_automation_run(project_id: int):
    """Return the latest persisted project automation run."""
    if repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    result = repo_unified.get_latest_project_automation_run(project_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Aucun run d'automatisation.")
    return JSONResponse(result)
