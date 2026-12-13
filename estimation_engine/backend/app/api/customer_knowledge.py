"""Customer-owned knowledge API. Never reads legacy global commercial tables."""
from __future__ import annotations

import io
import base64
import hashlib
import json
import mimetypes
import secrets
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Cookie, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response, StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, Field, SecretStr

from .. import customer_knowledge as kb
from ..pipeline.estimation import EstimateConfig, build_preliminary_estimate

router = APIRouter()
_SESSION_COOKIE = "bunivera_session"
_SESSION_LIFETIME_SECONDS = 43_200


def current_principal(
    request: Request,
    x_customer_key: str | None = Header(default=None),
    x_csrf_token: str | None = Header(default=None),
    session_token: str | None = Cookie(default=None, alias=_SESSION_COOKIE),
) -> kb.CustomerPrincipal:
    principal = kb.principal_for_key(x_customer_key)
    if principal:
        return principal
    session = kb.principal_for_session(session_token)
    if session:
        principal, expected_csrf = session
        if request.method.upper() not in {"GET", "HEAD", "OPTIONS"} and not secrets.compare_digest(x_csrf_token or "", expected_csrf):
            raise HTTPException(status_code=403, detail="Valid CSRF token required for browser session")
        return principal
    raise HTTPException(status_code=401, detail="Customer knowledge credentials required")


def current_tenant(principal: kb.CustomerPrincipal = Depends(current_principal)) -> str:
    return principal.tenant_id


def require_roles(*roles: str):
    def dependency(principal: kb.CustomerPrincipal = Depends(current_principal)):
        if principal.role not in roles:
            raise HTTPException(status_code=403, detail="Organization role does not permit this action")
        return principal
    return dependency


def _require_secure_connector_transport(request: Request) -> None:
    host = (request.url.hostname or "").lower()
    local_hosts = {"localhost", "127.0.0.1", "::1", "testserver"}
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    if host not in local_hosts and request.url.scheme != "https" and forwarded_proto != "https":
        raise HTTPException(status_code=400, detail="Connector credentials require HTTPS transport")


def _validate_connector_field_map(field_map: dict[str, str]) -> None:
    if not field_map or "designation" not in field_map or any(
        key not in kb.ALIASES or not isinstance(header, str) or not header.strip()
        for key, header in field_map.items()
    ):
        raise HTTPException(status_code=422, detail="Field map must map a source designation and only supported fields")


class OdooConnectionRequest(BaseModel):
    connector_key: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    base_url: str = Field(min_length=8, max_length=500)
    database: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=320)
    api_key: SecretStr
    cursor: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=500, ge=1, le=500)


