from __future__ import annotations

import re
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .config import settings


ZIP_EXTENSIONS = {".zip"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify(value: str) -> str:
    compact = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return compact or "upload"


def ensure_storage_layout() -> None:
    (settings.storage_root / "dossiers").mkdir(parents=True, exist_ok=True)
    (settings.storage_root / "exports").mkdir(parents=True, exist_ok=True)


def dossier_root(dossier_id: str) -> Path:
    path = settings.storage_root / "dossiers" / dossier_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def dossier_input_root(dossier_id: str) -> Path:
    path = dossier_root(dossier_id) / "input"
    path.mkdir(parents=True, exist_ok=True)
    return path


def dossier_runs_root(dossier_id: str) -> Path:
    path = dossier_root(dossier_id) / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def exports_root() -> Path:
    path = settings.storage_root / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def to_relative_path(path: Path) -> str:
    return path.resolve().relative_to(settings.storage_root.resolve()).as_posix()


def from_relative_path(relative_path: str) -> Path:
    return (settings.storage_root / relative_path).resolve()


def create_export_archive_path(prefix: str) -> Path:
    timestamp = utc_now_iso().replace(":", "-")
    return exports_root() / f"{slugify(prefix)}-{timestamp}-{uuid.uuid4().hex[:8]}.zip"


def delete_dossier_storage(dossier_id: str) -> None:
    path = settings.storage_root / "dossiers" / dossier_id
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _safe_extract_zip(zip_path: Path, destination: Path) -> None:
    base = destination.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            member_target = destination / member.filename
            resolved = member_target.resolve()
            if base not in resolved.parents and resolved != base:
                continue
            if member.is_dir():
                resolved.mkdir(parents=True, exist_ok=True)
                continue
            resolved.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, resolved.open("wb") as target:
                shutil.copyfileobj(source, target)


def save_uploaded_payload(dossier_id: str, uploaded_payload: list[tuple[str, bytes]]) -> list[dict[str, object]]:
    input_root = dossier_input_root(dossier_id)

    for file_name, content in uploaded_payload:
        clean_name = Path(file_name).name or "upload.bin"
        target = input_root / clean_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

        if target.suffix.lower() in ZIP_EXTENSIONS:
            unzip_target = input_root / slugify(target.stem)
            unzip_target.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(target, unzip_target)

    discovered_files = sorted(path for path in input_root.rglob("*") if path.is_file())
    created_at = utc_now_iso()
    files: list[dict[str, object]] = []
    for path in discovered_files:
        files.append(
            {
                "id": uuid.uuid4().hex,
                "file_name": path.name,
                "relative_path": to_relative_path(path),
                "size_bytes": path.stat().st_size,
                "created_at": created_at,
            }
        )
    return files
