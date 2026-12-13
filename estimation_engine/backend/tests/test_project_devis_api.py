from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.devis import router as devis_router
from app.api.files import router as files_router
from app.api.projects import router as projects_router


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(projects_router, prefix="/projects")
    app.include_router(devis_router, prefix="/devis")
    app.include_router(files_router, prefix="/files")
    return app


def test_projects_endpoint_returns_database_rollups(monkeypatch):
    monkeypatch.setattr(
        "app.api.projects.repo_unified.list_projects",
        lambda **kwargs: [{"project_id": 7, "name": "AO test", "line_item_count": 3}],
    )
    response = TestClient(_app()).get("/projects", params={"limit": 10})

    assert response.status_code == 200
    assert response.json() == {
        "items": [{"project_id": 7, "name": "AO test", "line_item_count": 3}]
    }


def test_project_summary_is_not_fabricated_for_unknown_project(monkeypatch):
    monkeypatch.setattr("app.api.projects.repo_unified.get_project_summary", lambda _id: None)
    response = TestClient(_app()).get("/projects/999/summary")

    assert response.status_code == 404
    assert response.json()["detail"] == "Projet introuvable."


def test_devis_endpoint_returns_real_items_and_total(monkeypatch):
    monkeypatch.setattr(
        "app.api.devis.repo_unified.list_devises",
        lambda **kwargs: [{"id": "d1", "intitule": "BPU test"}],
    )
    monkeypatch.setattr("app.api.devis.repo_unified.count_devises", lambda **kwargs: 1)
    response = TestClient(_app()).get("/devis", params={"q": "BPU"})

    assert response.status_code == 200
    assert response.json() == {
        "items": [{"id": "d1", "intitule": "BPU test"}],
        "total": 1,
    }


def test_devis_lines_returns_404_when_quote_is_missing(monkeypatch):
    monkeypatch.setattr("app.api.devis.repo_unified.get_devise", lambda _id: None)
    response = TestClient(_app()).get("/devis/missing/lignes")

    assert response.status_code == 404
    assert response.json()["detail"] == "Devis introuvable."


def test_devis_lines_returns_quote_and_stored_lines(monkeypatch):
    monkeypatch.setattr(
        "app.api.devis.repo_unified.get_devise",
        lambda _id: {"id": "d1", "intitule": "BPU test"},
    )
    monkeypatch.setattr(
        "app.api.devis.repo_unified.list_devise_lignes",
        lambda *args, **kwargs: [{"designation": "Ciment", "quantite": 10}],
    )
    response = TestClient(_app()).get("/devis/d1/lignes")

    assert response.status_code == 200
    assert response.json() == {
        "devise": {"id": "d1", "intitule": "BPU test"},
        "items": [{"designation": "Ciment", "quantite": 10}],
    }


def test_devis_pricing_approval_requires_traceable_reviewer_reason(monkeypatch):
    monkeypatch.setattr(
        "app.api.devis.repo_unified.approve_devise_for_pricing",
        lambda devise_id, **kwargs: {
            "id": devise_id,
            "pricing_approved": True,
            "pricing_approved_by": kwargs["reviewer_id"],
        },
    )
    response = TestClient(_app()).post(
        "/devis/d1/pricing-approval",
        json={"reviewer_id": "estimator-1", "reason": "Verified against signed quote."},
    )

    assert response.status_code == 200
    assert response.json()["pricing_approved"] is True


def test_devis_pricing_approval_maps_empty_ratebook_to_conflict(monkeypatch):
    def reject(_devise_id, **_kwargs):
        raise ValueError("Le devis ne contient aucun prix unitaire positif à approuver.")

    monkeypatch.setattr("app.api.devis.repo_unified.approve_devise_for_pricing", reject)
    response = TestClient(_app()).post(
        "/devis/d1/pricing-approval",
        json={"reviewer_id": "estimator-1", "reason": "Reviewed."},
    )

    assert response.status_code == 409


def test_devis_pricing_approval_accepts_explicit_ht_validity(monkeypatch):
    captured = {}

    def approve(devise_id, **kwargs):
        captured.update(kwargs)
        return {"id": devise_id, "pricing_approved": True, "tax_basis": "HT"}

    monkeypatch.setattr("app.api.devis.repo_unified.approve_devise_for_pricing", approve)
    response = TestClient(_app()).post(
        "/devis/d1/pricing-approval",
        json={
            "reviewer_id": "estimator-1",
            "reason": "Signed quote reviewed.",
            "tax_basis": "HT",
            "valid_until": "2027-06-30",
            "pricing_scope": "construction_work_ratebook",
            "pricing_kind": "installed_work",
        },
    )

    assert response.status_code == 200
    assert captured["tax_basis"] == "HT"
    assert captured["valid_until"] == "2027-06-30"
    assert captured["pricing_scope"] == "construction_work_ratebook"
    assert captured["pricing_kind"] == "installed_work"


