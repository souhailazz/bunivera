from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.documents import router as documents_router


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(documents_router, prefix="/documents")
    return app


def test_document_source_endpoint_serves_hash_verified_file(monkeypatch, tmp_path: Path):
    source = tmp_path / "cctp.pdf"
    source.write_bytes(b"source-pdf")
    monkeypatch.setattr(
        "app.api.documents.repo_unified.get_document_source_file",
        lambda _id: {
            "path": source,
            "filename": "cctp.pdf",
            "media_type": "application/pdf",
            "file_hash": "abc123",
        },
    )

    response = TestClient(_app()).get("/documents/40/source")

    assert response.status_code == 200
    assert response.content == b"source-pdf"
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.headers["x-bunivera-source-sha256"] == "abc123"


def test_document_source_endpoint_returns_404_when_file_is_not_verified(monkeypatch):
    monkeypatch.setattr("app.api.documents.repo_unified.get_document_source_file", lambda _id: None)

    response = TestClient(_app()).get("/documents/404/source")

    assert response.status_code == 404
