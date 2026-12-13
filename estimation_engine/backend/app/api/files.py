
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Request, UploadFile, File, Form, HTTPException
from fastapi.responses import JSONResponse
from arq.connections import ArqRedis

from .. import repo_unified, storage
from ..pipeline.orchestrator import run_pipeline
from .upload_dedup import (
    create_linked_import,
    create_skipped_import,
    duplicate_payload,
    find_processed_duplicate,
    find_processed_duplicate_for_project,
)

router = APIRouter()



@router.post("/process")
async def process_file(
    file: UploadFile = File(...),
    gemini_api_key: str | None = Form(None),
    project_id: int | None = Form(None),
    pricing_scope: str = Form("historical_quote_ratebook"),
    pricing_kind: str = Form("historical_estimate"),
):
    """
    Upload a file, run the full pipeline synchronously, persist results, and return file/document/job IDs.
    """
    if project_id is not None and repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Dossier cible introuvable.")
    import uuid
    from pathlib import Path
    filename = Path(file.filename or "upload.bin").name
    content = await file.read()
    duplicate = find_processed_duplicate_for_project(content, project_id)
    if duplicate:
        skipped = duplicate_payload(duplicate)
        return JSONResponse({**skipped, "result": {"persisted": skipped}})

    tmp_path = storage.save_uploaded_payload(uuid.uuid4().hex, [(filename, content)])[0]["relative_path"]
    abs_path = storage.from_relative_path(tmp_path)
    result = run_pipeline(abs_path, api_key=gemini_api_key, persist=True, project_id=project_id)
    # result["persisted"] contains file_id, document_id, document_type, line_items
    return JSONResponse({
        "status": "succeeded",
        "file_id": result.get("persisted", {}).get("file_id"),
        "document_id": result.get("persisted", {}).get("document_id"),
        "document_type": result.get("persisted", {}).get("document_type"),
        "line_items": result.get("persisted", {}).get("line_items"),
        "result": result,
    })


@router.post("/process-sync")
async def process_file_sync(
    file: UploadFile = File(...),
    gemini_api_key: str | None = Form(None),
    project_id: int | None = Form(None),
):
    """Developer escape hatch for one-off synchronous debugging."""
    if project_id is not None and repo_unified.get_project_summary(project_id) is None:
        raise HTTPException(status_code=404, detail="Dossier cible introuvable.")
    job_id = uuid.uuid4().hex
    filename = Path(file.filename or "upload.bin").name
    content = await file.read()
    duplicate = find_processed_duplicate_for_project(content, project_id)
    if duplicate:
        skipped = duplicate_payload(duplicate)
        return JSONResponse({**skipped, "result": {"persisted": skipped}})

    files = storage.save_uploaded_payload(job_id, [(filename, content)])
    tmp_path = storage.from_relative_path(str(files[0]["relative_path"]))
    result = run_pipeline(tmp_path, api_key=gemini_api_key, persist=True, project_id=project_id)
    return JSONResponse(result)



@router.get("/")
async def list_files(limit: int = 50, offset: int = 0):
    """
    List files in the system.
    """
    return JSONResponse({"items": repo_unified.list_files(limit=limit, offset=offset)})



@router.get("/jobs/{job_id}")
async def get_job(job_id: str):
	job = repo_unified.get_import(job_id)
	if job is None:
		raise HTTPException(status_code=404, detail="Job introuvable.")
	return JSONResponse(job)



@router.get("/jobs")
async def list_jobs(limit: int = 50):
	"""
	List jobs in the system.
	"""
	return JSONResponse({"items": repo_unified.list_imports(limit=limit)})

@router.post("/imports/fournisseur")
async def start_fournisseur_import(
    request: Request,
    file: UploadFile = File(...),
    supplier_name: str | None = Form(None),
    source_url: str | None = Form(None),
):
	"""
	Start a new fournisseur import job.
	"""
	import_id = uuid.uuid4().hex
	filename = Path(file.filename or "upload.bin").name
	content = await file.read()
	duplicate = find_processed_duplicate(content)
	if duplicate:
		return JSONResponse(
			create_skipped_import(
				import_id=import_id,
				import_type="fournisseur",
				file_name=filename,
				existing=duplicate,
			)
		)

	saved = storage.save_uploaded_payload(import_id, [(filename, content)])[0]
	repo_unified.create_import(
		import_id,
		"fournisseur",
		str(saved["file_name"]),
		str(saved["relative_path"]),
		payload={"supplier_name": supplier_name, "source_url": source_url},
	)
	await request.app.state.redis.enqueue_job("import_fournisseur", import_id)
	return JSONResponse({"import_id": import_id, "status": "queued"}, status_code=202)

@router.post("/imports/devise")
async def start_devise_import(
    request: Request,
    file: UploadFile = File(...),
    gemini_api_key: str | None = Form(None),
    project_id: int | None = Form(None),
    pricing_scope: str = Form("historical_quote_ratebook"),
    pricing_kind: str = Form("historical_estimate"),
):
	"""
	Start a new devise import job.
	"""
	if project_id is not None and repo_unified.get_project_summary(project_id) is None:
		raise HTTPException(status_code=404, detail="Dossier cible introuvable.")
	import_id = uuid.uuid4().hex
	filename = Path(file.filename or "upload.bin").name
	content = await file.read()
	duplicate = find_processed_duplicate_for_project(content, project_id)
	if duplicate:
		payload = duplicate_payload(duplicate)
		if payload["status"] == "linked":
			return JSONResponse(
				create_linked_import(
					import_id=import_id,
					import_type="devise",
					file_name=filename,
					existing=duplicate,
				)
			)
		return JSONResponse(
			create_skipped_import(
				import_id=import_id,
				import_type="devise",
				file_name=filename,
				existing=duplicate,
			)
		)

	saved = storage.save_uploaded_payload(import_id, [(filename, content)])[0]
	repo_unified.create_import(
		import_id,
		"devise",
		str(saved["file_name"]),
		str(saved["relative_path"]),
		api_key_used=bool(gemini_api_key),
        payload={
            "api_key": gemini_api_key,
            "project_id": project_id,
            "pricing_scope": pricing_scope,
            "pricing_kind": pricing_kind,
        },
	)
	await request.app.state.redis.enqueue_job("import_devise", import_id)
	return JSONResponse({"import_id": import_id, "status": "queued"}, status_code=202)
