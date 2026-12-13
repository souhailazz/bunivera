from __future__ import annotations

import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd
from arq.connections import RedisSettings, create_pool
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from streamlit_dossier_app.app_core.pipeline import default_sheet_selection, detect_bundle, list_workbook_sheet_names

from .config import settings
from .db import init_db
from . import repository, storage
from .schemas import (
    BundleSummary,
    ChatRequest,
    ChatResponse,
    DossierBulkArchiveRequest,
    DossierBulkDeleteRequest,
    DossierBulkExportRequest,
    DossierBulkMutationResponse,
    DossierBulkRerunItemResponse,
    DossierBulkRerunRequest,
    DossierBulkRerunResponse,
    DossierDetailResponse,
    DossierFileResponse,
    DossierListItemResponse,
    DossierUpdateRequest,
    DossierUploadResponse,
    EnrichedProductsResponse,
    EnrichmentJobRequest,
    JobListItemResponse,
    JobQueuedResponse,
    JobStatusResponse,
    SynthesisJobRequest,
    WorkbookOptionResponse,
)


app = FastAPI(title="Dossier Backend API", version="1.0.0")


@app.middleware("http")
async def block_legacy_api_in_customer_mode(request: Request, call_next):
    """The legacy dossier API is not tenant-aware; deny it in customer deployments."""
    if settings.customer_mode:
        path = request.url.path
        if path.startswith("/api/v1/") or path in {"/docs", "/redoc", "/openapi.json"}:
            return JSONResponse(
                {"detail": "Legacy dossier API is unavailable in customer mode"},
                status_code=404,
            )
    return await call_next(request)


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    storage.ensure_storage_layout()


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


def _bundle_summary_for_dossier(dossier_id: str) -> BundleSummary:
    bundle = detect_bundle(storage.dossier_input_root(dossier_id))
    return BundleSummary(
        all_files=[path.name for path in bundle.all_files],
        pdf_files=[path.name for path in bundle.pdf_files],
        excel_files=[path.name for path in bundle.excel_files],
        rc_candidates=[path.name for path in bundle.rc_candidates],
        descriptif_candidates=[path.name for path in bundle.descriptif_candidates],
        bordereau_candidates=[path.name for path in bundle.bordereau_candidates],
    )


