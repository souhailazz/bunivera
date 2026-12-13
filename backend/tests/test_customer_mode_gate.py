from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from starlette.requests import Request
from starlette.responses import Response


def _request(path: str, method: str = "GET") -> Request:
    return Request({
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    })


@pytest.mark.parametrize("path", [
    "/api/v1/projects",
    "/api/v1/jobs/abc",
    "/api/v1/artifacts/abc",
    "/docs",
    "/redoc",
    "/openapi.json",
])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_customer_mode_denies_legacy_dossier_api_and_schema(path, method, monkeypatch):
    from backend.app import main

    monkeypatch.setattr(main, "settings", replace(main.settings, customer_mode=True))
    downstream_called = False

    async def downstream(_request):
        nonlocal downstream_called
        downstream_called = True
        return Response(status_code=204)

    response = asyncio.run(main.block_legacy_api_in_customer_mode(
        _request(path, method), downstream,
    ))

    assert response.status_code == 404
    assert not downstream_called


def test_customer_mode_keeps_health_and_unrelated_static_paths_available(monkeypatch):
    from backend.app import main

    monkeypatch.setattr(main, "settings", replace(main.settings, customer_mode=True))

    async def downstream(_request):
        return Response(status_code=204)

    for path in ("/healthz", "/favicon.ico"):
        response = asyncio.run(main.block_legacy_api_in_customer_mode(_request(path), downstream))
        assert response.status_code == 204


@pytest.mark.parametrize("task_name", ["run_synthesis", "run_enrichment"])
def test_customer_mode_rejects_legacy_jobs_without_loading_dossier(task_name, monkeypatch):
    from backend.app import tasks

    monkeypatch.setattr(tasks, "settings", replace(tasks.settings, customer_mode=True))
    def get_job(_job_id):
        raise AssertionError("legacy task must not read job or dossier data in customer mode")

    monkeypatch.setattr(tasks.repository, "get_job", get_job)

    with pytest.raises(RuntimeError, match="disabled in customer mode"):
        asyncio.run(getattr(tasks, task_name)({}, "queued-legacy-job"))


def test_customer_mode_unregisters_legacy_dossier_worker_functions(monkeypatch):
    from backend.app import worker

    assert worker.configured_worker_functions(False) == [worker.run_synthesis, worker.run_enrichment]
    assert worker.configured_worker_functions(True) == []


def test_customer_mode_environment_parser_is_strict(monkeypatch):
    from backend.app.config import _env_bool

    monkeypatch.setenv("CUSTOMER_MODE", "false")
    assert _env_bool("CUSTOMER_MODE") is False
    monkeypatch.setenv("CUSTOMER_MODE", "yes")
    assert _env_bool("CUSTOMER_MODE") is True
    monkeypatch.setenv("CUSTOMER_MODE", "sometimes")
    with pytest.raises(ValueError, match="CUSTOMER_MODE must be a boolean"):
        _env_bool("CUSTOMER_MODE")
