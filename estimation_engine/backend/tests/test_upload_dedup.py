import hashlib

from app.api import upload_dedup


def test_find_processed_duplicate_uses_content_hash(monkeypatch):
    seen = {}

    def fake_lookup(file_hash):
        seen["file_hash"] = file_hash
        return {"file_id": 12, "document_id": 34, "document_type": "quote", "line_items": 5}

    monkeypatch.setattr(upload_dedup.repo_unified, "get_processed_file_by_hash", fake_lookup)

    duplicate = upload_dedup.find_processed_duplicate(b"same content")

    assert seen["file_hash"] == hashlib.sha256(b"same content").hexdigest()
    assert duplicate["file_id"] == 12


def test_duplicate_payload_marks_upload_as_skipped():
    payload = upload_dedup.duplicate_payload(
        {
            "file_id": 12,
            "document_id": 34,
            "document_type": "quote",
            "line_items": 5,
            "original_filename": "quote.pdf",
            "ingestion_status": "parsed",
        }
    )

    assert payload["status"] == "skipped"
    assert payload["reason"] == "duplicate_file"
    assert payload["file_id"] == 12
    assert payload["document_id"] == 34
    assert payload["line_items"] == 5
    assert payload["duplicate_of"]["original_filename"] == "quote.pdf"


def test_duplicate_for_other_project_uses_project_local_clone(monkeypatch):
    calls = {}
    existing = {
        "file_id": 12,
        "document_id": 34,
        "document_type": "BPU",
        "line_items": 5,
    }

    monkeypatch.setattr(upload_dedup, "find_processed_duplicate", lambda _content: existing)
    monkeypatch.setattr(upload_dedup.repo_unified, "hash_bytes", lambda _content: "hash-1")

    def fake_clone(file_hash, project_id):
        calls["args"] = (file_hash, project_id)
        return {
            **existing,
            "document_id": 99,
            "project_id": project_id,
            "line_items": 5,
            "duplicate_action": "cloned",
            "cloned_from_document_id": 34,
        }

    monkeypatch.setattr(upload_dedup.repo_unified, "clone_processed_document_to_project", fake_clone)

    linked = upload_dedup.find_processed_duplicate_for_project(b"same content", 7)

    assert calls["args"] == ("hash-1", 7)
    assert linked["duplicate_action"] == "cloned"
    assert linked["document_id"] == 99


def test_duplicate_payload_marks_project_clone_as_linked():
    payload = upload_dedup.duplicate_payload(
        {
            "file_id": 12,
            "document_id": 99,
            "document_type": "BPU",
            "project_id": 7,
            "line_items": 5,
            "duplicate_action": "cloned",
            "cloned_from_document_id": 34,
        }
    )

    assert payload["status"] == "linked"
    assert payload["reason"] == "duplicate_file_linked"
    assert payload["project_id"] == 7
    assert payload["cloned_from_document_id"] == 34
