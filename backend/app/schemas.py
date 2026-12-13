from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BundleSummary(BaseModel):
    all_files: list[str]
    pdf_files: list[str]
    excel_files: list[str]
    rc_candidates: list[str]
    descriptif_candidates: list[str]
    bordereau_candidates: list[str]


class DossierUploadResponse(BaseModel):
    dossier_id: str
    created_at: str
    file_count: int
    bundle: BundleSummary


class DossierFileResponse(BaseModel):
    id: str
    file_name: str
    size_bytes: int
    extension: str
    category: Literal["pdf", "excel", "zip", "other"]


class WorkbookOptionResponse(BaseModel):
    file_name: str
    sheet_names: list[str] = Field(default_factory=list)
    default_selected_sheets: list[str] = Field(default_factory=list)
    read_error: str | None = None


class DossierDetailResponse(BaseModel):
    dossier_id: str
    display_name: str
    title_override: str | None = None
    is_favorite: bool = False
    is_archived: bool = False
    created_at: str
    file_count: int
    bundle: BundleSummary
    files: list[DossierFileResponse] = Field(default_factory=list)
    recommended_rc_names: list[str] = Field(default_factory=list)
    recommended_descriptif_names: list[str] = Field(default_factory=list)
    recommended_bordereau_name: str | None = None
    workbooks: list[WorkbookOptionResponse] = Field(default_factory=list)


class DossierListItemResponse(BaseModel):
    dossier_id: str
    display_name: str
    title_override: str | None = None
    is_favorite: bool = False
    is_archived: bool = False
    created_at: str
    file_count: int
    pdf_count: int
    excel_count: int
    latest_job_id: str | None = None
    latest_job_type: str | None = None
    latest_job_status: str | None = None
    latest_job_updated_at: str | None = None


class SynthesisJobRequest(BaseModel):
    dossier_id: str = Field(min_length=8)
    selected_pdf_names: list[str] = Field(default_factory=list)
    provider: Literal["gemini", "local"] = "gemini"
    api_key: str | None = None


class EnrichmentJobRequest(BaseModel):
    dossier_id: str = Field(min_length=8)
    bordereau_name: str = Field(min_length=1)
    selected_sheet_names: list[str] = Field(default_factory=list)
    selected_descriptif_names: list[str] = Field(default_factory=list)


class DossierUpdateRequest(BaseModel):
    title_override: str | None = None
    is_favorite: bool | None = None
    is_archived: bool | None = None


class DossierBulkArchiveRequest(BaseModel):
    dossier_ids: list[str] = Field(default_factory=list, min_length=1)
    is_archived: bool = True


class DossierBulkDeleteRequest(BaseModel):
    dossier_ids: list[str] = Field(default_factory=list, min_length=1)


class DossierBulkExportRequest(BaseModel):
    dossier_ids: list[str] = Field(default_factory=list, min_length=1)


class DossierBulkRerunRequest(BaseModel):
    dossier_ids: list[str] = Field(default_factory=list, min_length=1)
    provider: Literal["gemini", "local"] = "gemini"
    api_key: str | None = None


class DossierBulkMutationResponse(BaseModel):
    dossier_ids: list[str] = Field(default_factory=list)
    count: int = 0


class DossierBulkRerunItemResponse(BaseModel):
    dossier_id: str
    display_name: str
    queued_job_ids: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class DossierBulkRerunResponse(BaseModel):
    items: list[DossierBulkRerunItemResponse] = Field(default_factory=list)
    queued_jobs: int = 0


class JobQueuedResponse(BaseModel):
    job_id: str
    status: str


class ArtifactResponse(BaseModel):
    id: str
    kind: str
    file_name: str
    mime_type: str
    size_bytes: int


class JobListItemResponse(BaseModel):
    job_id: str
    dossier_id: str
    job_type: str
    status: str
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    error_message: str | None = None
    artifacts: list[ArtifactResponse] = Field(default_factory=list)


class JobStatusResponse(BaseModel):
    job_id: str
    dossier_id: str
    job_type: str
    status: str
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    error_message: str | None = None
    result: dict[str, Any] | None = None
    artifacts: list[ArtifactResponse] = Field(default_factory=list)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    api_key: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)


class ChatResponse(BaseModel):
    reply: str
    context_used: bool = False


class EnrichedProductsResponse(BaseModel):
    job_id: str
    total_rows: int
    filtered_rows: int
    offset: int
    limit: int
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, str]] = Field(default_factory=list)
    available_filters: dict[str, list[str]] = Field(default_factory=dict)