def _prettify_file_stem(value: str) -> str:
    stem = Path(value).stem
    text = re.sub(r"[_]+", " ", stem)
    text = re.sub(r"[-.]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or value


def _extract_display_name_from_identite(markdown: str | None) -> str | None:
    if not markdown:
        return None

    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading_match = re.match(r"^#{1,6}\s*Fiche Projet\s*[:\-]\s*(.+)$", line, flags=re.IGNORECASE)
        if heading_match:
            value = heading_match.group(1).strip()
            if value and value.lower() != "non trouve":
                return value
        match = re.match(r"^\*\*Fiche Projet:\*\*\s*(.+)$", line, flags=re.IGNORECASE)
        if match:
            value = match.group(1).strip()
            if value and value.lower() != "non trouve":
                return value
    return None


def _fallback_display_name(bundle: BundleSummary, dossier_id: str) -> str:
    first_candidate = (
        (bundle.rc_candidates[0] if bundle.rc_candidates else None)
        or (bundle.descriptif_candidates[0] if bundle.descriptif_candidates else None)
        or (bundle.pdf_files[0] if bundle.pdf_files else None)
        or (bundle.excel_files[0] if bundle.excel_files else None)
        or (bundle.all_files[0] if bundle.all_files else None)
        or dossier_id
    )
    return _prettify_file_stem(first_candidate)


def _display_name_for_dossier(
    dossier: dict[str, Any],
    bundle: BundleSummary,
    jobs: list[dict[str, Any]] | None = None,
) -> str:
    title_override = str(dossier.get("title_override") or "").strip()
    if title_override:
        return title_override

    dossier_id = str(dossier["id"])
    known_jobs = jobs if jobs is not None else repository.list_jobs(dossier_id=dossier_id, limit=24)
    for job in known_jobs:
        if str(job.get("job_type")) != "synthesis":
            continue
        if str(job.get("status")) != "succeeded":
            continue
        raw_result = job.get("result_json")
        if not raw_result:
            continue
        try:
            parsed_result = json.loads(str(raw_result))
        except json.JSONDecodeError:
            continue
        display_name = _extract_display_name_from_identite(parsed_result.get("identite_markdown"))
        if display_name:
            return display_name
    return _fallback_display_name(bundle, dossier_id)


def _is_flag_enabled(value: Any) -> bool:
    return bool(int(value or 0))


def _clean_title_override(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    return cleaned or None


def _build_detail_response(dossier: dict[str, Any]) -> DossierDetailResponse:
    dossier_id = str(dossier["id"])
    bundle = detect_bundle(storage.dossier_input_root(dossier_id))
    bundle_summary = BundleSummary(
        all_files=[path.name for path in bundle.all_files],
        pdf_files=[path.name for path in bundle.pdf_files],
        excel_files=[path.name for path in bundle.excel_files],
        rc_candidates=[path.name for path in bundle.rc_candidates],
        descriptif_candidates=[path.name for path in bundle.descriptif_candidates],
        bordereau_candidates=[path.name for path in bundle.bordereau_candidates],
    )
    file_records = repository.list_dossier_files(dossier_id)

    return DossierDetailResponse(
        dossier_id=dossier_id,
        display_name=_display_name_for_dossier(dossier, bundle_summary),
        title_override=_clean_title_override(dossier.get("title_override")),
        is_favorite=_is_flag_enabled(dossier.get("is_favorite")),
        is_archived=_is_flag_enabled(dossier.get("is_archived")),
        created_at=str(dossier["created_at"]),
        file_count=len(file_records),
        bundle=bundle_summary,
        files=[_dossier_file_response(item) for item in file_records],
        recommended_rc_names=[path.name for path in bundle.rc_candidates],
        recommended_descriptif_names=[path.name for path in bundle.descriptif_candidates],
        recommended_bordereau_name=bundle.bordereau_candidates[0].name if bundle.bordereau_candidates else None,
        workbooks=_workbook_options_for_dossier(dossier_id),
    )


def _unique_names(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _default_selected_pdf_names(bundle: Any) -> list[str]:
    selected = _unique_names([path.name for path in bundle.rc_candidates + bundle.descriptif_candidates])
    if selected:
        return selected
    return _unique_names([path.name for path in bundle.pdf_files])


def _default_descriptif_names(bundle: Any) -> list[str]:
    descriptif_names = _unique_names([path.name for path in bundle.descriptif_candidates])
    if descriptif_names:
        return descriptif_names
    rc_names = {path.name for path in bundle.rc_candidates}
    fallback = [path.name for path in bundle.pdf_files if path.name not in rc_names]
    return _unique_names(fallback or [path.name for path in bundle.pdf_files])


def _default_bordereau_path(bundle: Any) -> Path | None:
    if bundle.bordereau_candidates:
        return bundle.bordereau_candidates[0]
    if bundle.excel_files:
        return bundle.excel_files[0]
    return None


def _archive_folder_name(display_name: str, dossier_id: str) -> str:
    return f"{storage.slugify(display_name)[:48]}-{dossier_id[:8]}"


def _category_for_file_name(file_name: str) -> str:
    suffix = Path(file_name).suffix.lower()
    if suffix in {".pdf", ".docx"}:
        return "pdf"
    if suffix in {".xls", ".xlsx", ".xlsm"}:
        return "excel"
    if suffix == ".zip":
        return "zip"
    return "other"


def _dossier_file_response(item: dict[str, Any]) -> DossierFileResponse:
    file_name = str(item["file_name"])
    return DossierFileResponse(
        id=str(item["id"]),
        file_name=file_name,
        size_bytes=int(item["size_bytes"]),
        extension=Path(file_name).suffix.lower(),
        category=_category_for_file_name(file_name),
    )


def _workbook_options_for_dossier(dossier_id: str) -> list[WorkbookOptionResponse]:
    bundle = detect_bundle(storage.dossier_input_root(dossier_id))
    workbooks: list[WorkbookOptionResponse] = []
    for excel_path in bundle.excel_files:
        try:
            sheet_names = list_workbook_sheet_names(excel_path)
            workbooks.append(
                WorkbookOptionResponse(
                    file_name=excel_path.name,
                    sheet_names=sheet_names,
                    default_selected_sheets=default_sheet_selection(sheet_names),
                )
            )
        except Exception as exc:
            workbooks.append(
                WorkbookOptionResponse(
                    file_name=excel_path.name,
                    read_error=str(exc),
                )
            )
    return workbooks


def _job_list_item_response(job: dict[str, Any]) -> JobListItemResponse:
    artifacts = repository.list_job_artifacts(str(job["id"]))
    return JobListItemResponse(
        job_id=str(job["id"]),
        dossier_id=str(job["dossier_id"]),
        job_type=str(job["job_type"]),
        status=str(job["status"]),
        created_at=str(job["created_at"]),
        updated_at=str(job["updated_at"]),
        started_at=job.get("started_at"),
        finished_at=job.get("finished_at"),
        error_message=job.get("error_text"),
        artifacts=[
            {
                "id": str(item["id"]),
                "kind": str(item["kind"]),
                "file_name": str(item["file_name"]),
                "mime_type": str(item["mime_type"]),
                "size_bytes": int(item["size_bytes"]),
            }
            for item in artifacts
        ],
    )


@app.post("/api/v1/dossiers", response_model=DossierUploadResponse)
async def upload_dossier(files: list[UploadFile] = File(...)) -> DossierUploadResponse:
    if not files:
        raise HTTPException(status_code=400, detail="Aucun fichier recu.")

    dossier_id = uuid.uuid4().hex
    dossier_storage = storage.dossier_root(dossier_id)
    dossier_record = repository.create_dossier(dossier_id, storage.to_relative_path(dossier_storage))

    payload: list[tuple[str, bytes]] = []
    for upload in files:
        file_name = upload.filename or "upload.bin"
        payload.append((file_name, await upload.read()))

    file_records = storage.save_uploaded_payload(dossier_id, payload)
    repository.replace_dossier_files(dossier_id, file_records)

    bundle_summary = _bundle_summary_for_dossier(dossier_id)

    return DossierUploadResponse(
        dossier_id=dossier_id,
        created_at=str(dossier_record["created_at"]),
        file_count=len(file_records),
        bundle=bundle_summary,
    )


@app.get("/api/v1/dossiers", response_model=list[DossierListItemResponse])
async def list_dossiers(
    limit: int = Query(default=50, ge=1, le=500),
    include_archived: bool = Query(default=True),
) -> list[DossierListItemResponse]:
    dossiers = repository.list_dossiers_with_archived(limit=limit, include_archived=include_archived)
    items: list[DossierListItemResponse] = []
    for dossier in dossiers:
        dossier_id = str(dossier["id"])
        bundle = _bundle_summary_for_dossier(dossier_id)
        jobs = repository.list_jobs(dossier_id=dossier_id, limit=24)
        latest_job = jobs[0] if jobs else None
        items.append(
            DossierListItemResponse(
                dossier_id=dossier_id,
                display_name=_display_name_for_dossier(dossier, bundle, jobs),
                title_override=_clean_title_override(dossier.get("title_override")),
                is_favorite=_is_flag_enabled(dossier.get("is_favorite")),
                is_archived=_is_flag_enabled(dossier.get("is_archived")),
                created_at=str(dossier["created_at"]),
                file_count=len(bundle.all_files),
                pdf_count=len(bundle.pdf_files),
                excel_count=len(bundle.excel_files),
                latest_job_id=str(latest_job["id"]) if latest_job else None,
                latest_job_type=str(latest_job["job_type"]) if latest_job else None,
                latest_job_status=str(latest_job["status"]) if latest_job else None,
                latest_job_updated_at=str(latest_job["updated_at"]) if latest_job else None,
            )
        )
    return items


@app.patch("/api/v1/dossiers/{dossier_id}", response_model=DossierDetailResponse)
async def update_dossier(dossier_id: str, request: DossierUpdateRequest) -> DossierDetailResponse:
    dossier = repository.get_dossier(dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")

    changes = request.model_dump(exclude_unset=True)
    repository.update_dossier_metadata(
        dossier_id,
        title_override=changes["title_override"] if "title_override" in changes else repository.UNSET,
        is_favorite=changes["is_favorite"] if "is_favorite" in changes else repository.UNSET,
        is_archived=changes["is_archived"] if "is_archived" in changes else repository.UNSET,
    )

    refreshed = repository.get_dossier(dossier_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")
    return _build_detail_response(refreshed)


@app.post("/api/v1/dossiers/bulk/archive", response_model=DossierBulkMutationResponse)
async def bulk_archive_dossiers(request: DossierBulkArchiveRequest) -> DossierBulkMutationResponse:
    dossiers = repository.get_dossiers_by_ids(request.dossier_ids)
    dossier_ids = [str(item["id"]) for item in dossiers]
    count = repository.bulk_update_dossiers(dossier_ids, is_archived=request.is_archived)
    return DossierBulkMutationResponse(dossier_ids=dossier_ids, count=count)


@app.post("/api/v1/dossiers/bulk/delete", response_model=DossierBulkMutationResponse)
async def bulk_delete_dossiers(request: DossierBulkDeleteRequest) -> DossierBulkMutationResponse:
    dossiers = repository.get_dossiers_by_ids(request.dossier_ids)
    dossier_ids = [str(item["id"]) for item in dossiers]
    count = repository.delete_dossiers(dossier_ids)
    for dossier_id in dossier_ids:
        storage.delete_dossier_storage(dossier_id)
    return DossierBulkMutationResponse(dossier_ids=dossier_ids, count=count)


async def _enqueue_default_jobs_for_dossier(
    dossier: dict[str, Any],
    provider: str,
    api_key: str | None,
) -> DossierBulkRerunItemResponse:
    dossier_id = str(dossier["id"])
    bundle = detect_bundle(storage.dossier_input_root(dossier_id))
    bundle_summary = _bundle_summary_for_dossier(dossier_id)
    display_name = _display_name_for_dossier(dossier, bundle_summary)
    queued_job_ids: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []

    selected_pdf_names = _default_selected_pdf_names(bundle)
    if selected_pdf_names:
        synthesis_job_id = uuid.uuid4().hex
        synthesis_payload = {
            "dossier_id": dossier_id,
            "selected_pdf_names": selected_pdf_names,
            "provider": provider,
            "api_key": api_key,
        }
        repository.create_job(
            synthesis_job_id,
            dossier_id,
            "synthesis",
            synthesis_payload,
            arq_job_id=synthesis_job_id,
        )
        try:
            await _enqueue_job("run_synthesis", synthesis_job_id)
            queued_job_ids.append(synthesis_job_id)
        except Exception as exc:
            repository.set_job_failed(synthesis_job_id, str(exc))
            errors.append(f"Synthèse: {exc}")
    else:
        skipped.append("Synthèse ignorée: aucun PDF détecté.")

    bordereau_path = _default_bordereau_path(bundle)
    selected_descriptif_names = _default_descriptif_names(bundle)
    if bordereau_path is None:
        skipped.append("Enrichissement ignoré: aucun bordereau détecté.")
    elif not selected_descriptif_names:
        skipped.append("Enrichissement ignoré: aucun descriptif détecté.")
    else:
        try:
            sheet_names = list_workbook_sheet_names(bordereau_path)
            enrichment_job_id = uuid.uuid4().hex
            enrichment_payload = {
                "dossier_id": dossier_id,
                "bordereau_name": bordereau_path.name,
                "selected_sheet_names": default_sheet_selection(sheet_names),
                "selected_descriptif_names": selected_descriptif_names,
            }
            repository.create_job(
                enrichment_job_id,
                dossier_id,
                "enrichment",
                enrichment_payload,
                arq_job_id=enrichment_job_id,
            )
            try:
                await _enqueue_job("run_enrichment", enrichment_job_id)
                queued_job_ids.append(enrichment_job_id)
            except Exception as exc:
                repository.set_job_failed(enrichment_job_id, str(exc))
                errors.append(f"Enrichissement: {exc}")
        except Exception as exc:
            errors.append(f"Enrichissement: {exc}")

    return DossierBulkRerunItemResponse(
        dossier_id=dossier_id,
        display_name=display_name,
        queued_job_ids=queued_job_ids,
        skipped=skipped,
        errors=errors,
    )


@app.post("/api/v1/dossiers/bulk/rerun", response_model=DossierBulkRerunResponse)
async def bulk_rerun_dossiers(request: DossierBulkRerunRequest) -> DossierBulkRerunResponse:
    if request.provider == "gemini" and not request.api_key:
        raise HTTPException(status_code=400, detail="La cle Gemini est requise en mode gemini.")

    dossiers = repository.get_dossiers_by_ids(request.dossier_ids)
    items: list[DossierBulkRerunItemResponse] = []
    queued_jobs = 0

    for dossier in dossiers:
        item = await _enqueue_default_jobs_for_dossier(
            dossier,
            provider=request.provider,
            api_key=request.api_key,
        )
        queued_jobs += len(item.queued_job_ids)
        items.append(item)

    return DossierBulkRerunResponse(items=items, queued_jobs=queued_jobs)


@app.post("/api/v1/dossiers/bulk/export")
async def bulk_export_dossiers(request: DossierBulkExportRequest) -> FileResponse:
    dossiers = repository.get_dossiers_by_ids(request.dossier_ids)
    if not dossiers:
        raise HTTPException(status_code=404, detail="Aucun dossier introuvable pour cet export.")

    dossier_by_id = {str(item["id"]): item for item in dossiers}
    ordered_dossiers = [
        dossier_by_id[dossier_id]
        for dossier_id in request.dossier_ids
        if dossier_id in dossier_by_id
    ]

    archive_path = storage.create_export_archive_path("bunivera-projects-export")
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for dossier in ordered_dossiers:
            dossier_id = str(dossier["id"])
            bundle_summary = _bundle_summary_for_dossier(dossier_id)
            display_name = _display_name_for_dossier(dossier, bundle_summary)
            folder_name = _archive_folder_name(display_name, dossier_id)

            input_root = storage.dossier_input_root(dossier_id)
            for file_path in sorted(path for path in input_root.rglob("*") if path.is_file()):
                relative_path = file_path.relative_to(input_root).as_posix()
                archive.write(file_path, arcname=f"{folder_name}/input/{relative_path}")

            jobs = repository.list_jobs(dossier_id=dossier_id, limit=100)
            latest_successes: dict[str, dict[str, Any]] = {}
            for job in jobs:
                job_type = str(job["job_type"])
                if job_type in latest_successes:
                    continue
                if str(job.get("status")) != "succeeded":
                    continue
                latest_successes[job_type] = job

            for job_type, job in latest_successes.items():
                artifacts = repository.list_job_artifacts(str(job["id"]))
                for artifact in artifacts:
                    artifact_path = storage.from_relative_path(str(artifact["relative_path"]))
                    if not artifact_path.exists():
                        continue
                    archive.write(
                        artifact_path,
                        arcname=f"{folder_name}/artifacts/{job_type}/{artifact_path.name}",
                    )

    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=archive_path.name,
    )


@app.get("/api/v1/dossiers/{dossier_id}", response_model=DossierDetailResponse)
async def get_dossier(dossier_id: str) -> DossierDetailResponse:
    dossier = repository.get_dossier(dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")
    return _build_detail_response(dossier)


@app.get("/api/v1/dossiers/{dossier_id}/jobs", response_model=list[JobListItemResponse])
async def list_dossier_jobs(dossier_id: str, limit: int = Query(default=20, ge=1, le=100)) -> list[JobListItemResponse]:
    dossier = repository.get_dossier(dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")

    jobs = repository.list_jobs(dossier_id=dossier_id, limit=limit)
    return [_job_list_item_response(job) for job in jobs]


async def _enqueue_job(function_name: str, job_id: str) -> None:
    redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    try:
        await redis.enqueue_job(function_name, job_id, _job_id=job_id)
    finally:
        aclose = getattr(redis, "aclose", None)
        if callable(aclose):
            await aclose()
        else:
            close = getattr(redis, "close", None)
            if callable(close):
                maybe_awaitable = close()
                if hasattr(maybe_awaitable, "__await__"):
                    await maybe_awaitable
            wait_closed = getattr(redis, "wait_closed", None)
            if callable(wait_closed):
                await wait_closed()


def _job_response(job: dict[str, Any]) -> JobStatusResponse:
    artifacts = repository.list_job_artifacts(str(job["id"]))
    parsed_result = None
    if job.get("result_json"):
        try:
            parsed_result = json.loads(str(job["result_json"]))
        except json.JSONDecodeError:
            parsed_result = {"raw": str(job["result_json"])}

    return JobStatusResponse(
        job_id=str(job["id"]),
        dossier_id=str(job["dossier_id"]),
        job_type=str(job["job_type"]),
        status=str(job["status"]),
        created_at=str(job["created_at"]),
        updated_at=str(job["updated_at"]),
        started_at=job.get("started_at"),
        finished_at=job.get("finished_at"),
        error_message=job.get("error_text"),
        result=parsed_result,
        artifacts=[
            {
                "id": str(item["id"]),
                "kind": str(item["kind"]),
                "file_name": str(item["file_name"]),
                "mime_type": str(item["mime_type"]),
                "size_bytes": int(item["size_bytes"]),
            }
            for item in artifacts
        ],
    )


def _normalize_table_value(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() == "nan":
        return ""
    return text


def _collect_available_filters(df: pd.DataFrame) -> dict[str, list[str]]:
    candidate_columns = ["sheet_name", "chapter", "subchapter", "matched_pdf", "brand"]
    filters: dict[str, list[str]] = {}
    for column in candidate_columns:
        if column not in df.columns:
            continue
        values = sorted(
            {
                _normalize_table_value(value)
                for value in df[column].tolist()
                if _normalize_table_value(value)
            }
        )
        if values:
            filters[column] = values
    return filters


def _load_enriched_products_dataframe(job_id: str) -> pd.DataFrame:
    artifacts = repository.list_job_artifacts(job_id)
    csv_artifact = next((item for item in artifacts if str(item.get("kind")) == "csv"), None)
    if csv_artifact is None:
        raise HTTPException(status_code=404, detail="Aucun CSV d'enrichissement trouvé pour ce job.")

    csv_path = storage.from_relative_path(str(csv_artifact["relative_path"]))
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail="Le CSV d'enrichissement est introuvable sur disque.")

    try:
        df = pd.read_csv(csv_path, dtype=str, keep_default_na=False, na_filter=False)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Impossible de lire le CSV d'enrichissement : {exc}") from exc
    return df


@app.post("/api/v1/jobs/synthesis", response_model=JobQueuedResponse)
async def create_synthesis_job(request: SynthesisJobRequest) -> JobQueuedResponse:
    dossier = repository.get_dossier(request.dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")

    if request.provider == "gemini" and not request.api_key:
        raise HTTPException(status_code=400, detail="La cle Gemini est requise en mode gemini.")

    job_id = uuid.uuid4().hex
    payload = request.model_dump()
    repository.create_job(job_id, request.dossier_id, "synthesis", payload, arq_job_id=job_id)

    try:
        await _enqueue_job("run_synthesis", job_id)
    except Exception as exc:
        repository.set_job_failed(job_id, str(exc))
        raise HTTPException(status_code=503, detail=f"Impossible d'enfiler le job: {exc}") from exc

    return JobQueuedResponse(job_id=job_id, status="queued")


@app.post("/api/v1/jobs/enrichment", response_model=JobQueuedResponse)
async def create_enrichment_job(request: EnrichmentJobRequest) -> JobQueuedResponse:
    dossier = repository.get_dossier(request.dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")

    if not request.selected_descriptif_names:
        raise HTTPException(status_code=400, detail="Selectionne au moins un descriptif PDF.")

    job_id = uuid.uuid4().hex
    payload = request.model_dump()
    repository.create_job(job_id, request.dossier_id, "enrichment", payload, arq_job_id=job_id)

    try:
        await _enqueue_job("run_enrichment", job_id)
    except Exception as exc:
        repository.set_job_failed(job_id, str(exc))
        raise HTTPException(status_code=503, detail=f"Impossible d'enfiler le job: {exc}") from exc

    return JobQueuedResponse(job_id=job_id, status="queued")


@app.get("/api/v1/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job(job_id: str) -> JobStatusResponse:
    job = repository.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job introuvable.")
    return _job_response(job)


@app.get("/api/v1/jobs/{job_id}/enriched-products", response_model=EnrichedProductsResponse)
async def get_enriched_products(
    job_id: str,
    search: str | None = Query(default=None),
    sheet_name: str | None = Query(default=None),
    chapter: str | None = Query(default=None),
    subchapter: str | None = Query(default=None),
    matched_pdf: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
) -> EnrichedProductsResponse:
    job = repository.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job introuvable.")
    if str(job.get("job_type")) != "enrichment":
        raise HTTPException(status_code=400, detail="Ce endpoint est réservé aux jobs d'enrichissement.")
    if str(job.get("status")) != "succeeded":
        raise HTTPException(status_code=409, detail="Le job doit être en statut succeeded.")

    df = _load_enriched_products_dataframe(job_id)
    total_rows = len(df)
    available_filters = _collect_available_filters(df)
    filtered = df

    exact_filters = {
        "sheet_name": sheet_name,
        "chapter": chapter,
        "subchapter": subchapter,
        "matched_pdf": matched_pdf,
        "brand": brand,
    }
    for column, selected in exact_filters.items():
        if selected and column in filtered.columns:
            filtered = filtered[filtered[column].astype(str) == selected]

    search_text = (search or "").strip().lower()
    if search_text:
        mask = filtered.apply(
            lambda row: any(search_text in _normalize_table_value(value).lower() for value in row.values),
            axis=1,
        )
        filtered = filtered[mask]

    filtered_rows = len(filtered)
    paginated = filtered.iloc[offset : offset + limit]
    columns = [str(column) for column in filtered.columns.tolist()]
    rows = [
        {str(column): _normalize_table_value(value) for column, value in row.items()}
        for row in paginated.to_dict(orient="records")
    ]

    return EnrichedProductsResponse(
        job_id=job_id,
        total_rows=total_rows,
        filtered_rows=filtered_rows,
        offset=offset,
        limit=limit,
        columns=columns,
        rows=rows,
        available_filters=available_filters,
    )


@app.get("/api/v1/artifacts/{artifact_id}")
async def download_artifact(artifact_id: str) -> FileResponse:
    artifact = repository.get_artifact(artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact introuvable.")

    file_path = storage.from_relative_path(str(artifact["relative_path"]))
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Fichier artifact introuvable sur disque.")

    return FileResponse(
        path=file_path,
        media_type=str(artifact["mime_type"]),
        filename=str(artifact["file_name"]),
    )


def _build_dossier_context(dossier_id: str) -> str:
    """Gather synthesis and enrichment results to give the chatbot full dossier context."""
    jobs = repository.list_jobs(dossier_id=dossier_id, limit=50)
    context_parts: list[str] = []

    # Collect the latest succeeded synthesis job content
    for job in jobs:
        if str(job.get("job_type")) != "synthesis" or str(job.get("status")) != "succeeded":
            continue
        raw = job.get("result_json")
        if not raw:
            continue
        try:
            parsed = json.loads(str(raw))
        except json.JSONDecodeError:
            continue
        identite = parsed.get("identite_markdown") or ""
        synthese = parsed.get("synthese_markdown") or ""
        if identite:
            context_parts.append(f"### Fiche identité du projet\n\n{identite}")
        if synthese:
            context_parts.append(f"### Synthèse détaillée\n\n{synthese}")
        break  # only latest

    # Collect the latest succeeded enrichment job preview rows
    for job in jobs:
        if str(job.get("job_type")) != "enrichment" or str(job.get("status")) != "succeeded":
            continue
        raw = job.get("result_json")
        if not raw:
            continue
        try:
            parsed = json.loads(str(raw))
        except json.JSONDecodeError:
            continue
        preview = parsed.get("preview") or []
        if preview:
            rows_text = "\n".join(
                " | ".join(f"{k}: {v}" for k, v in row.items() if v not in (None, "", "—"))
                for row in preview[:30]
            )
            context_parts.append(
                f"### Produits enrichis (extrait)\n\n{rows_text}"
            )
        break  # only latest

    return "\n\n---\n\n".join(context_parts)


@app.post("/api/v1/dossiers/{dossier_id}/chat", response_model=ChatResponse)
async def chat_with_dossier(dossier_id: str, request: ChatRequest) -> ChatResponse:
    """Answer a question about the dossier using Gemini and all available analysis results."""
    dossier = repository.get_dossier(dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier introuvable.")

    api_key = (request.api_key or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="Une clé API Gemini est requise pour utiliser le chatbot.",
        )

    context = _build_dossier_context(dossier_id)
    context_used = bool(context)

    bundle_summary = _bundle_summary_for_dossier(dossier_id)
    display_name = _display_name_for_dossier(dossier, bundle_summary)
    file_list = ", ".join(bundle_summary.all_files[:20]) or "(aucun fichier)"

    system_prompt = (
        "Tu es un assistant expert en analyse de dossiers de construction. "
        "Tu réponds en français de manière précise, structurée et professionnelle. "
        "Tu utilises exclusivement les informations du dossier pour répondre. "
        "Si une information n'est pas dans le dossier, dis-le clairement.\n\n"
        f"## Dossier actif : {display_name}\n"
        f"Fichiers présents : {file_list}\n\n"
    )
    if context:
        system_prompt += f"## Contenu analysé du dossier\n\n{context}\n"
    else:
        system_prompt += (
            "## Avertissement\n"
            "Aucune synthèse ni enrichissement n'a encore été généré pour ce dossier. "
            "Lance d'abord un traitement depuis l'onglet Actions.\n"
        )

    try:
        from google import genai  # noqa: PLC0415
        from google.genai import types as genai_types  # noqa: PLC0415

        client = genai.Client(api_key=api_key)

        contents: list[genai_types.Content] = []
        for turn in request.history:
            role = turn.get("role", "user")
            content_text = turn.get("content", "")
            if role in ("user", "model") and content_text:
                contents.append(
                    genai_types.Content(
                        role=role,
                        parts=[genai_types.Part(text=content_text)],
                    )
                )
        contents.append(
            genai_types.Content(role="user", parts=[genai_types.Part(text=request.message)])
        )

        gemini_response = client.models.generate_content(
            model=settings.gemini_model or "gemini-2.5-flash-lite",
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.3,
            ),
        )
        reply_text = gemini_response.text or "Désolé, je n'ai pas pu générer une réponse."
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Erreur lors de la génération de la réponse : {exc}",
        ) from exc

    return ChatResponse(reply=reply_text, context_used=context_used)
