from types import SimpleNamespace

from app.pipeline import orchestrator


def test_optional_llm_failure_does_not_discard_deterministic_pipeline(monkeypatch, tmp_path):
    source = tmp_path / "dossier.xlsx"
    source.write_bytes(b"placeholder")

    classification = SimpleNamespace(
        kind="excel",
        to_dict=lambda: {"kind": "excel", "extension": ".xlsx"},
    )
    monkeypatch.setattr(orchestrator, "classify_file", lambda _path: classification)
    monkeypatch.setattr(
        orchestrator,
        "extract_data",
        lambda *_args, **_kwargs: {"devis": {}, "lignes": []},
    )
    monkeypatch.setattr(
        orchestrator,
        "score_confidence",
        lambda value: {**value, "confidence": 0.8},
    )
    monkeypatch.setattr(orchestrator, "fuse_documents", lambda _items: {})

    class BrokenLocalModel:
        base_url = "http://offline-model"

        def generate(self, *_args, **_kwargs):
            raise RuntimeError("local model unavailable")

    monkeypatch.setattr(
        orchestrator,
        "build_structured_service",
        lambda **_kwargs: BrokenLocalModel(),
    )

    result = orchestrator.run_pipeline(source, persist=False)

    assert result["summary"] == ""
    assert result["summary_error"] == "local model unavailable"
    assert result["extracted"]["confidence"] == 0.8


def test_persist_pipeline_result_keeps_explicit_dossier_assignment(monkeypatch, tmp_path):
    source = tmp_path / "cctp.xlsx"
    source.write_bytes(b"placeholder")
    captured = {}

    monkeypatch.setattr(
        orchestrator.repo_unified,
        "upsert_file_record",
        lambda *_args, **_kwargs: 11,
    )
    monkeypatch.setattr(orchestrator.repo_unified, "start_ingestion_run", lambda *_args, **_kwargs: 12)
    monkeypatch.setattr(
        orchestrator.repo_unified,
        "persist_document_from_devise",
        lambda **kwargs: captured.update(kwargs) or {"file_id": 11, "document_id": 13, "line_items": 0},
    )
    monkeypatch.setattr(orchestrator.repo_unified, "finish_ingestion_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(orchestrator.repo_unified, "update_file_ingestion", lambda *_args, **_kwargs: None)

    orchestrator.persist_pipeline_result(
        source,
        {"devis": {}, "lignes": [], "confidence": 0.8},
        project_id=27,
    )

    assert captured["project_id"] == 27


def test_persisted_project_upload_runs_dossier_automation(monkeypatch, tmp_path):
    source = tmp_path / "bpu.xlsx"
    source.write_bytes(b"placeholder")
    classification = SimpleNamespace(
        kind="excel",
        to_dict=lambda: {"kind": "excel", "extension": ".xlsx"},
    )
    monkeypatch.setattr(orchestrator, "classify_file", lambda _path: classification)
    monkeypatch.setattr(
        orchestrator,
        "extract_data",
        lambda *_args, **_kwargs: {
            "devis": {"currency": "MAD"},
            "lignes": [{"designation": "Béton", "quantite": 1, "unite": "M3"}],
        },
    )
    monkeypatch.setattr(
        orchestrator,
        "score_confidence",
        lambda value: {**value, "confidence": 0.9},
    )
    monkeypatch.setattr(orchestrator, "fuse_documents", lambda _items: {})
    monkeypatch.setattr(
        orchestrator,
        "build_structured_service",
        lambda **_kwargs: SimpleNamespace(api_key=None, base_url=None),
    )
    monkeypatch.setattr(
        orchestrator,
        "persist_pipeline_result",
        lambda *_args, **_kwargs: {"document_id": 13, "file_id": 11, "line_items": 1},
    )
    monkeypatch.setattr(
        orchestrator,
        "persist_cps_requirements_for_result",
        lambda *_args, **_kwargs: {"requirements": 1, "matches": 1},
    )
    monkeypatch.setattr(orchestrator.repo_unified, "get_document_project_id", lambda _id: 27)
    calls = {}

    def run_automation(project_id, *, config):
        calls["project_id"] = project_id
        calls["target_currency"] = config.target_currency
        return {"automation_run_id": "run-1", "estimate": {"estimate_id": "estimate-1"}}

    monkeypatch.setattr(orchestrator.repo_unified, "run_project_automation", run_automation)

    result = orchestrator.run_pipeline(source, persist=True, project_id=27)

    assert calls == {"project_id": 27, "target_currency": "MAD"}
    assert result["automation"]["automation_run_id"] == "run-1"
    assert result["estimate"]["estimate_id"] == "estimate-1"
