# Bunivera Estimation Engine

This directory contains Bunivera's estimation, matching, and customer knowledge engine.

The document intake API remains at the repository root. The estimation engine has its own backend package, Docker setup, persistent storage, and workspace frontend.

## Structure

- `backend/` - FastAPI backend, ARQ worker, PostgreSQL schema, import tasks, and extractors.
- `docker/` - Docker image definitions for the Bunivera estimation services.
- `docker-compose.yml` - Local Bunivera estimation stack with PostgreSQL, Redis, API, worker, and persistent volumes.
- `frontend/` - Static Bunivera knowledge workspace.

## Run With Docker

```powershell
cd estimation_engine
docker compose up --build
```

API health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/healthz
```

Configure PostgreSQL and application URLs from the repository-root `.env.example`.
Copy it to `.env`, replace the example password, and keep `DATABASE_URL` aligned
with the configured database user, password, host and database name. Never use
example credentials outside an isolated local test environment.

## Run Backend Locally

```powershell
cd estimation_engine/backend
py -3.13 -m pip install -r requirements.txt
set DATABASE_URL=postgresql://bunivera_app:YOUR_URL_ENCODED_PASSWORD@127.0.0.1:5433/bunivera
py -3.13 -m uvicorn app.main:app --reload --port 8001
```

The worker needs Redis:

```powershell
py -3.13 -m arq app.worker.WorkerSettings
```

By default the estimation engine writes uploaded/runtime files to `estimation_engine/backend_data/`; structured data lives in PostgreSQL.

## Local Ollama Provider

For normal local development, Bunivera can run without Groq:

```powershell
ollama pull qwen2.5-coder:7b
ollama pull qwen2.5-coder:14b
ollama pull gemma3:12b
ollama pull bge-m3
```

Recommended local environment:

```powershell
set LLM_PROVIDER=ollama
set OLLAMA_BASE_URL=http://127.0.0.1:11434
set LOCAL_CODE_MODEL=qwen2.5-coder:7b
set LOCAL_CODE_HEAVY_MODEL=qwen2.5-coder:14b
set LOCAL_CHAT_MODEL=gemma3:12b
set LOCAL_EMBEDDING_MODEL=bge-m3
```

Usage:

```powershell
Invoke-RestMethod -Method Post "http://127.0.0.1:8001/api/v1/chat/recommendations" `
  -ContentType "application/json" `
  -Body '{"message":"je cherche une pompe de circulation 1000 m3/h","limit":5}'

Invoke-RestMethod -Method Post "http://127.0.0.1:8001/api/v1/diagrams/a4" `
  -ContentType "application/json" `
  -Body '{"title":"Flux qualité","format":"mermaid","prompt":"upload document, validation specs, search index"}'
```

Local defaults use temperature `0.0` for structured extraction/JSON, `0.1` for chat/code/diagram generation, and context size `8192`.

## Data Quality Maintenance

Run schema creation/migrations from the backend package:

```powershell
cd estimation_engine/backend
py -3.13 -c "from app.db import init_db; from app.db_unified import init_db_unified; init_db(); init_db_unified()"
```

Revalidate old extracted specs and quarantine rejected values:

```powershell
py -3.13 -m app.scripts.revalidate_specs --dry-run
py -3.13 -m app.scripts.revalidate_specs --apply
```

Clear and rebuild product search rows from trusted specs only:

```powershell
py -3.13 -m app.scripts.reindex_products --dry-run --clear-existing
py -3.13 -m app.scripts.reindex_products --apply --clear-existing
```

The same rebuild is exposed through the API:

```powershell
Invoke-RestMethod -Method Post "http://127.0.0.1:8001/api/v1/search/reindex?dry_run=true"
Invoke-RestMethod -Method Post "http://127.0.0.1:8001/api/v1/search/reindex?clear_existing=true"
Invoke-RestMethod "http://127.0.0.1:8001/api/v1/quality/summary"
```

Active verification commands:

```powershell
cd estimation_engine/backend
py -3.13 -m compileall app
py -3.13 -m pytest tests

cd ../../frontend_web
npm run typecheck

cd ..
py -3.13 -m pytest
```