class RestConnectionRequest(BaseModel):
    connector_key: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    endpoint: str = Field(min_length=8, max_length=2000)
    bearer_token: SecretStr | None = None
    kind: Literal["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"]
    field_map: dict[str, str] = Field(min_length=1, max_length=30)
    cursor_parameter: str = Field(default="modified_after", min_length=1, max_length=64, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    record_id_field: str = Field(default="id", min_length=1, max_length=128, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    cursor: str | None = Field(default=None, max_length=2000)


class SqlConnectionRequest(BaseModel):
    connector_key: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    dsn: SecretStr
    view: str = Field(min_length=3, max_length=200)
    updated_at_column: str = Field(min_length=1, max_length=100)
    primary_key_column: str = Field(min_length=1, max_length=100)
    kind: Literal["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"]
    field_map: dict[str, str] = Field(min_length=1, max_length=30)
    cursor: str | None = Field(default=None, max_length=2000)
    limit: int = Field(default=500, ge=1, le=1000)


class ConnectorScheduleRequest(BaseModel):
    interval_minutes: int | None = Field(default=None, ge=1, le=1440)


@router.post("/connectors/odoo/test")
def test_odoo_connection(
    request: Request,
    body: OdooConnectionRequest,
    _principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.odoo_readonly import OdooReadOnlyConnector

    try:
        connector = OdooReadOnlyConnector(
            body.base_url, body.database, body.username, body.api_key.get_secret_value(),
        )
        connector.test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="Odoo connection failed; check the approved host, credentials and read-only access") from None
    return {"connector_type": "odoo", "status": "connected", "read_only": True}


@router.post("/connectors/odoo/sync")
def sync_odoo_connection(
    request: Request,
    body: OdooConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.odoo_readonly import OdooReadOnlyConnector

    cursor_in = body.cursor
    try:
        connector = OdooReadOnlyConnector(
            body.base_url, body.database, body.username, body.api_key.get_secret_value(),
        )
        cursor_in = _prepare_connector_sync(principal.tenant_id, body.connector_key, "odoo", connector.base_url, "supplier_catalogue", body.cursor)
        if hasattr(connector, "sync_customer_data"):
            result = connector.sync_customer_data(principal.tenant_id, cursor=cursor_in, limit=body.limit, connector_key=body.connector_key)
        else:
            result = connector.sync_vendor_prices(principal.tenant_id, cursor=cursor_in, limit=body.limit, connector_key=body.connector_key)
        return _finish_connector_sync(principal.tenant_id, body.connector_key, "odoo", connector.base_url,
                                      "supplier_catalogue", cursor_in, result)
    except HTTPException:
        raise
    except Exception as exc:
        run_id = kb.record_connector_sync_run(
            principal.tenant_id, connector_key=body.connector_key, connector_type="odoo",
            status="failed", cursor_in=cursor_in, cursor_out=None,
            error_summary=f"Connector failure ({type(exc).__name__})",
        )
        raise HTTPException(status_code=502, detail={"message": "Odoo sync failed; check the approved host, credentials, access and source data", "run_id": run_id}) from None


def _mapping_fingerprint(field_map: dict[str, str] | None, *, connector_options: dict[str, str] | None = None) -> str | None:
    if field_map is None:
        return None
    value = {"field_map": field_map, "connector_options": connector_options} if connector_options else field_map
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _prepare_connector_sync(tenant_id: str, connector_key: str, connector_type: str, source_url: str, kind: str, cursor: str | None, field_map_sha256: str | None = None) -> str | None:
    prior = kb.get_connector_state(tenant_id, connector_key)
    if prior and (prior["connector_type"] != connector_type or prior["source_url"] != source_url or prior["knowledge_kind"] != kind):
        raise HTTPException(status_code=409, detail="Connector label already belongs to a different source; use a new label")
    if prior and prior.get("field_map_sha256") and prior["field_map_sha256"] != field_map_sha256:
        raise HTTPException(status_code=409, detail="Connector field map changed; use a new label to start a fresh synchronization")
    return cursor if cursor is not None else (prior or {}).get("cursor_value")


def _finish_connector_sync(tenant_id: str, connector_key: str, connector_type: str, source_url: str, kind: str, cursor_in: str | None, result: dict, field_map_sha256: str | None = None) -> dict:
    cursor_out = result.get("next_cursor") or cursor_in
    run_id = result.get("run_id") or kb.record_connector_sync_run(
        tenant_id, connector_key=connector_key, connector_type=connector_type,
        status=str(result.get("status") or "completed"), cursor_in=cursor_in, cursor_out=cursor_out,
        rows_seen=int(result.get("rows_seen") or 0), rows_imported=int(result.get("rows_imported") or 0),
        rows_rejected=int(result.get("rows_rejected") or 0),
    )
    if result.get("run_id"):
        kb.annotate_connector_sync_run(tenant_id, run_id, connector_key=connector_key, cursor_in=cursor_in, cursor_out=cursor_out)
    kb.save_connector_state(tenant_id, connector_key=connector_key, connector_type=connector_type,
                            source_url=source_url, kind=kind, cursor=cursor_out, field_map_sha256=field_map_sha256)
    return {**result, "connector_type": connector_type, "connector_key": connector_key,
            "run_id": run_id, "next_cursor": cursor_out}


def _failed_connector_sync(tenant_id: str, connector_key: str, connector_type: str, cursor_in: str | None, exc: Exception) -> str:
    return kb.record_connector_sync_run(
        tenant_id, connector_key=connector_key, connector_type=connector_type, status="failed",
        cursor_in=cursor_in, cursor_out=None, error_summary=f"Connector failure ({type(exc).__name__})",
    )


@router.post("/connectors/rest/test")
def test_rest_connection(
    request: Request,
    body: RestConnectionRequest,
    _principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.rest_readonly import RestReadOnlyConnector

    _validate_connector_field_map(body.field_map)
    try:
        connector = RestReadOnlyConnector(body.endpoint, body.bearer_token.get_secret_value() if body.bearer_token else None)
        checked = connector.test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="REST connection failed; check the approved host, credentials and response format") from None
    return {"connector_type": "rest", "status": "connected", "read_only": True, "sample_count": int(checked.get("sample_count") or 0)}


@router.post("/connectors/rest/sync")
def sync_rest_connection(
    request: Request,
    body: RestConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.rest_readonly import RestReadOnlyConnector

    source_url = body.endpoint.strip()
    mapping_hash = _mapping_fingerprint(
        body.field_map,
        connector_options=(
            {"cursor_parameter": body.cursor_parameter, "record_id_field": body.record_id_field}
            if body.cursor_parameter != "modified_after" or body.record_id_field != "id" else None
        ),
    )
    cursor_in = _prepare_connector_sync(principal.tenant_id, body.connector_key, "rest", source_url, body.kind, body.cursor, mapping_hash)
    try:
        connector = RestReadOnlyConnector(source_url, body.bearer_token.get_secret_value() if body.bearer_token else None)
        _validate_connector_field_map(body.field_map)
        result = connector.sync(principal.tenant_id, field_map=body.field_map, kind=body.kind,
                                cursor=cursor_in, cursor_parameter=body.cursor_parameter,
                                record_id_field=body.record_id_field,
                                connector_key=body.connector_key)
        return _finish_connector_sync(principal.tenant_id, body.connector_key, "rest", connector.endpoint,
                                      body.kind, cursor_in, result, mapping_hash)
    except HTTPException:
        raise
    except Exception as exc:
        run_id = _failed_connector_sync(principal.tenant_id, body.connector_key, "rest", cursor_in, exc)
        raise HTTPException(status_code=502, detail={"message": "REST sync failed; check the approved host, credentials, field map and response", "run_id": run_id}) from None


@router.post("/connectors/sql/test")
def test_sql_connection(
    request: Request,
    body: SqlConnectionRequest,
    _principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.sql_readonly import SqlReadOnlyConnector

    _validate_connector_field_map(body.field_map)
    try:
        connector = SqlReadOnlyConnector(
            body.dsn.get_secret_value(), body.view, field_map=body.field_map,
            updated_at_column=body.updated_at_column, primary_key_column=body.primary_key_column,
        )
        checked = connector.test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="SQL connection failed; check the approved host, TLS, read-only view and field map") from None
    return {"connector_type": "sql", "status": "connected", "read_only": True, "sample_count": int(checked.get("sample_count") or 0)}


@router.post("/connectors/sql/sync")
def sync_sql_connection(
    request: Request,
    body: SqlConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    _require_secure_connector_transport(request)
    from ..connectors.sql_readonly import SqlReadOnlyConnector

    cursor_in = body.cursor
    try:
        _validate_connector_field_map(body.field_map)
        connector = SqlReadOnlyConnector(
            body.dsn.get_secret_value(), body.view, field_map=body.field_map,
            updated_at_column=body.updated_at_column, primary_key_column=body.primary_key_column,
        )
        source_url = connector.source_url
        mapping_hash = _mapping_fingerprint(body.field_map)
        cursor_in = _prepare_connector_sync(principal.tenant_id, body.connector_key, "sql", source_url, body.kind, body.cursor, mapping_hash)
        result = connector.sync(principal.tenant_id, kind=body.kind, cursor=cursor_in,
                                limit=body.limit, connector_key=body.connector_key)
        return _finish_connector_sync(principal.tenant_id, body.connector_key, "sql", source_url,
                                      body.kind, cursor_in, result, mapping_hash)
    except HTTPException:
        raise
    except Exception as exc:
        run_id = _failed_connector_sync(principal.tenant_id, body.connector_key, "sql", cursor_in, exc)
        raise HTTPException(status_code=502, detail={"message": "SQL sync failed; check the approved host, verified TLS, read-only view and field map", "run_id": run_id}) from None


def _save_connector_config(principal: kb.CustomerPrincipal, connector_type: str, connector_key: str, config: dict):
    try:
        saved = kb.store_connector_credentials(
            principal.tenant_id, connector_key=connector_key, connector_type=connector_type,
            config=config, created_by=principal.user_id,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return {"connector_type": connector_type, "connector_key": connector_key,
            "credentials_saved": True, "updated_at": saved["updated_at"]}


@router.post("/connectors/odoo/{connector_key}/credentials")
def save_odoo_credentials(
    connector_key: str, request: Request, body: OdooConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    if connector_key != body.connector_key:
        raise HTTPException(status_code=422, detail="Connector label in path and body must match")
    _require_secure_connector_transport(request)
    from ..connectors.odoo_readonly import OdooReadOnlyConnector
    try:
        OdooReadOnlyConnector(body.base_url, body.database, body.username, body.api_key.get_secret_value()).test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="Odoo connection failed; credentials were not saved") from None
    config = body.model_dump(exclude={"api_key", "cursor"})
    config.update(api_key=body.api_key.get_secret_value(), cursor=None)
    return _save_connector_config(principal, "odoo", connector_key, config)


@router.post("/connectors/rest/{connector_key}/credentials")
def save_rest_credentials(
    connector_key: str, request: Request, body: RestConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    if connector_key != body.connector_key:
        raise HTTPException(status_code=422, detail="Connector label in path and body must match")
    _require_secure_connector_transport(request)
    _validate_connector_field_map(body.field_map)
    from ..connectors.rest_readonly import RestReadOnlyConnector
    try:
        RestReadOnlyConnector(body.endpoint, body.bearer_token.get_secret_value() if body.bearer_token else None).test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="REST connection failed; credentials were not saved") from None
    config = body.model_dump(exclude={"bearer_token", "cursor"})
    config.update(bearer_token=body.bearer_token.get_secret_value() if body.bearer_token else None, cursor=None)
    return _save_connector_config(principal, "rest", connector_key, config)


@router.post("/connectors/sql/{connector_key}/credentials")
def save_sql_credentials(
    connector_key: str, request: Request, body: SqlConnectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    if connector_key != body.connector_key:
        raise HTTPException(status_code=422, detail="Connector label in path and body must match")
    _require_secure_connector_transport(request)
    _validate_connector_field_map(body.field_map)
    from ..connectors.sql_readonly import SqlReadOnlyConnector
    try:
        SqlReadOnlyConnector(
            body.dsn.get_secret_value(), body.view, field_map=body.field_map,
            updated_at_column=body.updated_at_column, primary_key_column=body.primary_key_column,
        ).test_connection()
    except Exception:
        raise HTTPException(status_code=502, detail="SQL connection failed; credentials were not saved") from None
    config = body.model_dump(exclude={"dsn", "cursor"})
    config.update(dsn=body.dsn.get_secret_value(), cursor=None)
    return _save_connector_config(principal, "sql", connector_key, config)


@router.get("/connectors/credentials")
def saved_connector_credentials(principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator"))):
    return {"items": kb.list_connector_credentials(principal.tenant_id)}


@router.delete("/connectors/{connector_type}/{connector_key}/credentials")
def delete_saved_connector_credentials(
    connector_type: Literal["odoo", "rest", "sql"], connector_key: str,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    deleted = kb.delete_connector_credentials(principal.tenant_id, connector_key, connector_type=connector_type)
    if not deleted:
        raise HTTPException(status_code=404, detail="Saved connector credentials not found")
    return Response(status_code=204)


@router.put("/connectors/{connector_type}/{connector_key}/schedule")
def configure_connector_schedule(
    connector_type: Literal["odoo", "rest", "sql"], connector_key: str,
    body: ConnectorScheduleRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    if body.interval_minutes is not None:
        try:
            credentials = kb.get_connector_credentials(principal.tenant_id, connector_key, connector_type=connector_type)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        if credentials is None:
            raise HTTPException(status_code=409, detail="Save and test this connector before scheduling sync")
    try:
        return kb.set_connector_sync_schedule(
            principal.tenant_id, connector_key, connector_type, body.interval_minutes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _load_saved_connector_config(tenant_id: str, connector_type: str, connector_key: str) -> dict:
    try:
        config = kb.get_connector_credentials(tenant_id, connector_key, connector_type=connector_type)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    if not config:
        raise HTTPException(status_code=404, detail="Saved connector credentials not found")
    config["connector_key"] = connector_key
    config["cursor"] = None
    return config


@router.post("/connectors/odoo/{connector_key}/sync-saved")
def sync_saved_odoo_connection(
    connector_key: str, request: Request,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    config = _load_saved_connector_config(principal.tenant_id, "odoo", connector_key)
    try:
        body = OdooConnectionRequest.model_validate(config)
    except Exception:
        raise HTTPException(status_code=422, detail="Saved Odoo connection configuration is invalid") from None
    return sync_odoo_connection(request, body, principal)


@router.post("/connectors/rest/{connector_key}/sync-saved")
def sync_saved_rest_connection(
    connector_key: str, request: Request,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    config = _load_saved_connector_config(principal.tenant_id, "rest", connector_key)
    try:
        body = RestConnectionRequest.model_validate(config)
    except Exception:
        raise HTTPException(status_code=422, detail="Saved REST connection configuration is invalid") from None
    return sync_rest_connection(request, body, principal)


@router.post("/connectors/sql/{connector_key}/sync-saved")
def sync_saved_sql_connection(
    connector_key: str, request: Request,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    config = _load_saved_connector_config(principal.tenant_id, "sql", connector_key)
    try:
        body = SqlConnectionRequest.model_validate(config)
    except Exception:
        raise HTTPException(status_code=422, detail="Saved SQL connection configuration is invalid") from None
    return sync_sql_connection(request, body, principal)


@router.post("/imports/tabular")
async def import_tabular(
    file: UploadFile = File(...),
    kind: Literal["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"] = Form(...),
    field_map: str | None = Form(None),
    supplier_name: str | None = Form(None),
    source_url: str | None = Form(None),
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    try:
        mapping = json.loads(field_map) if field_map else None
        if mapping is not None and (not isinstance(mapping, dict) or any(k not in kb.ALIASES or not isinstance(v, str) for k, v in mapping.items())):
            raise ValueError("field_map must map known fields to header names")
        result = kb.import_tabular(
            principal.tenant_id,
            file.filename or "upload.bin",
            await file.read(10 * 1024 * 1024 + 1),
            kind=kind,
            field_map=mapping,
            supplier_name=supplier_name,
            source_url=source_url,
        )
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(result)


@router.post("/imports/tabular/preview")
async def preview_tabular_import(
    file: UploadFile = File(...),
    kind: Literal["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"] = Form(...),
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "integrator")),
):
    del principal
    try:
        return kb.preview_tabular_mapping(
            file.filename or "upload.bin", await file.read(10 * 1024 * 1024 + 1), kind=kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/items")
def list_items(limit: int = 100, cursor: str | None = None, tenant_id: str = Depends(current_tenant)):
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="limit must be 1..100")
    before = None
    if cursor:
        if len(cursor) > 512:
            raise HTTPException(status_code=422, detail="Invalid item page cursor")
        try:
            padding = "=" * (-len(cursor) % 4)
            payload = json.loads(base64.urlsafe_b64decode(cursor + padding).decode("utf-8"))
            created_at = datetime.fromisoformat(payload["created_at"])
            item_id = payload["item_id"]
            if not isinstance(item_id, str) or not item_id or len(item_id) > 128:
                raise ValueError("invalid cursor item")
            before = (created_at, item_id)
        except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=422, detail="Invalid item page cursor") from None
    rows = kb.list_items(tenant_id, limit=limit + 1, before=before)
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        token = json.dumps({"created_at": str(last["created_at"]), "item_id": last["item_id"]}, separators=(",", ":"))
        next_cursor = base64.urlsafe_b64encode(token.encode("utf-8")).decode("ascii").rstrip("=")
    return {"items": items, "next_cursor": next_cursor}


@router.get("/connection-test")
def connection_test(tenant_id: str = Depends(current_tenant)):
    try:
        with kb.get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(status_code=503, detail="Customer workspace database is unavailable") from None
    return {"status": "connected", "scope": "tenant", "tenant_id": tenant_id}


class CustomerSessionLogin(BaseModel):
    api_key: SecretStr


def _principal_payload(principal: kb.CustomerPrincipal) -> dict:
    return {
        "tenant_id": principal.tenant_id, "user_id": principal.user_id,
        "email": principal.email, "display_name": principal.display_name, "role": principal.role,
    }


@router.post("/auth/session")
def create_browser_session(body: CustomerSessionLogin, request: Request, response: Response):
    _require_secure_connector_transport(request)
    created = kb.create_customer_session(body.api_key.get_secret_value(), lifetime_seconds=_SESSION_LIFETIME_SECONDS)
    if not created:
        raise HTTPException(status_code=401, detail="Invalid or revoked personal access key")
    token, csrf_token, principal = created
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    response.set_cookie(
        _SESSION_COOKIE, token, max_age=_SESSION_LIFETIME_SECONDS,
        path="/api/v1/customer-knowledge", httponly=True, secure=(request.url.scheme == "https" or forwarded_proto == "https"),
        samesite="strict",
    )
    return {**_principal_payload(principal), "csrf_token": csrf_token, "expires_in": _SESSION_LIFETIME_SECONDS}


@router.get("/auth/session")
def read_browser_session(
    principal: kb.CustomerPrincipal = Depends(current_principal),
    session_token: str | None = Cookie(default=None, alias=_SESSION_COOKIE),
):
    session = kb.principal_for_session(session_token)
    if session is None or session[0].user_id != principal.user_id or session[0].tenant_id != principal.tenant_id:
        raise HTTPException(status_code=401, detail="Browser session required")
    return {**_principal_payload(principal), "csrf_token": session[1], "expires_in": _SESSION_LIFETIME_SECONDS}


@router.delete("/auth/session", status_code=204)
def delete_browser_session(
    response: Response,
    session_token: str | None = Cookie(default=None, alias=_SESSION_COOKIE),
    _principal: kb.CustomerPrincipal = Depends(current_principal),
):
    kb.revoke_customer_session(session_token)
    response.delete_cookie(_SESSION_COOKIE, path="/api/v1/customer-knowledge", httponly=True, samesite="strict")


@router.get("/me")
def me(principal: kb.CustomerPrincipal = Depends(current_principal)):
    return _principal_payload(principal)


class MemberCreateRequest(BaseModel):
    email: str = Field(min_length=3,max_length=320)
    display_name: str = Field(min_length=1,max_length=200)
    role: Literal["admin","estimator","reviewer","viewer","integrator"]
    key_name: str = Field(min_length=1,max_length=120)


@router.get("/members")
def members(principal: kb.CustomerPrincipal = Depends(require_roles("owner","admin"))):
    return {"items":kb.list_members(principal.tenant_id)}


@router.post("/members")
def create_member(request: MemberCreateRequest, principal: kb.CustomerPrincipal = Depends(require_roles("owner","admin"))):
    try:
        member,key=kb.create_member_key(principal.tenant_id,email=request.email,display_name=request.display_name,role=request.role,key_name=request.key_name)
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404,detail=str(exc)) from exc
    return {"member":member,"api_key":key,"show_once":True}


@router.delete("/members/{user_id}")
def delete_member(user_id: str, principal: kb.CustomerPrincipal = Depends(require_roles("owner","admin"))):
    if not kb.revoke_member(principal.tenant_id,user_id):
        raise HTTPException(status_code=404,detail="Member not found or cannot be revoked")
    return {"user_id":user_id,"status":"revoked"}


@router.get("/sources")
def sources(tenant_id: str = Depends(current_tenant)):
    return {"items": kb.list_sources(tenant_id)}


@router.get("/sync-runs")
def sync_runs(tenant_id: str = Depends(current_tenant)):
    return {"items": kb.list_sync_runs(tenant_id)}


@router.get("/connectors/trust-policies")
def connector_trust_policy_history(
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
):
    return {"items": kb.list_source_trust_events(principal.tenant_id)}


class SourceTrustPolicyRequest(BaseModel):
    action: Literal["trust", "revoke"]
    knowledge_kind: Literal["supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"]
    reason: str = Field(min_length=3, max_length=2000)


@router.post("/connectors/{connector_type}/{connector_key}/trust-policy")
def set_connector_trust_policy(
    connector_type: Literal["odoo", "rest", "sql"], connector_key: str,
    request: SourceTrustPolicyRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
):
    state = kb.get_connector_state(principal.tenant_id, connector_key)
    if state is None or state["connector_type"] != connector_type:
        raise HTTPException(status_code=404, detail="Synchronized connector not found in this workspace")
    if connector_type != "odoo" and state["knowledge_kind"] != request.knowledge_kind:
        raise HTTPException(status_code=409, detail="Trust policy kind must match the synchronized connector's configured kind")
    try:
        return kb.set_source_trust_policy(
            principal.tenant_id, connector_type=connector_type, connector_key=connector_key,
            knowledge_kind=request.knowledge_kind, action=request.action,
            actor_id=principal.user_id, reason=request.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class ApprovalRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


@router.post("/items/{item_id}/approve")
def approve_item(item_id: str, request: ApprovalRequest, principal: kb.CustomerPrincipal = Depends(require_roles("owner","admin","reviewer"))):
    try:
        approved = kb.approve_item(principal.tenant_id, item_id, reviewer_id=principal.user_id, reason=request.reason)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not approved:
        raise HTTPException(status_code=404, detail="Item not found or not eligible for approval")
    return {"item_id": item_id, "approval_status": "approved"}


class CustomerAliasRequest(BaseModel):
    alias: str = Field(min_length=2, max_length=300)
    reason: str = Field(min_length=3, max_length=2000)


@router.get("/items/{item_id}/aliases")
def customer_item_aliases(item_id: str, tenant_id: str = Depends(current_tenant)):
    aliases = kb.list_customer_item_aliases(tenant_id, item_id)
    if not kb.customer_item_exists(tenant_id, item_id):
        raise HTTPException(status_code=404, detail="Knowledge item not found")
    return {"items": aliases}


@router.post("/items/{item_id}/aliases", status_code=201)
def create_customer_item_alias(
    item_id: str, request: CustomerAliasRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
):
    try:
        return kb.create_customer_item_alias(
            principal.tenant_id, item_id, request.alias,
            reviewer_id=principal.user_id, reason=request.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class DossierCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=240)


class DossierCorrectionRequest(BaseModel):
    designation: str | None = Field(default=None, max_length=4000)
    quantity: Decimal | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, max_length=80)
    reason: str = Field(min_length=1, max_length=2000)


class DossierCorrectionReviewRequest(BaseModel):
    action: Literal["approve", "reject"]
    reason: str = Field(min_length=1, max_length=2000)


@router.post("/dossiers")
def create_dossier(request: DossierCreateRequest, principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "estimator"))):
    try:
        dossier_id = kb.create_customer_dossier(principal.tenant_id, request.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"dossier_id": dossier_id, "name": request.name.strip(), "status": "created"}


@router.post("/dossiers/{dossier_id}/documents")
async def upload_dossier_document(dossier_id: str, file: UploadFile = File(...), principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "estimator"))):
    try:
        result = kb.import_tender_boq(
            principal.tenant_id, file.filename or "upload.bin", await file.read(10 * 1024 * 1024 + 1),
            dossier_id=dossier_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result


@router.get("/dossiers/{dossier_id}")
def get_dossier(dossier_id: str, tenant_id: str = Depends(current_tenant)):
    dossier = kb.get_customer_dossier(tenant_id, dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier not found")
    return dossier


@router.get("/dossiers/{dossier_id}/documents/{document_id}/source")
def get_dossier_source(dossier_id: str, document_id: str, tenant_id: str = Depends(current_tenant)):
    document = kb.get_tender_boq(tenant_id, document_id, include_bytes=True)
    if document is None or document.get("dossier_id") != dossier_id:
        raise HTTPException(status_code=404, detail="Dossier source not found")
    filename = document["source_name"]
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return StreamingResponse(io.BytesIO(document["source_bytes"]), media_type=media_type, headers={
        "Content-Disposition": f'inline; filename="{Path(filename).name}"',
        "X-Bunivera-Source-SHA256": document["source_sha256"],
    })


@router.post("/dossiers/{dossier_id}/lines/{line_key}/corrections")
def correct_dossier_line(
    dossier_id: str, line_key: str, request: DossierCorrectionRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "estimator")),
):
    fields = request.model_dump(mode="json", exclude={"reason"}, exclude_unset=True)
    try:
        return kb.create_dossier_line_correction(
            principal.tenant_id, dossier_id, line_key, changed_by=principal.user_id,
            corrected_fields=fields, reason=request.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/dossiers/{dossier_id}/lines/{line_key}/corrections")
def dossier_line_correction_history(dossier_id: str, line_key: str, tenant_id: str = Depends(current_tenant)):
    history = kb.list_dossier_line_corrections(tenant_id, dossier_id, line_key)
    if history is None:
        raise HTTPException(status_code=404, detail="Dossier line not found")
    return {"items": history}


@router.post("/dossiers/{dossier_id}/lines/{line_key}/corrections/review")
def review_dossier_line_correction(
    dossier_id: str, line_key: str, request: DossierCorrectionReviewRequest,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
):
    try:
        reviewed = kb.review_dossier_line_correction(
            principal.tenant_id, dossier_id, line_key, reviewer_id=principal.user_id,
            action=request.action, reason=request.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if reviewed is None:
        raise HTTPException(status_code=404, detail="Pending line correction not found")
    return reviewed


class MatchRequest(BaseModel):
    designation: str = Field(min_length=1, max_length=4000)
    unit: str | None = Field(default=None, max_length=80)
    scope: Literal["product", "installed_work"] | None = None
    limit: int = Field(default=5, ge=1, le=20)


@router.post("/match")
def match(request: MatchRequest, tenant_id: str = Depends(current_tenant)):
    allowed = (
        {"supplier_catalogue"} if request.scope == "product"
        else {"installed_work_rate"} if request.scope == "installed_work"
        else None
    )
    return {"items": kb.match_items(tenant_id, request.designation, unit=request.unit, limit=request.limit, allowed_kinds=allowed)}


class EstimateLine(BaseModel):
    designation: str = Field(min_length=1, max_length=4000)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(min_length=1, max_length=80)
    scope: Literal["product", "installed_work"]
    source_reference: str | None = None
    line_key: str | None = None
    correction_status: str | None = None
    correction_revision: int | None = None


class EstimateRequest(BaseModel):
    currency: str = Field(default="MAD", min_length=3, max_length=3)
    lines: list[EstimateLine] = Field(min_length=1, max_length=500)


def _preview(
    tenant_id: str,
    request: EstimateRequest,
    *,
    blocked_line_item_ids: set[str] | None = None,
) -> dict:
    currency = request.currency.upper()
    estimate_lines = [
        {
            "line_item_id": line.line_key or f"preview:{index}",
            "designation": line.designation,
            "quantity": line.quantity,
            "unit": line.unit,
            "line_type": "service" if line.scope == "installed_work" else "product",
            "source_reference": line.source_reference,
            "source_file": line.source_reference,
            "line_key": line.line_key,
            "correction_status": line.correction_status or "extracted",
            "correction_revision": line.correction_revision,
        }
        for index, line in enumerate(request.lines, 1)
    ]

    def tenant_matcher(requirement: dict, **_options) -> list[dict]:
        allowed_kinds = {"supplier_catalogue", "historical_quote"}
        if _options.get("include_construction_work_rates"):
            allowed_kinds.update({"installed_work_rate", "labor_rate"})
        matches = kb.match_items(
            tenant_id,
            str(requirement.get("designation") or ""),
            unit=requirement.get("unit"),
            limit=5,
            allowed_kinds=allowed_kinds,
        )
        candidates = []
        for match in matches:
            kind = str(match.get("kind") or "")
            source_type = {
                "supplier_catalogue": "supplier_product",
                "historical_quote": "historical_quote",
                "installed_work_rate": "construction_work_rate",
                "labor_rate": "construction_work_rate",
            }.get(kind)
            if not source_type:
                continue
            # The shared estimator sees a price only after the customer KB's
            # approval, exactness, technical, unit, currency and validity gate.
            price = match.get("price_ht") if match.get("automatic_price_eligible") else None
            price_basis = {
                "supplier_catalogue": "supplier_listed_ht",
                "historical_quote": "historical_quote_ht",
                "installed_work_rate": "installed_work_rate_ht",
                "labor_rate": "labor_rate_ht",
            }[kind]
            source_file = match.get("source_name")
            specifications = match.get("specifications") or {}
            raw = {
                "designation": match.get("designation"),
                "reference": match.get("reference"),
                "specifications": specifications,
                "source_file": source_file,
                "source_row": match.get("source_row"),
                "source_url": match.get("source_url"),
                "validity_date": match.get("valid_until"),
                "price_type": price_basis,
                "work_rate_components": (
                    specifications.get("work_rate_components")
                    or specifications.get("cost_components")
                    if isinstance(specifications, dict)
                    else None
                ),
                "pricing_scope": {
                    "supplier_catalogue": "supplier_catalogue",
                    "historical_quote": "historical_quote_ratebook",
                    "installed_work_rate": "construction_work_ratebook",
                    "labor_rate": "construction_work_ratebook",
                }[kind],
            }
            candidates.append({
                "product_id": match.get("item_id"),
                "supplier_id": None,
                "supplier_name": match.get("supplier_name"),
                "designation": match.get("designation"),
                "reference": match.get("reference"),
                "unit": match.get("unit"),
                "price": price,
                "currency": match.get("currency"),
                "score": match.get("score", 0),
                "match_reasons": match.get("match_reasons") or [],
                "source_type": source_type,
                "pricing_scope": raw["pricing_scope"],
                "raw": raw,
            })
        return candidates

    estimate = build_preliminary_estimate(
        estimate_lines,
        config=EstimateConfig(target_currency=currency),
        matcher=tenant_matcher,
        blocked_line_item_ids=blocked_line_item_ids,
    )
    lines = []
    requested_by_id = {str(line["line_item_id"]): line for line in estimate_lines}
    for index, item in enumerate(estimate["lines"], 1):
        original = requested_by_id.get(str(item.get("line_item_id")), {})
        source_file = item.get("source_file")
        source_row = item.get("source_row")
        alternatives = item.get("candidate_alternatives") or []
        lines.append({
            **item,
            "line": index,
            "unit": item.get("unit_code") or original.get("unit"),
            "scope": original.get("line_type") == "service" and "installed_work" or "product",
            "source_reference": original.get("source_reference"),
            "line_key": original.get("line_key"),
            "correction_status": original.get("correction_status", "extracted"),
            "correction_revision": original.get("correction_revision"),
            "status": item.get("automation_status") or "unresolved",
            "reason": (item.get("warnings") or [None])[0],
            "total_ht": item.get("line_total_ht"),
            "matched_item_id": item.get("product_id"),
            "price_source": source_file,
            "price_source_row": item.get("price_source_row") or (alternatives[0].get("source_row") if alternatives else None),
            "alternatives": alternatives,
        })
    unresolved = max(0, estimate["eligible_line_count"] - estimate["priced_line_count"])
    return {
        **estimate,
        "eligible_lines": estimate["eligible_line_count"],
        "auto_priced_lines": estimate["auto_priced_line_count"],
        "unresolved_lines": unresolved,
        "subtotal_priced_ht": estimate["subtotal_ht"] or 0,
        "full_total_available": unresolved == 0 and estimate["eligible_line_count"] > 0,
        "lines": lines,
    }


@router.post("/estimate/preview")
def estimate_preview(request: EstimateRequest, tenant_id: str = Depends(current_tenant)):
    return _preview(tenant_id, request)


@router.post("/estimate/preview.xlsx")
def estimate_preview_xlsx(request: EstimateRequest, tenant_id: str = Depends(current_tenant)):
    result = _preview(tenant_id, request)
    return _export_xlsx(result)


def _export_xlsx(result: dict):
    def literal(value):
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Preliminary estimate"
    sheet.append(["Line", "Designation", "Quantity", "Unit", "Scope", "Status", "HT unit price", "HT line total", "Source", "Source row", "Tender source reference", "Correction status", "Correction revision"])
    for item in result["lines"]:
        sheet.append([literal(item["line"]), literal(item["designation"]), literal(item["quantity"]), literal(item["unit"]), literal(item["scope"]), literal(item["status"]), literal(item["unit_price_ht"]), literal(item["total_ht"]), literal(item["price_source"]), literal(item["price_source_row"]), literal(item["source_reference"]), literal(item.get("correction_status", "extracted")), literal(item.get("correction_revision"))])
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": "attachment; filename=customer-preliminary-estimate.xlsx"})


@router.post("/tenders/boq")
async def upload_tender_boq(file: UploadFile = File(...), principal: kb.CustomerPrincipal = Depends(require_roles("owner", "admin", "estimator"))):
    try:
        return kb.import_tender_boq(principal.tenant_id, file.filename or "upload.bin", await file.read(10 * 1024 * 1024 + 1))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/tenders/{tender_id}")
def get_tender(tender_id: str, tenant_id: str = Depends(current_tenant)):
    tender = kb.get_tender_boq(tenant_id, tender_id)
    if tender is None:
        raise HTTPException(status_code=404, detail="Tender not found")
    return tender


@router.get("/tenders/{tender_id}/source")
def get_tender_source(tender_id: str, tenant_id: str = Depends(current_tenant)):
    tender = kb.get_tender_boq(tenant_id, tender_id, include_bytes=True)
    if tender is None:
        raise HTTPException(status_code=404, detail="Tender not found")
    return StreamingResponse(io.BytesIO(tender["source_bytes"]), media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename=tender-source",
        "X-Bunivera-Source-SHA256": tender["source_sha256"],
    })


def _tender_preview(tenant_id: str, tender_id: str) -> dict:
    tender = kb.get_tender_boq(tenant_id, tender_id)
    if tender is None:
        raise HTTPException(status_code=404, detail="Tender not found")
    valid = []
    invalid = []
    for source_index, line in enumerate(tender["lines"], 1):
        source_ref = f"{tender['source_name']}:{line.get('source_sheet') or ''}:{line.get('source_row') or ''}"
        if not line.get("quantity") or not line.get("unit"):
            invalid.append({
                "line": source_index, "designation": line["designation"], "quantity": line.get("quantity"),
                "unit": line.get("unit"), "scope": line["scope"],
                "source_reference": source_ref, "status": "unresolved",
                "reason": "quantity_or_unit_missing", "unit_price_ht": None, "total_ht": None,
                "price_source": None, "price_source_row": None,
            })
        else:
            valid.append(EstimateLine(
                designation=line["designation"], quantity=Decimal(str(line["quantity"])),
                unit=line["unit"], scope=line["scope"], source_reference=source_ref,
            ))
    result = _preview(tenant_id, EstimateRequest(currency="MAD", lines=valid)) if valid else {
        "status": "preliminary", "currency": "MAD", "eligible_lines": 0,
        "auto_priced_lines": 0, "unresolved_lines": 0,
        "subtotal_priced_ht": 0, "full_total_available": False, "lines": [],
    }
    result["lines"].extend(invalid)
    for output_index, line in enumerate(result["lines"], 1):
        line["line"] = output_index
    result["eligible_lines"] += len(invalid)
    result["unresolved_lines"] += len(invalid)
    result["full_total_available"] = result["unresolved_lines"] == 0
    result["tender_id"] = tender_id
    result["source_sha256"] = tender["source_sha256"]
    result["document_type"] = (tender.get("analysis") or {}).get("document_type")
    result["requirements"] = (tender.get("analysis") or {}).get("requirements") or []
    result["requirement_count"] = len(result["requirements"])
    return result


def _dossier_preview(tenant_id: str, dossier_id: str) -> dict:
    dossier = kb.get_customer_dossier(tenant_id, dossier_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Dossier not found")
    if len(dossier["lines"]) > 500:
        raise HTTPException(status_code=422, detail="Dossier estimate is limited to 500 BOQ lines")
    valid, invalid = [], []
    blocked_line_item_ids: set[str] = set()
    conflicts = (dossier.get("relationships") or {}).get("quantity_unit_conflicts") or []
    conflict_sources = {
        (entry.get("source_name"), str(entry.get("source_row") or ""), entry.get("source_sheet"))
        for conflict in conflicts
        for entry in conflict.get("values") or []
    }
    for index, line in enumerate(dossier["lines"], 1):
        source_ref = f"{line.get('source_file') or line.get('source_name') or 'source'}:{line.get('source_sheet') or ''}:{line.get('source_row') or ''}"
        if not line.get("quantity") or not line.get("unit"):
            invalid.append({
                "line": index, "designation": line["designation"], "quantity": line.get("quantity"),
                "unit": line.get("unit"), "scope": line["scope"], "source_reference": source_ref,
                "line_key": line["line_key"], "correction_status": line.get("correction_status", "extracted"),
                "correction_revision": line.get("correction_revision"),
                "status": "unresolved", "reason": "quantity_or_unit_missing", "unit_price_ht": None,
                "total_ht": None, "price_source": None, "price_source_row": None,
            })
        else:
            if (line.get("source_name"), str(line.get("source_row") or ""), line.get("source_sheet")) in conflict_sources:
                blocked_line_item_ids.add(str(line["line_key"]))
            valid.append(EstimateLine(
                designation=line["designation"], quantity=Decimal(str(line["quantity"])),
                unit=line["unit"], scope=line["scope"], source_reference=source_ref,
                line_key=line["line_key"], correction_status=line.get("correction_status", "extracted"),
                correction_revision=line.get("correction_revision"),
            ))
    result = _preview(tenant_id, EstimateRequest(currency="MAD", lines=valid), blocked_line_item_ids=blocked_line_item_ids) if valid else {
        "status": "preliminary", "currency": "MAD", "eligible_lines": 0,
        "auto_priced_lines": 0, "unresolved_lines": 0,
        "subtotal_priced_ht": 0, "full_total_available": False, "lines": [],
    }
    result["lines"].extend(invalid)
    for output_index, line in enumerate(result["lines"], 1):
        line["line"] = output_index
    result["eligible_lines"] += len(invalid)
    result["unresolved_lines"] += len(invalid)
    result["full_total_available"] = result["unresolved_lines"] == 0
    result.update({
        "dossier_id": dossier_id, "dossier_name": dossier["name"],
        "documents": dossier["documents"], "requirements": dossier["requirements"],
        "requirement_count": len(dossier["requirements"]),
        "relationships": dossier["relationships"],
    })
    return result


@router.get("/dossiers/{dossier_id}/estimate")
def estimate_dossier(dossier_id: str, tenant_id: str = Depends(current_tenant)):
    return _dossier_preview(tenant_id, dossier_id)


@router.post("/dossiers/{dossier_id}/estimate/snapshots", status_code=201)
def create_estimate_snapshot(
    dossier_id: str,
    principal: kb.CustomerPrincipal = Depends(require_roles("owner","admin","estimator")),
):
    estimate = _dossier_preview(principal.tenant_id,dossier_id)
    try:
        snapshot = kb.save_customer_estimate_snapshot(
            principal.tenant_id,dossier_id,created_by=principal.user_id,created_by_name=principal.display_name,
            estimate=jsonable_encoder(estimate),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404,detail="Dossier not found") from exc
    return {**snapshot,"source_manifest":estimate.get("documents",[]),"estimate":estimate}


@router.get("/dossiers/{dossier_id}/estimate/snapshots")
def list_estimate_snapshots(dossier_id: str, tenant_id: str = Depends(current_tenant)):
    snapshots = kb.list_customer_estimate_snapshots(tenant_id,dossier_id)
    if snapshots is None:
        raise HTTPException(status_code=404,detail="Dossier not found")
    return {"items":snapshots}


@router.get("/dossiers/{dossier_id}/estimate/snapshots/{version}.xlsx")
def export_estimate_snapshot(dossier_id: str, version: int, tenant_id: str = Depends(current_tenant)):
    snapshot = kb.get_customer_estimate_snapshot(tenant_id,dossier_id,version)
    if snapshot is None:
        raise HTTPException(status_code=404,detail="Estimate snapshot not found")
    return _export_xlsx(snapshot["estimate"])


@router.get("/dossiers/{dossier_id}/estimate/snapshots/{version}")
def read_estimate_snapshot(dossier_id: str, version: int, tenant_id: str = Depends(current_tenant)):
    snapshot = kb.get_customer_estimate_snapshot(tenant_id,dossier_id,version)
    if snapshot is None:
        raise HTTPException(status_code=404,detail="Estimate snapshot not found")
    return snapshot


@router.get("/dossiers/{dossier_id}/estimate.xlsx")
def export_dossier_estimate(dossier_id: str, tenant_id: str = Depends(current_tenant)):
    return _export_xlsx(_dossier_preview(tenant_id, dossier_id))


@router.get("/tenders/{tender_id}/estimate")
def estimate_tender(tender_id: str, tenant_id: str = Depends(current_tenant)):
    return _tender_preview(tenant_id, tender_id)


@router.get("/tenders/{tender_id}/estimate.xlsx")
def export_tender_estimate(tender_id: str, tenant_id: str = Depends(current_tenant)):
    return _export_xlsx(_tender_preview(tenant_id, tender_id))
