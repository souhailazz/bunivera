from __future__ import annotations

import os
import time
from typing import Any

import httpx


class BackendApiError(RuntimeError):
    """Raised when the backend API returns an error."""


def _base_url() -> str:
    return os.environ.get("DOSSIER_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _format_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if detail:
            return f"{response.status_code}: {detail}"
    return f"{response.status_code}: {response.text.strip()}"


def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    with httpx.Client(base_url=_base_url(), timeout=180.0) as client:
        response = client.request(method=method, url=path, **kwargs)
    if response.status_code >= 400:
        raise BackendApiError(_format_error(response))
    return response


def upload_dossier(uploaded_files: list[object]) -> dict[str, Any]:
    files_payload: list[tuple[str, tuple[str, bytes, str]]] = []
    for uploaded in uploaded_files:
        file_name = str(getattr(uploaded, "name", "upload.bin"))
        content_type = str(getattr(uploaded, "type", "application/octet-stream") or "application/octet-stream")
        if hasattr(uploaded, "getvalue"):
            content = uploaded.getvalue()
        else:
            content = bytes(uploaded.getbuffer())
        files_payload.append(("files", (file_name, content, content_type)))

    response = _request("POST", "/api/v1/dossiers", files=files_payload)
    return response.json()


def create_synthesis_job(
    dossier_id: str,
    selected_pdf_names: list[str],
    provider: str,
    api_key: str | None,
) -> dict[str, Any]:
    payload = {
        "dossier_id": dossier_id,
        "selected_pdf_names": selected_pdf_names,
        "provider": provider,
        "api_key": api_key or None,
    }
    response = _request("POST", "/api/v1/jobs/synthesis", json=payload)
    return response.json()


def create_enrichment_job(
    dossier_id: str,
    bordereau_name: str,
    selected_sheet_names: list[str],
    selected_descriptif_names: list[str],
) -> dict[str, Any]:
    payload = {
        "dossier_id": dossier_id,
        "bordereau_name": bordereau_name,
        "selected_sheet_names": selected_sheet_names,
        "selected_descriptif_names": selected_descriptif_names,
    }
    response = _request("POST", "/api/v1/jobs/enrichment", json=payload)
    return response.json()


def get_job(job_id: str) -> dict[str, Any]:
    response = _request("GET", f"/api/v1/jobs/{job_id}")
    return response.json()


def wait_for_job(job_id: str, timeout_seconds: int = 1800, poll_interval_seconds: float = 1.5) -> dict[str, Any]:
    start = time.monotonic()
    while True:
        job = get_job(job_id)
        status = str(job.get("status") or "")
        if status in {"succeeded", "failed"}:
            return job
        if (time.monotonic() - start) >= timeout_seconds:
            raise BackendApiError(f"Timeout en attente du job {job_id}.")
        time.sleep(poll_interval_seconds)


def download_artifact(artifact_id: str) -> tuple[bytes, str]:
    response = _request("GET", f"/api/v1/artifacts/{artifact_id}")
    mime_type = response.headers.get("content-type", "application/octet-stream")
    return response.content, mime_type
