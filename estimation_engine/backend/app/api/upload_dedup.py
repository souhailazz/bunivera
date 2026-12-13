from __future__ import annotations

from typing import Any

from .. import repo_unified


DUPLICATE_REASON = "duplicate_file"


def find_processed_duplicate(content: bytes) -> dict[str, Any] | None:
    return repo_unified.get_processed_file_by_hash(repo_unified.hash_bytes(content))


def find_processed_duplicate_for_project(
    content: bytes,
    project_id: int | None,
) -> dict[str, Any] | None:
    """Resolve a duplicate upload without moving it between dossiers.

    A same-project upload remains a normal skip.  A duplicate tender source
    selected for another project is cloned into that project, reusing the
    immutable file bytes while keeping document, line and review state
    project-local.
    """
    existing = find_processed_duplicate(content)
    if existing is None or project_id is None:
        return existing
    file_hash = repo_unified.hash_bytes(content)
    return repo_unified.clone_processed_document_to_project(file_hash, int(project_id)) or existing


def duplicate_payload(existing: dict[str, Any]) -> dict[str, Any]:
    linked = existing.get("duplicate_action") == "cloned"
    already_linked = existing.get("duplicate_action") == "already_linked"
    if linked:
        return {
            "status": "linked",
            "reason": "duplicate_file_linked",
            "message": "File was already processed; a project-local document copy was linked without re-extraction.",
            "file_id": existing.get("file_id"),
            "document_id": existing.get("document_id"),
            "document_type": existing.get("document_type"),
            "project_id": existing.get("project_id"),
            "line_items": int(existing.get("line_items") or 0),
            "cloned_from_document_id": existing.get("cloned_from_document_id"),
        }
    return {
        "status": "skipped",
        "reason": DUPLICATE_REASON,
        "message": (
            "File was already linked to this project; skipping extraction."
            if already_linked
            else "File was already processed; skipping extraction."
        ),
        "file_id": existing.get("file_id"),
        "document_id": existing.get("document_id"),
        "document_type": existing.get("document_type"),
        "line_items": int(existing.get("line_items") or 0),
        "duplicate_of": {
            "file_id": existing.get("file_id"),
            "original_filename": existing.get("original_filename"),
            "ingestion_status": existing.get("ingestion_status"),
        },
    }


def create_linked_import(
    *,
    import_id: str,
    import_type: str,
    file_name: str,
    existing: dict[str, Any],
) -> dict[str, Any]:
    payload = duplicate_payload(existing)
    repo_unified.create_import(
        import_id,
        import_type,
        file_name,
        relative_path=None,
        payload={"linked": True, "duplicate": payload},
    )
    repo_unified.set_import_success(import_id, rows_imported=payload["line_items"])
    return {"import_id": import_id, **payload}


def create_skipped_import(
    *,
    import_id: str,
    import_type: str,
    file_name: str,
    existing: dict[str, Any],
) -> dict[str, Any]:
    payload = duplicate_payload(existing)
    repo_unified.create_import(
        import_id,
        import_type,
        file_name,
        relative_path=None,
        payload={"skipped": True, "duplicate": payload},
    )
    repo_unified.set_import_skipped(import_id, rows_imported=payload["line_items"])
    return {"import_id": import_id, **payload}
