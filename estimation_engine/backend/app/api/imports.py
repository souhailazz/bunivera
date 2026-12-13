from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from .. import repo_unified, storage
from .upload_dedup import (
    create_linked_import,
    create_skipped_import,
    duplicate_payload,
    find_processed_duplicate,
    find_processed_duplicate_for_project,
)

router = APIRouter()


@router.get("/")
async def list_imports(import_type: str | None = None, limit: int = 50):
    return JSONResponse({"items": repo_unified.list_imports(import_type=import_type, limit=limit)})


@router.get("/jobs/{job_id}")
async def get_job(job_id: str):
    job = repo_unified.get_import(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job introuvable.")
    return JSONResponse(job)


@router.post("/fournisseur")
async def start_fournisseur_import(
    request: Request,
    file: UploadFile = File(...),
    supplier_name: str | None = Form(None),
    source_url: str | None = Form(None),
):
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

    saved = storage.save_uploaded_payload(
        import_id,
        [(filename, content)],
    )[0]
    repo_unified.create_import(
        import_id,
        "fournisseur",
        str(saved["file_name"]),
        str(saved["relative_path"]),
        payload={"supplier_name": supplier_name, "source_url": source_url},
    )
    await request.app.state.redis.enqueue_job("import_fournisseur", import_id)
    return JSONResponse({"import_id": import_id, "status": "queued"}, status_code=202)


@router.post("/devise")
async def start_devise_import(
    request: Request,
    file: UploadFile = File(...),
    gemini_api_key: str | None = Form(None),
    project_id: int | None = Form(None),
    source_url: str | None = Form(None),
    pricing_scope: str = Form("historical_quote_ratebook"),
    pricing_kind: str = Form("historical_estimate"),
):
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

    saved = storage.save_uploaded_payload(
        import_id,
        [(filename, content)],
    )[0]
    repo_unified.create_import(
        import_id,
        "devise",
        str(saved["file_name"]),
        str(saved["relative_path"]),
        api_key_used=bool(gemini_api_key),
        payload={
            "api_key": gemini_api_key,
            "project_id": project_id,
            "source_url": source_url,
            "pricing_scope": pricing_scope,
            "pricing_kind": pricing_kind,
        },
    )
    await request.app.state.redis.enqueue_job("import_devise", import_id)
    return JSONResponse({"import_id": import_id, "status": "queued"}, status_code=202)