def test_async_devise_import_preserves_work_ratebook_form_fields(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        "app.api.files.repo_unified.get_project_summary",
        lambda _project_id: {"project_id": 7},
    )
    monkeypatch.setattr(
        "app.api.files.find_processed_duplicate_for_project",
        lambda _content, _project_id: None,
    )
    monkeypatch.setattr(
        "app.api.files.storage.save_uploaded_payload",
        lambda _import_id, _files: [{"file_name": "ratebook.xlsx", "relative_path": "ratebook.xlsx"}],
    )

    def create_import(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr("app.api.files.repo_unified.create_import", create_import)

    class FakeRedis:
        async def enqueue_job(self, *args, **kwargs):
            captured["job"] = args

    app = _app()
    app.state.redis = FakeRedis()
    response = TestClient(app).post(
        "/files/imports/devise",
        files={"file": ("ratebook.xlsx", b"not parsed in this contract test", "application/octet-stream")},
        data={
            "project_id": "7",
            "pricing_scope": "construction_work_ratebook",
            "pricing_kind": "installed_work",
        },
    )

    assert response.status_code == 202
    assert captured["kwargs"]["payload"]["project_id"] == 7
    assert captured["kwargs"]["payload"]["pricing_scope"] == "construction_work_ratebook"
    assert captured["kwargs"]["payload"]["pricing_kind"] == "installed_work"
    assert captured["job"][0] == "import_devise"


def test_project_automation_endpoint_surfaces_document_gaps(monkeypatch):
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_automation_snapshot",
        lambda _id: {
            "project": {"project_id": 3},
            "document_types": ["DPGF"],
            "missing_document_types": ["BPU", "CCTP"],
            "duplicates": [],
            "conflicts": [{"normalized_designation": "ciment"}],
        "requirement_duplicates": [],
        "requirement_conflicts": [],
            "requirements": [],
            "line_items": [],
            "documents": [],
            "match_count": 0,
            "latest_estimate": None,
        },
    )
    response = TestClient(_app()).get("/projects/3/automation")

    assert response.status_code == 200
    assert response.json()["missing_document_types"] == ["BPU", "CCTP"]
    assert len(response.json()["conflicts"]) == 1


def test_project_automation_run_endpoint_returns_persisted_pipeline_result(monkeypatch):
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_summary",
        lambda _id: {"project_id": 3},
    )
    monkeypatch.setattr(
        "app.api.projects.repo_unified.run_project_automation",
        lambda project_id, config: {
            "automation_run_id": "run-1",
            "project_id": project_id,
            "status": "completed",
            "fused": {"lignes": [], "sources": []},
            "estimate": {"estimate_id": "estimate-1", "status": "preliminary"},
            "warnings": [],
        },
    )
    response = TestClient(_app()).post(
        "/projects/3/automation/run",
        json={"target_currency": "MAD", "margin_pct": 12.5},
    )

    assert response.status_code == 200
    assert response.json()["automation_run_id"] == "run-1"
    assert response.json()["estimate"]["estimate_id"] == "estimate-1"


def test_latest_project_automation_endpoint_keeps_estimate_summary(monkeypatch):
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_summary",
        lambda _id: {"project_id": 3},
    )
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_latest_project_automation_run",
        lambda _id: {
            "automation_run_id": "run-1",
            "project_id": 3,
            "estimate_summary": {
                "priced_line_count": 1,
                "eligible_line_count": 4,
                "unpriced_reason_counts": {"no_catalogue_match": 3},
            },
        },
    )
    response = TestClient(_app()).get("/projects/3/automation/runs/latest")

    assert response.status_code == 200
    assert response.json()["estimate_summary"]["priced_line_count"] == 1


def test_requirement_review_endpoint_persists_scoped_correction(monkeypatch):
    monkeypatch.setattr(
        "app.api.projects.repo_unified.get_project_summary",
        lambda _id: {"project_id": 3},
    )
    monkeypatch.setattr(
        "app.api.projects.repo_unified.update_project_requirement",
        lambda project_id, requirement_id, **kwargs: {
            "id": requirement_id,
            "project_id": project_id,
            "review_status": "needs_correction",
            "designation": kwargs["changes"]["designation"],
            "estimate_refresh_required": False,
        },
    )
    response = TestClient(_app()).post(
        "/projects/3/requirements/req-1/review",
        json={
            "action": "correct",
            "reviewer_id": "estimator",
            "designation": "Câble corrigé",
            "quantity": 12,
            "unit": "U",
            "reason": "Lecture vérifiée sur la page source",
        },
    )

    assert response.status_code == 200
    assert response.json()["review_status"] == "needs_correction"
    assert response.json()["designation"] == "Câble corrigé"


def test_requirement_review_rejects_unknown_project(monkeypatch):
    monkeypatch.setattr("app.api.projects.repo_unified.get_project_summary", lambda _id: None)
    response = TestClient(_app()).post(
        "/projects/3/requirements/req-1/review",
        json={"action": "approve", "reviewer_id": "estimator"},
    )

    assert response.status_code == 404
