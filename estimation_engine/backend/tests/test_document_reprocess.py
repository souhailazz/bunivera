import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import projects


def _sha(value: str = "a") -> str:
    return value * 64


def test_reprocess_request_requires_sha256_and_explicit_confirmation():
    with pytest.raises(ValidationError):
        projects.DocumentReprocessRequest(expected_source_sha256="short", confirm=True)

    request = projects.DocumentReprocessRequest(expected_source_sha256=_sha(), confirm=False)
    assert request.confirm is False


def test_reprocess_route_refuses_without_confirmation(monkeypatch):
    request = projects.DocumentReprocessRequest(expected_source_sha256=_sha(), confirm=False)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(projects.reprocess_project_document(22, 57, request))

    assert exc.value.status_code == 422
    assert "confirm=true" in str(exc.value.detail)


def test_reprocess_plan_does_not_expose_resolved_path(monkeypatch):
    monkeypatch.setattr(
        projects.repo_unified,
        "get_document_reprocess_info",
        lambda project_id, document_id: {
            "project_id": project_id,
            "document_id": document_id,
            "file_hash": _sha("b"),
            "path": Path("C:/private/source.xls"),
            "protected": False,
            "protection_reasons": [],
        },
    )

    response = asyncio.run(projects.get_project_document_reprocess_plan(22, 57))
    payload = json.loads(response.body)

    assert payload["document_id"] == 57
    assert "path" not in payload


def test_reprocess_route_passes_explicit_hash_and_returns_result(monkeypatch):
    captured = {}

    def fake_reprocess(project_id, document_id, *, expected_source_sha256):
        captured.update(
            {
                "project_id": project_id,
                "document_id": document_id,
                "expected_source_sha256": expected_source_sha256,
            }
        )
        return {
            "project_id": project_id,
            "document_id": 99,
            "source_document_id": document_id,
            "source_sha256": expected_source_sha256,
            "raw_rows": 82,
            "persisted_rows": 79,
        }

    monkeypatch.setattr(projects.repo_unified, "reprocess_excel_document", fake_reprocess)
    request = projects.DocumentReprocessRequest(expected_source_sha256=_sha("c"), confirm=True)

    response = asyncio.run(projects.reprocess_project_document(22, 57, request))
    payload = json.loads(response.body)

    assert captured == {
        "project_id": 22,
        "document_id": 57,
        "expected_source_sha256": _sha("c"),
    }
    assert payload["persisted_rows"] == 79
