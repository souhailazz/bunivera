from __future__ import annotations

import json
import mimetypes
import traceback
import uuid
from pathlib import Path
from typing import Any

import anyio

from streamlit_dossier_app.app_core.pdf_enrichment import enrich_products_dataframe, export_enriched_excel
from streamlit_dossier_app.app_core.pipeline import (
    create_run_dir,
    detect_bundle,
    extract_bordereau_outputs,
    read_markdown,
    run_dossier_synthesis,
)

from . import repository, storage
from .config import settings


def _ensure_legacy_tasks_enabled() -> None:
    if settings.customer_mode:
        raise RuntimeError("Legacy dossier worker tasks are disabled in customer mode")


def _mime_type_for(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _find_named_paths(paths: list[Path], selected_names: list[str]) -> list[Path]:
    by_name: dict[str, Path] = {}
    for path in paths:
        by_name.setdefault(path.name, path)
    selected: list[Path] = []
    for name in selected_names:
        path = by_name.get(name)
        if path is not None:
            selected.append(path)
    return selected


def _run_synthesis_sync(payload: dict[str, Any]) -> dict[str, Any]:
    dossier_id = str(payload["dossier_id"])
    provider = str(payload.get("provider") or "gemini")
    api_key = payload.get("api_key")
    selected_pdf_names = [str(name) for name in payload.get("selected_pdf_names") or []]

    input_root = storage.dossier_input_root(dossier_id)
    bundle = detect_bundle(input_root)
    selected_pdf_paths = _find_named_paths(bundle.pdf_files, selected_pdf_names)
    if not selected_pdf_paths:
        raise ValueError("Aucun PDF valide n'a ete selectionne pour la synthese.")

    runs_root = storage.dossier_runs_root(dossier_id)
    outputs = run_dossier_synthesis(
        pdf_paths=selected_pdf_paths,
        workspace_root=runs_root,
        provider=provider,
        api_key=api_key,
    )

    identite_markdown = read_markdown(outputs.identite_path)
    synthese_markdown = read_markdown(outputs.synthese_path)

    return {
        "provider_used": provider,
        "stdout": outputs.stdout,
        "stderr": outputs.stderr,
        "identite_markdown": identite_markdown,
        "synthese_markdown": synthese_markdown,
        "identite_path": str(outputs.identite_path),
        "synthese_path": str(outputs.synthese_path),
    }


def _run_enrichment_sync(payload: dict[str, Any]) -> dict[str, Any]:
    dossier_id = str(payload["dossier_id"])
    bordereau_name = str(payload["bordereau_name"])
    selected_sheet_names = [str(name) for name in payload.get("selected_sheet_names") or []]
    selected_descriptif_names = [str(name) for name in payload.get("selected_descriptif_names") or []]

    input_root = storage.dossier_input_root(dossier_id)
    bundle = detect_bundle(input_root)

    excel_by_name: dict[str, Path] = {}
    for path in bundle.excel_files:
        excel_by_name.setdefault(path.name, path)

    selected_excel = excel_by_name.get(bordereau_name)
    if selected_excel is None:
        raise ValueError("Le bordereau selectionne est introuvable dans le dossier.")

    descriptif_paths = _find_named_paths(bundle.pdf_files, selected_descriptif_names)
    if not descriptif_paths:
        raise ValueError("Selectionne au moins un descriptif PDF pour l'enrichissement.")

    runs_root = storage.dossier_runs_root(dossier_id)
    bord_outputs = extract_bordereau_outputs(
        excel_path=selected_excel,
        workspace_root=runs_root,
        selected_sheets=selected_sheet_names,
    )

    enriched_df = enrich_products_dataframe(bord_outputs.products_df, descriptif_paths)
    enrich_dir = create_run_dir(runs_root, "enrichment")
    excel_path = export_enriched_excel(enriched_df, enrich_dir / "produits_enrichis.xlsx")
    csv_path = enrich_dir / "produits_enrichis.csv"
    txt_path = enrich_dir / "produits_enrichis.txt"

    enriched_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    enriched_df["product_name"].dropna().to_csv(txt_path, index=False, header=False, encoding="utf-8-sig")

    preview = enriched_df.head(50).to_dict(orient="records")

    return {
        "preview": preview,
        "excel_path": str(excel_path),
        "csv_path": str(csv_path),
        "txt_path": str(txt_path),
    }


def _create_artifact(job_id: str, dossier_id: str, kind: str, file_path: Path) -> dict[str, Any]:
    artifact_id = uuid.uuid4().hex
    return repository.create_artifact(
        artifact_id=artifact_id,
        job_id=job_id,
        dossier_id=dossier_id,
        kind=kind,
        file_name=file_path.name,
        mime_type=_mime_type_for(file_path),
        relative_path=storage.to_relative_path(file_path),
        size_bytes=file_path.stat().st_size,
    )


async def run_synthesis(_ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    _ensure_legacy_tasks_enabled()
    job = repository.get_job(job_id)
    if job is None:
        raise RuntimeError(f"Job introuvable: {job_id}")

    repository.set_job_running(job_id)
    payload = json.loads(job["payload_json"])
    dossier_id = str(job["dossier_id"])

    try:
        result = await anyio.to_thread.run_sync(_run_synthesis_sync, payload)

        identite_path = Path(result.pop("identite_path"))
        synthese_path = Path(result.pop("synthese_path"))

        identite_artifact = _create_artifact(job_id, dossier_id, "identite", identite_path)
        synthese_artifact = _create_artifact(job_id, dossier_id, "synthese", synthese_path)

        result["artifacts"] = [
            {
                "id": identite_artifact["id"],
                "kind": identite_artifact["kind"],
                "file_name": identite_artifact["file_name"],
                "mime_type": identite_artifact["mime_type"],
                "size_bytes": int(identite_artifact["size_bytes"]),
            },
            {
                "id": synthese_artifact["id"],
                "kind": synthese_artifact["kind"],
                "file_name": synthese_artifact["file_name"],
                "mime_type": synthese_artifact["mime_type"],
                "size_bytes": int(synthese_artifact["size_bytes"]),
            },
        ]

        repository.set_job_success(job_id, result)
        return result
    except Exception as exc:
        error_text = f"{exc}\n\n{traceback.format_exc()}"
        repository.set_job_failed(job_id, error_text)
        raise


async def run_enrichment(_ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    _ensure_legacy_tasks_enabled()
    job = repository.get_job(job_id)
    if job is None:
        raise RuntimeError(f"Job introuvable: {job_id}")

    repository.set_job_running(job_id)
    payload = json.loads(job["payload_json"])
    dossier_id = str(job["dossier_id"])

    try:
        result = await anyio.to_thread.run_sync(_run_enrichment_sync, payload)

        excel_path = Path(result.pop("excel_path"))
        csv_path = Path(result.pop("csv_path"))
        txt_path = Path(result.pop("txt_path"))

        excel_artifact = _create_artifact(job_id, dossier_id, "excel", excel_path)
        csv_artifact = _create_artifact(job_id, dossier_id, "csv", csv_path)
        txt_artifact = _create_artifact(job_id, dossier_id, "txt", txt_path)

        result["artifacts"] = [
            {
                "id": excel_artifact["id"],
                "kind": excel_artifact["kind"],
                "file_name": excel_artifact["file_name"],
                "mime_type": excel_artifact["mime_type"],
                "size_bytes": int(excel_artifact["size_bytes"]),
            },
            {
                "id": csv_artifact["id"],
                "kind": csv_artifact["kind"],
                "file_name": csv_artifact["file_name"],
                "mime_type": csv_artifact["mime_type"],
                "size_bytes": int(csv_artifact["size_bytes"]),
            },
            {
                "id": txt_artifact["id"],
                "kind": txt_artifact["kind"],
                "file_name": txt_artifact["file_name"],
                "mime_type": txt_artifact["mime_type"],
                "size_bytes": int(txt_artifact["size_bytes"]),
            },
        ]

        repository.set_job_success(job_id, result)
        return result
    except Exception as exc:
        error_text = f"{exc}\n\n{traceback.format_exc()}"
        repository.set_job_failed(job_id, error_text)
        raise
