"""Isolated customer-owned knowledge import and matching primitives.

No legacy/global supplier, quote, project, or ratebook rows enter this module.
"""
from __future__ import annotations

import csv
import heapq
import hashlib
import io
import json
import logging
import math
import os
import re
import secrets
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import openpyxl
from psycopg.types.json import Json

from .db import get_connection
from .extractors.normalizer import normalize_unit
from .search.normalizer import normalize_search_text
from .search.ranking import has_specific_designation_phrase, rank_candidates
from .ai.providers import build_embedding_provider, build_ollama_chat_service
from .pipeline.estimation import _technical_compatibility_proven
from .pipeline.estimation import normalize_unit as normalize_estimation_unit
from .pipeline.estimation import pricing_scope_for_line

KINDS = {"supplier_catalogue", "historical_quote", "labor_rate", "installed_work_rate"}
MAX_CUSTOMER_EMBEDDINGS_PER_IMPORT = 5000
MAX_TENANT_SEMANTIC_INDEX = 20000
SEMANTIC_RETRIEVAL_TOP_K = 100
_semantic_index_lock = threading.RLock()
_semantic_index_cache: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_semantic_failure_lock = threading.Lock()
_semantic_failure_until: dict[str, float] = {}
_SEMANTIC_FAILURE_COOLDOWN_SECONDS = 30
logger = logging.getLogger(__name__)
ALIASES = {
    "external_ref": ("reference", "référence", "ref", "code article", "sku"),
    "designation": ("désignation", "designation", "description", "libellé", "libelle"),
    "unit": ("unité", "unite", "unit", "uom"),
    "quantity": ("quantity", "quantité", "quantite", "qte", "qty"),
    "price_ht": ("prix unitaire ht", "pu ht", "prix ht", "unit price excl tax"),
    "discount_pct": ("remise %", "remise pct", "discount %", "discount pct"),
    "currency": ("devise", "currency", "currency code"),
    "supplier_name": ("fournisseur", "supplier", "vendor"),
    "specifications": ("spécifications", "specifications", "technical specs"),
    "source_url": ("source url", "url source"),
    "valid_until": ("validité", "validite", "valid until", "expiry date"),
}


@dataclass(frozen=True)
class CustomerPrincipal:
    tenant_id: str
    user_id: str
    email: str | None
    display_name: str
    role: str


def new_tenant(name: str, *, owner_email: str | None = None, owner_name: str = "Workspace owner") -> tuple[str, str]:
    """Operator-only organization and owner provisioning; return key once."""
    if not name.strip():
        raise ValueError("Tenant name is required")
    tenant_id, user_id, key = uuid.uuid4().hex, uuid.uuid4().hex, secrets.token_urlsafe(48)
    with get_connection() as conn:
        conn.execute("INSERT INTO customer_tenants (tenant_id,name) VALUES (?,?)", (tenant_id, name.strip()))
        conn.execute("INSERT INTO customer_users (user_id,email,display_name) VALUES (?,?,?)", (user_id, owner_email, owner_name.strip() or "Workspace owner"))
        conn.execute("INSERT INTO customer_memberships (tenant_id,user_id,role) VALUES (?,?,?)", (tenant_id, user_id, "owner"))
        conn.execute(
            "INSERT INTO customer_api_keys (key_hash,tenant_id,user_id,key_name) VALUES (?,?,?,?)",
            (hashlib.sha256(key.encode()).hexdigest(), tenant_id, user_id, "owner initial key"),
        )
    return tenant_id, key


def principal_for_key(key: str | None) -> CustomerPrincipal | None:
    if not key or len(key) < 40:
        return None
    digest = hashlib.sha256(key.encode()).hexdigest()
    with get_connection() as conn:
        row = conn.execute(
            """SELECT t.tenant_id,u.user_id,u.email,u.display_name,m.role
               FROM customer_api_keys k
               JOIN customer_tenants t ON t.tenant_id=k.tenant_id
               JOIN customer_users u ON u.user_id=k.user_id AND u.status='active'
               JOIN customer_memberships m ON m.tenant_id=t.tenant_id AND m.user_id=u.user_id AND m.status='active'
               WHERE k.key_hash=? AND k.revoked_at IS NULL""",
            (digest,),
        ).fetchone()
    return CustomerPrincipal(str(row["tenant_id"]), str(row["user_id"]), row["email"], str(row["display_name"]), str(row["role"])) if row else None


def create_customer_session(key: str, *, lifetime_seconds: int = 43_200) -> tuple[str, str, CustomerPrincipal] | None:
    principal = principal_for_key(key)
    if principal is None or lifetime_seconds < 60 or lifetime_seconds > 86_400:
        return None
    token, csrf_token = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(token.encode()).hexdigest()
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO customer_sessions (session_hash,tenant_id,user_id,csrf_token,expires_at)
               VALUES (?,?,?,?,NOW() + (? * INTERVAL '1 second'))""",
            (session_hash, principal.tenant_id, principal.user_id, csrf_token, lifetime_seconds),
        )
    return token, csrf_token, principal


def principal_for_session(token: str | None) -> tuple[CustomerPrincipal, str] | None:
    if not token or len(token) < 40:
        return None
    session_hash = hashlib.sha256(token.encode()).hexdigest()
    with get_connection() as conn:
        row = conn.execute(
            """SELECT t.tenant_id,u.user_id,u.email,u.display_name,m.role,s.csrf_token
               FROM customer_sessions s
               JOIN customer_tenants t ON t.tenant_id=s.tenant_id
               JOIN customer_users u ON u.user_id=s.user_id AND u.status='active'
               JOIN customer_memberships m ON m.tenant_id=s.tenant_id AND m.user_id=s.user_id AND m.status='active'
               WHERE s.session_hash=? AND s.revoked_at IS NULL AND s.expires_at>NOW()""",
            (session_hash,),
        ).fetchone()
    if not row:
        return None
    principal = CustomerPrincipal(str(row["tenant_id"]), str(row["user_id"]), row["email"], str(row["display_name"]), str(row["role"]))
    return principal, str(row["csrf_token"])


def revoke_customer_session(token: str | None) -> None:
    if not token or len(token) < 40:
        return
    session_hash = hashlib.sha256(token.encode()).hexdigest()
    with get_connection() as conn:
        conn.execute("UPDATE customer_sessions SET revoked_at=NOW() WHERE session_hash=? AND revoked_at IS NULL", (session_hash,))


def create_member_key(tenant_id: str, *, email: str, display_name: str, role: str, key_name: str) -> tuple[dict, str]:
    if role not in {"admin", "estimator", "reviewer", "viewer", "integrator"}:
        raise ValueError("Unsupported membership role")
    email = email.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("A valid member email is required")
    if not display_name.strip() or not key_name.strip():
        raise ValueError("Member name and key label are required")
    user_id, key = uuid.uuid4().hex, secrets.token_urlsafe(48)
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM customer_tenants WHERE tenant_id=?", (tenant_id,)).fetchone():
            raise LookupError("Organization not found")
        existing_user=conn.execute("SELECT user_id FROM customer_users WHERE email=?",(email,)).fetchone()
        if existing_user:
            user_id=str(existing_user[0])
            if conn.execute("SELECT 1 FROM customer_memberships WHERE tenant_id=? AND user_id=?",(tenant_id,user_id)).fetchone():
                raise ValueError("This email already has an organization membership")
        else:
            conn.execute("INSERT INTO customer_users (user_id,email,display_name) VALUES (?,?,?)", (user_id,email,display_name.strip()))
        conn.execute("INSERT INTO customer_memberships (tenant_id,user_id,role) VALUES (?,?,?)", (tenant_id,user_id,role))
        conn.execute("INSERT INTO customer_api_keys (key_hash,tenant_id,user_id,key_name) VALUES (?,?,?,?)", (hashlib.sha256(key.encode()).hexdigest(),tenant_id,user_id,key_name.strip()))
    return {"user_id":user_id,"email":email,"display_name":display_name.strip(),"role":role,"key_name":key_name.strip()}, key


def list_members(tenant_id: str) -> list[dict]:
    with get_connection() as conn:
        rows=conn.execute("""SELECT u.user_id,u.email,u.display_name,u.status,m.role,m.status AS membership_status,m.created_at
          FROM customer_memberships m JOIN customer_users u ON u.user_id=m.user_id
          WHERE m.tenant_id=? ORDER BY m.created_at""",(tenant_id,)).fetchall()
    return [_json_row(row) for row in rows]


def revoke_member(tenant_id: str, user_id: str) -> bool:
    with get_connection() as conn:
        row=conn.execute("UPDATE customer_memberships SET status='revoked' WHERE tenant_id=? AND user_id=? AND role<>'owner' RETURNING user_id",(tenant_id,user_id)).fetchone()
        if row:
            conn.execute("UPDATE customer_api_keys SET revoked_at=NOW() WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL",(tenant_id,user_id))
    return row is not None


def _normalize_header(value: object) -> str:
    return normalize_search_text(str(value or "")).strip()


def _read_rows(filename: str, content: bytes) -> tuple[list[str], list[tuple[Any, ...]]]:
    if not content or len(content) > 10 * 1024 * 1024:
        raise ValueError("Upload must be nonempty and at most 10 MiB")
    suffix = filename.rsplit(".", 1)[-1].lower()
    if suffix == "csv":
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV must use UTF-8") from exc
        sample = decoded[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error as exc:
            raise ValueError("Could not detect CSV delimiter") from exc
        rows = list(csv.reader(io.StringIO(decoded), dialect))
    elif suffix == "xlsx":
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            if len(workbook.worksheets) != 1:
                raise ValueError("Import one worksheet per file")
            rows = list(workbook.worksheets[0].iter_rows(values_only=True))
        finally:
            workbook.close()
    else:
        raise ValueError("Only .csv and .xlsx are supported")
    if not rows or len(rows) > 10_001 or len(rows[0]) > 100:
        raise ValueError("File needs a header and at most 10,000 rows / 100 columns")
    headers = [str(value or "").strip() for value in rows[0]]
    if not any(headers):
        raise ValueError("Header row is empty")
    return headers, [tuple(row) for row in rows[1:]]


def _column_map(headers: list[str], overrides: dict[str, str] | None) -> dict[str, int]:
    normalized = {_normalize_header(header): index for index, header in enumerate(headers)}
    mapping = {}
    for field, names in ALIASES.items():
        requested = overrides.get(field) if overrides else None
        candidates = (requested,) if requested else names
        for candidate in candidates:
            if candidate is not None and _normalize_header(candidate) in normalized:
                mapping[field] = normalized[_normalize_header(candidate)]
                break
        if requested and field not in mapping:
            raise ValueError(f"Mapped column not found: {field}")
    if "designation" not in mapping:
        raise ValueError("Designation column is required")
    return mapping


def _decimal(value: Any, *, field: str) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        parsed = Decimal(str(value).strip().replace(" ", "").replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {field}") from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f"Invalid {field}")
    return parsed


def parse_tabular(filename: str, content: bytes, *, kind: str, field_map: dict[str, str] | None = None, supplier_name: str | None = None) -> tuple[list[dict], list[dict]]:
    if kind not in KINDS:
        raise ValueError("Unsupported knowledge kind")
    headers, rows = _read_rows(filename, content)
    mapping = _column_map(headers, field_map)
    accepted, rejected = [], []
    for number, row in enumerate(rows, 2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        def cell(field: str) -> Any:
            index = mapping.get(field)
            return row[index] if index is not None and index < len(row) else None
        try:
            designation = str(cell("designation") or "").strip()
            if not designation:
                raise ValueError("Missing designation")
            price = _decimal(cell("price_ht"), field="HT unit price")
            if price is not None and price <= 0:
                raise ValueError("HT unit price must be positive")
            discount = _decimal(cell("discount_pct"), field="discount percentage")
            if discount is not None and (price is None or discount >= 100):
                raise ValueError("Discount needs a positive list price and must be below 100%")
            effective_price = (price * (Decimal("100") - discount) / Decimal("100")) if price is not None and discount is not None else price
            if kind != "supplier_catalogue" and price is None:
                raise ValueError("A positive HT unit price is required for a rate or quote")
            currency = str(cell("currency") or "").strip().upper()
            if price is not None and not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError("Three-letter currency is required for priced rows")
            unit = normalize_unit(str(cell("unit") or "").strip()) or None
            if price is not None and not unit:
                raise ValueError("Unit basis is required for priced rows")
            quantity = _decimal(cell("quantity"), field="quantity")
            specs_raw = cell("specifications")
            if specs_raw:
                try:
                    specs = json.loads(str(specs_raw))
                except (ValueError, TypeError) as exc:
                    raise ValueError("Specifications must be a JSON object") from exc
                if not isinstance(specs, dict):
                    raise ValueError("Specifications must be a JSON object")
            else:
                specs = {}
            expiry_raw = cell("valid_until")
            expiry = None
            if expiry_raw:
                if hasattr(expiry_raw, "date"):
                    expiry_raw = expiry_raw.date()
                expiry = date.fromisoformat(str(expiry_raw)[:10]).isoformat()
            accepted.append({
                "source_row": number,
                "designation": designation,
                "external_ref": str(cell("external_ref") or "").strip() or None,
                "supplier_name": str(supplier_name or cell("supplier_name") or "").strip() or None,
                "unit": unit,
                "quantity": quantity,
                "price_ht": price,
                "list_price_ht": price,
                "discount_pct": discount,
                "effective_price_ht": effective_price,
                "currency": currency or None,
                "specifications": specs,
                "source_url": str(cell("source_url") or "").strip() or None,
                "valid_until": expiry,
            })
        except (ValueError, TypeError) as exc:
            rejected.append({"row": number, "reason": str(exc)})
    return accepted, rejected


def preview_tabular_mapping(filename: str, content: bytes, *, kind: str) -> dict[str, Any]:
    """Return source headers, conservative alias suggestions, and a small preview."""
    if kind not in KINDS:
        raise ValueError("Unsupported knowledge kind")
    headers, rows = _read_rows(filename, content)
    normalized = {_normalize_header(header): index for index, header in enumerate(headers)}
    suggested: dict[str, str] = {}
    for field, aliases in ALIASES.items():
        for candidate in aliases:
            index = normalized.get(_normalize_header(candidate))
            if index is not None:
                suggested[field] = headers[index]
                break
    return {
        "filename": Path(filename).name,
        "kind": kind,
        "headers": headers,
        "suggested_mapping": suggested,
        "row_count": len(rows),
        "sample_rows": [[None if value is None else str(value) for value in row] for row in rows[:5]],
    }


def import_tabular(tenant_id: str, filename: str, content: bytes, *, kind: str, field_map: dict[str, str] | None = None, supplier_name: str | None = None, source_url: str | None = None, connector_type: str = "tabular", connector_key: str | None = None) -> dict:
    rows, rejected = parse_tabular(filename, content, kind=kind, field_map=field_map, supplier_name=supplier_name)
    if not rows:
        raise ValueError("No valid knowledge rows; inspect the row errors")
    digest = hashlib.sha256(content).hexdigest()
    source_id, run_id = uuid.uuid4().hex, uuid.uuid4().hex
    with get_connection() as conn:
        already_imported = conn.execute(
            "SELECT source_id FROM customer_knowledge_sources WHERE tenant_id=? AND content_sha256=? AND source_type=?",
            (tenant_id, digest, kind),
        ).fetchone()
    if already_imported:
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO customer_sync_runs (run_id,tenant_id,connector_type,source_id,status,rows_seen,rows_imported,rows_rejected) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, tenant_id, connector_type, already_imported[0], "duplicate", len(rows) + len(rejected), 0, len(rejected)),
            )
        return {"status": "duplicate", "source_id": already_imported[0], "run_id": run_id, "rows_seen": len(rows) + len(rejected), "rows_imported": 0, "rows_rejected": len(rejected), "row_errors": rejected[:20]}
    # Embeddings are generated only for this tenant's imported rows. If the
    # local embedding service is unavailable, the catalogue remains usable via
    # the PostgreSQL lexical index and no imported data is lost.
    item_texts = [_knowledge_embedding_text(row) for row in rows[:MAX_CUSTOMER_EMBEDDINGS_PER_IMPORT]]
    vectors, embedding_model = _embed_in_batches(item_texts)
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT source_id FROM customer_knowledge_sources WHERE tenant_id=? AND content_sha256=? AND source_type=?",
            (tenant_id, digest, kind),
        ).fetchone()
        if existing:
            conn.execute(
                "INSERT INTO customer_sync_runs (run_id,tenant_id,connector_type,source_id,status,rows_seen,rows_imported,rows_rejected) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, tenant_id, connector_type, existing[0], "duplicate", len(rows) + len(rejected), 0, len(rejected)),
            )
            return {"status": "duplicate", "source_id": existing[0], "run_id": run_id, "rows_seen": len(rows) + len(rejected), "rows_imported": 0, "rows_rejected": len(rejected), "row_errors": rejected[:20]}
        conn.execute(
            """INSERT INTO customer_knowledge_sources
               (source_id,tenant_id,source_name,source_type,source_url,connector_type,connector_key,content_sha256)
               VALUES (?,?,?,?,?,?,?,?)""",
            (source_id, tenant_id, filename, kind, source_url, connector_type, connector_key, digest),
        )
        trusted_by = None
        if connector_key:
            trust_event = conn.execute(
                """SELECT action,actor_id FROM customer_source_trust_events
                   WHERE tenant_id=? AND connector_type=? AND connector_key=? AND knowledge_kind=?
                   ORDER BY created_at DESC,policy_id DESC LIMIT 1""",
                (tenant_id, connector_type, connector_key, kind),
            ).fetchone()
            if trust_event and trust_event["action"] == "trust":
                trusted_by = str(trust_event["actor_id"])
        imported = 0
        for row_index, row in enumerate(rows):
            # Supplier catalogue references are stable across file versions.
            # Historical quotes/rates retain source identity to avoid merging
            # commercially distinct evidence on description alone.
            identity = (
                f"{row['supplier_name'] or ''}|{row['external_ref'] or ''}"
                if kind == "supplier_catalogue" and row["external_ref"]
                else f"{source_url or ''}|{row['external_ref']}"
                if connector_type in {"odoo", "rest", "sql"} and row["external_ref"]
                else f"{digest}|{row['source_row']}"
            )
            external_key = hashlib.sha256(identity.encode()).hexdigest()
            row_digest = hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
            eligible_trusted_row = bool(
                trusted_by and row.get("effective_price_ht") and row["effective_price_ht"] > 0
                and row.get("unit") and re.fullmatch(r"[A-Z]{3}", str(row.get("currency") or ""))
                and row.get("valid_until") and str(row["valid_until"]) >= date.today().isoformat()
            )
            approval_status = "approved" if eligible_trusted_row else "pending"
            approval_source = "source_policy" if eligible_trusted_row else "none"
            conn.execute(
                """INSERT INTO customer_knowledge_items
                   (item_id,tenant_id,source_id,source_row,kind,supplier_name,external_ref,designation,unit,quantity,price_ht,list_price_ht,discount_pct,currency,specifications,source_url,valid_until,approval_status,approval_source,approved_by,approved_at,external_key,row_sha256,embedding_json,embedding_model)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT (tenant_id,kind,external_key) DO UPDATE SET
                     source_id=EXCLUDED.source_id, source_row=EXCLUDED.source_row,
                     designation=EXCLUDED.designation, unit=EXCLUDED.unit,
                     quantity=EXCLUDED.quantity, price_ht=EXCLUDED.price_ht,
                     list_price_ht=EXCLUDED.list_price_ht, discount_pct=EXCLUDED.discount_pct,
                     currency=EXCLUDED.currency, specifications=EXCLUDED.specifications,
                     source_url=EXCLUDED.source_url, valid_until=EXCLUDED.valid_until,
                     row_sha256=EXCLUDED.row_sha256,
                     approval_status=CASE
                       WHEN customer_knowledge_items.approval_source='manual'
                         AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                       THEN customer_knowledge_items.approval_status ELSE EXCLUDED.approval_status END,
                     approval_source=CASE
                       WHEN customer_knowledge_items.approval_source='manual'
                         AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                       THEN 'manual' ELSE EXCLUDED.approval_source END,
                     approval_reason=CASE
                       WHEN customer_knowledge_items.approval_source='manual'
                         AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                       THEN customer_knowledge_items.approval_reason ELSE NULL END,
                     approved_by=CASE
                       WHEN customer_knowledge_items.approval_source='manual'
                         AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                       THEN customer_knowledge_items.approved_by ELSE EXCLUDED.approved_by END,
                     approved_at=CASE
                       WHEN customer_knowledge_items.approval_source='manual'
                         AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                       THEN customer_knowledge_items.approved_at ELSE EXCLUDED.approved_at END,
                     embedding_json=CASE WHEN EXCLUDED.embedding_json IS NULL AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                                         THEN customer_knowledge_items.embedding_json ELSE EXCLUDED.embedding_json END,
                     embedding_model=CASE WHEN EXCLUDED.embedding_model IS NULL AND customer_knowledge_items.row_sha256=EXCLUDED.row_sha256
                                         THEN customer_knowledge_items.embedding_model ELSE EXCLUDED.embedding_model END,
                     updated_at=NOW()""",
                (uuid.uuid4().hex, tenant_id, source_id, row["source_row"], kind,
                 row["supplier_name"], row["external_ref"], row["designation"], row["unit"],
                 row["quantity"], row["effective_price_ht"], row["list_price_ht"], row["discount_pct"], row["currency"], Json(row["specifications"]),
                 row["source_url"] or source_url, row["valid_until"], approval_status, approval_source,
                 trusted_by if eligible_trusted_row else None, datetime.now(timezone.utc) if eligible_trusted_row else None,
                 external_key, row_digest,
                 Json(vectors[row_index]) if vectors else None, embedding_model if vectors else None),
            )
            imported += 1
        conn.execute(
            "INSERT INTO customer_sync_runs (run_id,tenant_id,connector_type,source_id,status,rows_seen,rows_imported,rows_rejected) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, tenant_id, connector_type, source_id, "completed_with_rejections" if rejected else "completed", len(rows) + len(rejected), imported, len(rejected)),
        )
    embedding_status = "ready" if vectors and len(vectors) == len(rows) else "partial" if vectors else "lexical_fallback"
    return {"status": "completed_with_rejections" if rejected else "completed", "source_id": source_id, "run_id": run_id, "rows_seen": len(rows) + len(rejected), "rows_imported": imported, "rows_rejected": len(rejected), "semantic_index": embedding_status, "semantic_indexed_rows": len(vectors), "embedding_model": embedding_model if vectors else None, "row_errors": rejected[:20]}


def _knowledge_embedding_text(row: dict) -> str:
    specs = row.get("specifications") or {}
    return " | ".join(str(part) for part in (
        row.get("designation"), row.get("external_ref"), row.get("unit"),
        row.get("supplier_name"), json.dumps(specs, ensure_ascii=False, sort_keys=True),
    ) if part)


def _embed_in_batches(texts: list[str], batch_size: int = 32) -> tuple[list[list[float]], str | None]:
    provider, model = build_embedding_provider()
    if provider is None:
        return [], None
    service = build_ollama_chat_service()
    vectors: list[list[float]] = []
    try:
        for start in range(0, len(texts), batch_size):
            vectors.extend(service.embed_many(texts[start:start + batch_size], model=model))
    except Exception as exc:
        # Avoid partial semantic indexes: discard the incomplete batch result
        # and report lexical-only operation for this import.
        logger.warning("Customer catalogue embedding unavailable; using lexical fallback (%s)", type(exc).__name__)
        return [], None
    return vectors, model


def _cosine_similarity(left: list[float] | None, right: list[float] | None) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = math.fsum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(math.fsum(value * value for value in left))
    right_norm = math.sqrt(math.fsum(value * value for value in right))
    return dot / (left_norm * right_norm) if left_norm and right_norm else 0.0


def _load_tenant_semantic_index(tenant_id: str, model: str) -> dict[str, Any] | None:
    """Cache smaller tenant indexes; route larger ones to bounded exact scans."""
    with get_connection() as conn:
        version = conn.execute(
            """SELECT COUNT(*) AS total,MAX(updated_at) AS version
               FROM customer_knowledge_items
               WHERE tenant_id=? AND embedding_model=? AND embedding_json IS NOT NULL""",
            (tenant_id, model),
        ).fetchone()
    total = int(version["total"] or 0)
    if not total:
        return None
    version_key = f"{total}:{version['version']}"
    cache_key = (tenant_id, model, version_key)
    with _semantic_index_lock:
        cached = _semantic_index_cache.get(cache_key)
        if cached is not None:
            _semantic_index_cache.move_to_end(cache_key)
            return cached

    if total > MAX_TENANT_SEMANTIC_INDEX:
        index = {"streaming": True, "total": total, "truncated": False}
        with _semantic_index_lock:
            for stale_key in [key for key in _semantic_index_cache if key[:2] == (tenant_id, model)]:
                _semantic_index_cache.pop(stale_key, None)
            _semantic_index_cache[cache_key] = index
            _semantic_index_cache.move_to_end(cache_key)
            while len(_semantic_index_cache) > 2:
                _semantic_index_cache.popitem(last=False)
        return index

    # Pandas is an existing required dependency and supplies NumPy. Keep the
    # hydrated matrix limited so local API memory stays predictable.
    try:
        import numpy as np
    except ImportError:
        logger.warning("NumPy unavailable; customer semantic discovery is disabled")
        return None
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT item_id,embedding_json::text AS embedding_text
               FROM customer_knowledge_items
               WHERE tenant_id=? AND embedding_model=? AND embedding_json IS NOT NULL
               ORDER BY updated_at DESC,item_id LIMIT ?""",
            (tenant_id, model, MAX_TENANT_SEMANTIC_INDEX),
        ).fetchall()
    parsed: list[tuple[str, list[float]]] = []
    dimension: int | None = None
    for row in rows:
        try:
            vector = json.loads(row["embedding_text"])
            if not isinstance(vector, list) or not vector:
                continue
            vector = [float(value) for value in vector]
            if dimension is None:
                dimension = len(vector)
            if len(vector) == dimension:
                parsed.append((str(row["item_id"]), vector))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    if not parsed or not dimension:
        return None
    matrix = np.asarray([vector for _, vector in parsed], dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1)
    valid = norms > 0
    matrix = matrix[valid]
    norms = norms[valid]
    ids = [item_id for (item_id, _), is_valid in zip(parsed, valid) if bool(is_valid)]
    matrix /= norms[:, None]
    index = {
        "ids": ids,
        "matrix": matrix,
        "truncated": total > MAX_TENANT_SEMANTIC_INDEX,
    }
    with _semantic_index_lock:
        for stale_key in [key for key in _semantic_index_cache if key[:2] == (tenant_id, model)]:
            _semantic_index_cache.pop(stale_key, None)
        _semantic_index_cache[cache_key] = index
        _semantic_index_cache.move_to_end(cache_key)
        while len(_semantic_index_cache) > 2:
            _semantic_index_cache.popitem(last=False)
    return index


def _stream_tenant_semantic_top_k(
    tenant_id: str,
    model: str,
    query_vector: list[float],
    *,
    candidate_ids: set[str],
    limit: int,
    batch_size: int = 1024,
) -> tuple[dict[str, float], list[str]]:
    """Exact tenant-only cosine retrieval using bounded keyset batches."""
    import numpy as np

    query = np.asarray(query_vector, dtype=np.float32)
    query_norm = float(np.linalg.norm(query))
    if not query_norm:
        return {}, []
    query /= query_norm
    last_id: str | None = None
    top: list[tuple[float, str]] = []
    candidate_scores: dict[str, float] = {}
    while True:
        where_cursor = "" if last_id is None else " AND item_id>?"
        params: tuple[Any, ...] = (tenant_id, model, batch_size) if last_id is None else (tenant_id, model, last_id, batch_size)
        with get_connection() as conn:
            rows = conn.execute(
                """SELECT item_id,embedding_json::text AS embedding_text
                   FROM customer_knowledge_items
                   WHERE tenant_id=? AND embedding_model=? AND embedding_json IS NOT NULL"""
                + where_cursor + " ORDER BY item_id LIMIT ?",
                params,
            ).fetchall()
        if not rows:
            break
        ids: list[str] = []
        vectors: list[list[float]] = []
        dimension = len(query)
        for row in rows:
            try:
                vector = json.loads(row["embedding_text"])
                if not isinstance(vector, list) or len(vector) != dimension:
                    continue
                vector = [float(value) for value in vector]
                if not all(math.isfinite(value) for value in vector):
                    continue
                ids.append(str(row["item_id"]))
                vectors.append(vector)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if vectors:
            matrix = np.asarray(vectors, dtype=np.float32)
            norms = np.linalg.norm(matrix, axis=1)
            valid = norms > 0
            if np.any(valid):
                normalized = matrix[valid] / norms[valid, None]
                scores = normalized @ query
                valid_ids = [item_id for item_id, is_valid in zip(ids, valid) if bool(is_valid)]
                for item_id, score_value in zip(valid_ids, scores):
                    score = float(score_value)
                    if item_id in candidate_ids:
                        candidate_scores[item_id] = score
                    entry = (score, item_id)
                    if len(top) < limit:
                        heapq.heappush(top, entry)
                    elif entry > top[0]:
                        heapq.heapreplace(top, entry)
        last_id = str(rows[-1]["item_id"])
    top.sort(reverse=True)
    for score, item_id in top:
        candidate_scores.setdefault(item_id, score)
    return candidate_scores, [item_id for _score, item_id in top]


def _semantic_scores(index: dict[str, Any], query_vector: list[float]) -> dict[str, float]:
    import numpy as np

    query = np.asarray(query_vector, dtype=np.float32)
    norm = float(np.linalg.norm(query))
    matrix = index["matrix"]
    if not norm or matrix.shape[1] != query.shape[0]:
        return {}
    scores = matrix @ (query / norm)
    return {item_id: float(scores[position]) for position, item_id in enumerate(index["ids"])}


def list_items(
    tenant_id: str,
    *,
    limit: int = 200,
    before: tuple[datetime, str] | None = None,
) -> list[dict]:
    where = "WHERE i.tenant_id=? AND s.tenant_id=?"
    params: list[Any] = [tenant_id, tenant_id]
    if before is not None:
        where += " AND (i.created_at,i.item_id) < (?,?)"
        params.extend(before)
    params.append(limit)
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT i.item_id,i.kind,i.supplier_name,i.external_ref,i.designation,i.unit,
                      i.quantity,i.price_ht,i.list_price_ht,i.discount_pct,i.currency,i.specifications,i.source_url,
                      i.valid_until,i.approval_status,i.approval_source,i.approved_by,i.approved_at,i.approval_reason,i.source_row,s.source_name,s.content_sha256,
                      i.created_at,
                      COALESCE((SELECT array_agg(a.alias_text ORDER BY a.created_at,a.alias_id)
                                FROM customer_knowledge_aliases a
                                WHERE a.tenant_id=i.tenant_id AND a.item_id=i.item_id), ARRAY[]::text[]) AS customer_aliases
               FROM customer_knowledge_items i JOIN customer_knowledge_sources s ON s.source_id=i.source_id
               """ + where + " ORDER BY i.created_at DESC,i.item_id DESC LIMIT ?",
            params,
        ).fetchall()
    return [_json_row(row) for row in rows]


def list_customer_item_aliases(tenant_id: str, item_id: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT alias_id,item_id,alias_text,reason,created_by,created_at
               FROM customer_knowledge_aliases WHERE tenant_id=? AND item_id=?
               ORDER BY created_at,alias_id""",
            (tenant_id, item_id),
        ).fetchall()
    return [_json_row(row) for row in rows]


def customer_item_exists(tenant_id: str, item_id: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM customer_knowledge_items WHERE tenant_id=? AND item_id=?",
            (tenant_id, item_id),
        ).fetchone()
    return row is not None


def create_customer_item_alias(
    tenant_id: str, item_id: str, alias_text: str, *, reviewer_id: str, reason: str,
) -> dict:
    from .search.alias_memory import is_safe_alias

    alias = " ".join(alias_text.split())
    normalized = normalize_search_text(alias)
    if not reviewer_id.strip() or not reason.strip() or len(reason.strip()) < 3:
        raise ValueError("Reviewer identity and a meaningful validation reason are required")
    if not normalized or len(alias) > 300:
        raise ValueError("Alias must contain 1 to 300 characters")
    safe, failure = is_safe_alias(
        failed_query=alias, successful_query=alias, product_id=item_id,
    )
    if not safe:
        raise ValueError(f"Alias rejected: {failure}")
    alias_id = uuid.uuid4().hex
    try:
        with get_connection() as conn:
            inserted = conn.execute(
                """INSERT INTO customer_knowledge_aliases
                   (alias_id,tenant_id,item_id,alias_text,normalized_alias,reason,created_by)
                   SELECT ?,i.tenant_id,i.item_id,?,?,?,?
                   FROM customer_knowledge_items i
                   WHERE i.tenant_id=? AND i.item_id=?
                   RETURNING alias_id,item_id,alias_text,reason,created_by,created_at""",
                (alias_id, alias, normalized, reason.strip(), reviewer_id.strip(), tenant_id, item_id),
            ).fetchone()
    except Exception as exc:
        # Surface duplicate aliases as a useful validation error while letting
        # unrelated database failures keep their original exception.
        if "customer_knowledge_aliases_tenant_id_normalized_alias_key" in str(exc):
            raise ValueError("This normalized alias is already assigned in this workspace") from exc
        raise
    if inserted is None:
        raise LookupError("Knowledge item not found")
    return _json_row(inserted)


def _json_row(row: Any) -> dict:
    return {
        key: (float(value) if isinstance(value, Decimal) else value.isoformat() if isinstance(value, date) else value)
        for key in row.keys()
        for value in (row[key],)
    }


def list_sync_runs(tenant_id: str, *, limit: int = 50) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT run_id,connector_type,source_id,connector_key,cursor_in,cursor_out,status,
                      rows_seen,rows_imported,rows_rejected,error_summary,created_at
               FROM customer_sync_runs WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?""",
            (tenant_id, limit),
        ).fetchall()
    return [_json_row(row) for row in rows]


def list_source_trust_events(tenant_id: str, *, limit: int = 200) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT policy_id,connector_type,connector_key,knowledge_kind,action,reason,actor_id,created_at
               FROM customer_source_trust_events WHERE tenant_id=?
               ORDER BY created_at DESC,policy_id DESC LIMIT ?""",
            (tenant_id, limit),
        ).fetchall()
    return [_json_row(row) for row in rows]


def set_source_trust_policy(
    tenant_id: str, *, connector_type: str, connector_key: str, knowledge_kind: str,
    action: str, actor_id: str, reason: str,
) -> dict:
    if connector_type not in {"odoo", "rest", "sql"} or knowledge_kind not in KINDS:
        raise ValueError("Unsupported connector type or knowledge kind")
    if action not in {"trust", "revoke"}:
        raise ValueError("Trust policy action must be trust or revoke")
    if not connector_key.strip() or not actor_id.strip() or len(reason.strip()) < 3:
        raise ValueError("Connector, authenticated reviewer, and a meaningful reason are required")
    policy_id = uuid.uuid4().hex
    with get_connection() as conn:
        state = conn.execute(
            "SELECT connector_type FROM customer_connector_states WHERE tenant_id=? AND connector_key=?",
            (tenant_id, connector_key),
        ).fetchone()
        if state is None or state["connector_type"] != connector_type:
            raise LookupError("Connector must have completed a synchronization in this workspace first")
        event = conn.execute(
            """INSERT INTO customer_source_trust_events
               (policy_id,tenant_id,connector_key,connector_type,knowledge_kind,action,reason,actor_id)
               VALUES (?,?,?,?,?,?,?,?)
               RETURNING policy_id,connector_type,connector_key,knowledge_kind,action,reason,actor_id,created_at""",
            (policy_id, tenant_id, connector_key, connector_type, knowledge_kind, action, reason.strip(), actor_id.strip()),
        ).fetchone()
        if action == "trust":
            changed = conn.execute(
                """UPDATE customer_knowledge_items i
                   SET approval_status='approved',approval_source='source_policy',approved_by=?,approved_at=NOW()
                   FROM customer_knowledge_sources s
                   WHERE i.tenant_id=? AND i.source_id=s.source_id AND s.tenant_id=?
                     AND s.connector_type=? AND s.connector_key=? AND i.kind=?
                     AND i.approval_status='pending' AND i.approval_source='none'
                     AND i.price_ht>0 AND i.currency ~ '^[A-Z]{3}$'
                     AND NULLIF(BTRIM(i.unit),'') IS NOT NULL AND i.valid_until>=CURRENT_DATE""",
                (actor_id.strip(), tenant_id, tenant_id, connector_type, connector_key, knowledge_kind),
            ).rowcount
        else:
            changed = conn.execute(
                """UPDATE customer_knowledge_items i
                   SET approval_status='pending',approval_source='none',approved_by=NULL,approved_at=NULL
                   FROM customer_knowledge_sources s
                   WHERE i.tenant_id=? AND i.source_id=s.source_id AND s.tenant_id=?
                     AND s.connector_type=? AND s.connector_key=? AND i.kind=?
                     AND i.approval_source='source_policy'""",
                (tenant_id, tenant_id, connector_type, connector_key, knowledge_kind),
            ).rowcount
    return {**_json_row(event), "affected_items": int(changed)}


def get_connector_state(tenant_id: str, connector_key: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT connector_key,connector_type,source_url,knowledge_kind,cursor_value,field_map_sha256,updated_at
               FROM customer_connector_states WHERE tenant_id=? AND connector_key=?""",
            (tenant_id, connector_key),
        ).fetchone()
    return _json_row(row) if row else None


CONNECTOR_SYNC_INTERVALS = {15, 30, 60, 360, 1440}


def set_connector_sync_schedule(tenant_id: str, connector_key: str, connector_type: str, interval_minutes: int | None) -> dict:
    if connector_type not in {"odoo", "rest", "sql"}:
        raise ValueError("Unsupported connector type")
    if interval_minutes is not None and interval_minutes not in CONNECTOR_SYNC_INTERVALS:
        raise ValueError("Sync interval must be 15, 30, 60, 360, or 1440 minutes")
    with get_connection() as conn:
        if interval_minutes is not None and not conn.execute(
            "SELECT 1 FROM customer_connector_secrets WHERE tenant_id=? AND connector_key=? AND connector_type=?",
            (tenant_id, connector_key, connector_type),
        ).fetchone():
            raise LookupError("Save and test this connector before scheduling sync")
        row = conn.execute(
            """UPDATE customer_connector_states
               SET auto_sync_minutes=?,updated_at=NOW()
               WHERE tenant_id=? AND connector_key=? AND connector_type=?
               RETURNING connector_key,connector_type,auto_sync_minutes,updated_at,cursor_value""",
            (interval_minutes, tenant_id, connector_key, connector_type),
        ).fetchone()
    if row is None:
        raise LookupError("Run an initial connector sync before scheduling incremental updates")
    return _json_row(row)


def claim_due_connector_syncs(*, limit: int = 10) -> list[dict]:
    if limit < 1 or limit > 50:
        raise ValueError("Connector sync claim limit must be 1..50")
    with get_connection() as conn:
        rows = conn.execute(
            """WITH due AS (
                   SELECT s.tenant_id,s.connector_key
                   FROM customer_connector_states s
                   JOIN customer_connector_secrets c
                     ON c.tenant_id=s.tenant_id AND c.connector_key=s.connector_key AND c.connector_type=s.connector_type
                   WHERE s.auto_sync_minutes IS NOT NULL
                     AND s.updated_at <= NOW() - (s.auto_sync_minutes * INTERVAL '1 minute')
                   ORDER BY s.updated_at,s.tenant_id,s.connector_key
                   FOR UPDATE OF s SKIP LOCKED
                   LIMIT ?
               )
               UPDATE customer_connector_states s SET updated_at=NOW()
               FROM due
               WHERE s.tenant_id=due.tenant_id AND s.connector_key=due.connector_key
               RETURNING s.tenant_id,s.connector_key,s.connector_type,s.source_url,s.knowledge_kind,
                         s.cursor_value,s.field_map_sha256,s.auto_sync_minutes,s.updated_at""",
            (limit,),
        ).fetchall()
    return [_json_row(row) for row in rows]


def _connector_fernet():
    from cryptography.fernet import Fernet

    key = os.environ.get("CUSTOMER_CONNECTOR_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("Encrypted connector credential storage is not configured")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("Connector encryption key is invalid") from exc


def store_connector_credentials(
    tenant_id: str, *, connector_key: str, connector_type: str,
    config: dict[str, Any], created_by: str,
) -> dict:
    if connector_type not in {"odoo", "rest", "sql"}:
        raise ValueError("Unsupported connector type")
    if not created_by.strip() or not connector_key.strip():
        raise ValueError("Connector identity is required")
    envelope = {
        "tenant_id": tenant_id, "connector_key": connector_key, "connector_type": connector_type,
        "config": config,
    }
    token = _connector_fernet().encrypt(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    with get_connection() as conn:
        row = conn.execute(
            """INSERT INTO customer_connector_secrets
               (tenant_id,connector_key,connector_type,ciphertext,created_by)
               VALUES (?,?,?,?,?)
               ON CONFLICT (tenant_id,connector_key) DO UPDATE SET
                 connector_type=EXCLUDED.connector_type,ciphertext=EXCLUDED.ciphertext,
                 created_by=EXCLUDED.created_by,updated_at=NOW()
               RETURNING connector_key,connector_type,created_by,updated_at""",
            (tenant_id, connector_key, connector_type, token, created_by.strip()),
        ).fetchone()
    return _json_row(row)


def get_connector_credentials(tenant_id: str, connector_key: str, *, connector_type: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT ciphertext FROM customer_connector_secrets
               WHERE tenant_id=? AND connector_key=? AND connector_type=?""",
            (tenant_id, connector_key, connector_type),
        ).fetchone()
    if not row:
        return None
    from cryptography.fernet import InvalidToken
    try:
        plaintext = _connector_fernet().decrypt(bytes(row["ciphertext"]))
        value = json.loads(plaintext.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Stored connector credentials cannot be decrypted") from exc
    if not isinstance(value, dict) or (
        value.get("tenant_id") != tenant_id
        or value.get("connector_key") != connector_key
        or value.get("connector_type") != connector_type
        or not isinstance(value.get("config"), dict)
    ):
        raise RuntimeError("Stored connector configuration is invalid")
    return value["config"]


def list_connector_credentials(tenant_id: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT c.connector_key,c.connector_type,c.created_by,c.updated_at,s.auto_sync_minutes
               FROM customer_connector_secrets c
               LEFT JOIN customer_connector_states s
                 ON s.tenant_id=c.tenant_id AND s.connector_key=c.connector_key AND s.connector_type=c.connector_type
               WHERE c.tenant_id=? ORDER BY c.updated_at DESC""",
            (tenant_id,),
        ).fetchall()
    return [_json_row(row) | {"credentials_saved": True} for row in rows]


def delete_connector_credentials(tenant_id: str, connector_key: str, *, connector_type: str) -> bool:
    with get_connection() as conn:
        row = conn.execute(
            """DELETE FROM customer_connector_secrets
               WHERE tenant_id=? AND connector_key=? AND connector_type=? RETURNING connector_key""",
            (tenant_id, connector_key, connector_type),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE customer_connector_states SET auto_sync_minutes=NULL,updated_at=NOW() WHERE tenant_id=? AND connector_key=? AND connector_type=?",
                (tenant_id, connector_key, connector_type),
            )
    return row is not None


def save_connector_state(tenant_id: str, *, connector_key: str, connector_type: str, source_url: str, kind: str, cursor: str | None, field_map_sha256: str | None = None) -> None:
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO customer_connector_states
               (tenant_id,connector_key,connector_type,source_url,knowledge_kind,cursor_value,field_map_sha256,updated_at)
               VALUES (?,?,?,?,?,?,?,NOW())
               ON CONFLICT (tenant_id,connector_key) DO UPDATE SET
                 connector_type=EXCLUDED.connector_type,source_url=EXCLUDED.source_url,
                 knowledge_kind=EXCLUDED.knowledge_kind,cursor_value=EXCLUDED.cursor_value,
                 field_map_sha256=EXCLUDED.field_map_sha256,updated_at=NOW()""",
            (tenant_id, connector_key, connector_type, source_url, kind, cursor, field_map_sha256),
        )


def annotate_connector_sync_run(tenant_id: str, run_id: str, *, connector_key: str, cursor_in: str | None, cursor_out: str | None) -> None:
    with get_connection() as conn:
        conn.execute(
            """UPDATE customer_sync_runs SET connector_key=?,cursor_in=?,cursor_out=?
               WHERE tenant_id=? AND run_id=?""",
            (connector_key, cursor_in, cursor_out, tenant_id, run_id),
        )


def record_connector_sync_run(tenant_id: str, *, connector_key: str, connector_type: str, status: str, cursor_in: str | None, cursor_out: str | None, rows_seen: int = 0, rows_imported: int = 0, rows_rejected: int = 0, error_summary: str | None = None) -> str:
    run_id = uuid.uuid4().hex
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO customer_sync_runs
               (run_id,tenant_id,connector_type,status,rows_seen,rows_imported,rows_rejected,error_summary,connector_key,cursor_in,cursor_out)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, tenant_id, connector_type, status, rows_seen, rows_imported, rows_rejected,
             error_summary, connector_key, cursor_in, cursor_out),
        )
    return run_id


def list_sources(tenant_id: str, *, limit: int = 100) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT source_id,source_name,source_type,source_url,content_sha256,imported_at
               FROM customer_knowledge_sources WHERE tenant_id=? ORDER BY imported_at DESC LIMIT ?""",
            (tenant_id, limit),
        ).fetchall()
    return [_json_row(row) for row in rows]


def approve_item(tenant_id: str, item_id: str, *, reviewer_id: str, reason: str) -> bool:
    if not reviewer_id.strip() or not reason.strip():
        raise ValueError("Reviewer identity and approval reason are required")
    with get_connection() as conn:
        result = conn.execute(
            """UPDATE customer_knowledge_items SET approval_status='approved',approval_source='manual',approved_by=?,approved_at=NOW(),approval_reason=?
               WHERE tenant_id=? AND item_id=? AND price_ht>0 AND currency IS NOT NULL
                 AND unit IS NOT NULL AND valid_until>=CURRENT_DATE
               RETURNING item_id""",
            (reviewer_id.strip(), reason.strip(), tenant_id, item_id),
        ).fetchone()
    return result is not None


def match_items(tenant_id: str, query: str, *, unit: str | None = None, limit: int = 5, allowed_kinds: set[str] | None = None) -> list[dict]:
    if not query.strip():
        return []
    query_norm = normalize_search_text(query)
    lexical_terms = list(dict.fromkeys(re.findall(r"[a-z0-9]+", query_norm)))[:64]
    if not lexical_terms:
        return []
    # OR retrieval prevents one extra descriptive/synonym token from
    # suppressing every candidate. Technical and provenance gates still run
    # after ranking; semantic scores only rerank these tenant-scoped matches.
    lexical_query = " | ".join(lexical_terms)
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT i.item_id,i.kind,i.supplier_name,i.external_ref AS reference,
                      i.designation,i.unit,i.price_ht,i.list_price_ht,i.discount_pct,i.currency,i.specifications,
                      i.source_url,i.valid_until,i.source_row,s.source_name,
                      i.approval_status
               FROM customer_knowledge_items i JOIN customer_knowledge_sources s ON s.source_id=i.source_id
               WHERE i.tenant_id=? AND s.tenant_id=?
                 AND (i.search_vector @@ to_tsquery('simple', ?)
                      OR i.external_ref ILIKE ?)
               ORDER BY CASE WHEN i.external_ref ILIKE ? THEN 0
                             ELSE ts_rank(i.search_vector, to_tsquery('simple', ?)) END DESC,
                        i.item_id
               LIMIT 250""",
            (tenant_id, tenant_id, lexical_query, f"%{query_norm}%", query_norm, lexical_query),
        ).fetchall()
    candidates_by_id = {str(row["item_id"]): _json_row(row) for row in rows}
    with get_connection() as conn:
        alias_rows = conn.execute(
            """SELECT a.item_id,a.alias_text
               FROM customer_knowledge_aliases a
               WHERE a.tenant_id=? AND a.search_vector @@ to_tsquery('simple', ?)
               ORDER BY ts_rank(a.search_vector,to_tsquery('simple', ?)) DESC,a.alias_id
               LIMIT 100""",
            (tenant_id, lexical_query, lexical_query),
        ).fetchall()
    aliases_by_item: dict[str, list[str]] = {}
    for alias_row in alias_rows:
        aliases_by_item.setdefault(str(alias_row["item_id"]), []).append(str(alias_row["alias_text"]))
    missing_alias_ids = [item_id for item_id in aliases_by_item if item_id not in candidates_by_id]
    if missing_alias_ids:
        placeholders = ",".join("?" for _ in missing_alias_ids)
        with get_connection() as conn:
            alias_candidates = conn.execute(
                f"""SELECT i.item_id,i.kind,i.supplier_name,i.external_ref AS reference,
                          i.designation,i.unit,i.price_ht,i.list_price_ht,i.discount_pct,i.currency,i.specifications,
                          i.source_url,i.valid_until,i.source_row,s.source_name,i.approval_status
                   FROM customer_knowledge_items i JOIN customer_knowledge_sources s ON s.source_id=i.source_id
                   WHERE i.tenant_id=? AND s.tenant_id=? AND i.item_id IN ({placeholders})""",
                (tenant_id, tenant_id, *missing_alias_ids),
            ).fetchall()
        candidates_by_id.update({str(row["item_id"]): _json_row(row) for row in alias_candidates})
    embedding_scores: dict[str, float] = {}
    provider, model = build_embedding_provider()
    semantic_search_limited = False
    with _semantic_failure_lock:
        retry_after = _semantic_failure_until.get(str(model or ""), 0.0)
    if provider is not None and model and time.monotonic() >= retry_after:
        try:
            semantic_index = _load_tenant_semantic_index(tenant_id, model)
            if semantic_index is not None:
                query_vector = provider(query)
                if semantic_index.get("streaming"):
                    semantic_candidate_scores, semantic_ids = _stream_tenant_semantic_top_k(
                        tenant_id, model, query_vector, candidate_ids=set(candidates_by_id),
                        limit=SEMANTIC_RETRIEVAL_TOP_K,
                    )
                    embedding_scores.update(semantic_candidate_scores)
                else:
                    all_scores = _semantic_scores(semantic_index, query_vector)
                    embedding_scores.update({item_id: all_scores[item_id] for item_id in candidates_by_id if item_id in all_scores})
                    semantic_ids = [item_id for item_id, _ in sorted(all_scores.items(), key=lambda pair: pair[1], reverse=True)[:SEMANTIC_RETRIEVAL_TOP_K]]
                missing_ids = [item_id for item_id in semantic_ids if item_id not in candidates_by_id]
                if missing_ids:
                    placeholders = ",".join("?" for _ in missing_ids)
                    with get_connection() as conn:
                        semantic_rows = conn.execute(
                            f"""SELECT i.item_id,i.kind,i.supplier_name,i.external_ref AS reference,
                                      i.designation,i.unit,i.price_ht,i.list_price_ht,i.discount_pct,i.currency,i.specifications,
                                      i.source_url,i.valid_until,i.source_row,s.source_name,i.approval_status
                               FROM customer_knowledge_items i JOIN customer_knowledge_sources s ON s.source_id=i.source_id
                               WHERE i.tenant_id=? AND s.tenant_id=? AND i.item_id IN ({placeholders})""",
                            (tenant_id, tenant_id, *missing_ids),
                        ).fetchall()
                    candidates_by_id.update({str(row["item_id"]): _json_row(row) for row in semantic_rows})
                    if not semantic_index.get("streaming"):
                        embedding_scores.update({item_id: all_scores[item_id] for item_id in missing_ids if item_id in all_scores})
            with _semantic_failure_lock:
                _semantic_failure_until.pop(str(model), None)
        except Exception as exc:
            logger.warning("Customer semantic candidate retrieval unavailable; using lexical ranking (%s)", type(exc).__name__)
            with _semantic_failure_lock:
                _semantic_failure_until[str(model)] = time.monotonic() + _SEMANTIC_FAILURE_COOLDOWN_SECONDS
    candidates = list(candidates_by_id.values())
    alias_boosts = {f"product:{item_id}": 18.0 for item_id in aliases_by_item}
    ranked = rank_candidates(query, [{**row, "product_id": row["item_id"]} for row in candidates],
                             embedding_scores=embedding_scores, alias_boosts=alias_boosts,
                             include_supplier_signal=False)
    # The shared estimator treats BOQ ``ML`` (mètre linéaire) as ``m``.
    # Use that same construction-unit convention at the catalogue gate.
    requested_unit = normalize_estimation_unit(unit or "")
    result = []
    for entry in ranked:
        row = {key: value for key, value in entry.row.items() if key not in {"embedding_json", "embedding_model", "product_id"}}
        if allowed_kinds is not None and row["kind"] not in allowed_kinds:
            continue
        compatible = not requested_unit or normalize_estimation_unit(row.get("unit") or "") == requested_unit
        technical = _technical_compatibility_proven(query, {
            "designation": row["designation"],
            "reference": row.get("reference"),
            "raw": {"specifications": row.get("specifications") or {}},
        })
        matched_alias = next((alias for alias in aliases_by_item.get(str(row["item_id"]), [])
                              if has_specific_designation_phrase(query, alias)), None)
        exact = bool(matched_alias) or normalize_search_text(query) in {
            normalize_search_text(row["designation"]),
            normalize_search_text(row.get("reference") or ""),
        } or has_specific_designation_phrase(query, row["designation"])
        result.append({
            **row,
            "score": round(entry.score, 2),
            "match_reasons": entry.match_reasons,
            "semantic_search_limited": semantic_search_limited,
            "unit_compatible": compatible,
            "technical_guard_passed": technical,
            "exact_reference_or_designation": exact,
            "matched_customer_alias": matched_alias,
            "automatic_price_eligible": bool(
                compatible and technical and exact and row["approval_status"] == "approved"
                and row.get("price_ht") and row.get("currency")
                and row.get("valid_until") and str(row["valid_until"]) >= date.today().isoformat()
            ),
        })
        if len(result) >= limit:
            break
    return result


def create_customer_dossier(tenant_id: str, name: str) -> str:
    label = name.strip()
    if not label or len(label) > 240:
        raise ValueError("Dossier name must contain 1 to 240 characters")
    dossier_id = uuid.uuid4().hex
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO customer_dossiers (dossier_id,tenant_id,name) VALUES (?,?,?)",
            (dossier_id, tenant_id, label),
        )
    return dossier_id


def _dossier_relationships(requirements: list[dict], lines: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for line in lines:
        key = normalize_search_text(line.get("designation"))
        if key:
            groups.setdefault(key, []).append(line)
    duplicate_candidates = []
    quantity_unit_conflicts = []
    for key, members in groups.items():
        if len({row.get("source_name") for row in members}) < 2:
            continue
        evidence = [{
            "source_name": row.get("source_name"), "source_row": row.get("source_row"),
            "source_sheet": row.get("source_sheet"), "quantity": row.get("quantity"),
            "unit": row.get("unit"),
        } for row in members]
        duplicate_candidates.append({"normalized_designation": key, "evidence": evidence, "requires_review": True})
        quantities = {str(row.get("quantity")) for row in members if row.get("quantity") is not None}
        units = {normalize_unit(row.get("unit") or "") for row in members if row.get("unit")}
        if len(quantities) > 1 or len(units) > 1:
            quantity_unit_conflicts.append({
                "normalized_designation": key, "values": evidence,
                "conflict_fields": (["quantity"] if len(quantities) > 1 else []) + (["unit"] if len(units) > 1 else []),
                "requires_review": True,
            })
    from .pipeline.relationships import build_candidate_requirement_links

    link_lines = [{
        "line_item_id": f"{row.get('document_id')}:{row.get('source_row')}:{row.get('source_sheet') or ''}",
        "document_id": row.get("document_id"), "document_type": row.get("document_type"),
        "description_raw": row.get("designation"), "unit": row.get("unit"),
        "row_no": row.get("source_row"), "original_filename": row.get("source_name"),
        "source_evidence": row.get("source_evidence"),
    } for row in lines]
    requirement_links = build_candidate_requirement_links(requirements, link_lines)
    return {
        "duplicate_candidates": duplicate_candidates,
        "quantity_unit_conflicts": quantity_unit_conflicts,
        "requirement_to_boq_candidates": requirement_links,
    }


def get_customer_dossier(tenant_id: str, dossier_id: str) -> dict | None:
    with get_connection() as conn:
        parent = conn.execute(
            "SELECT dossier_id,name,created_at,updated_at FROM customer_dossiers WHERE tenant_id=? AND dossier_id=?",
            (tenant_id, dossier_id),
        ).fetchone()
        if parent is None:
            return None
        rows = conn.execute(
            """SELECT tender_id,source_name,source_sha256,extracted_lines,analysis_json,created_at
               FROM customer_tender_uploads WHERE tenant_id=? AND dossier_id=? ORDER BY created_at,tender_id""",
            (tenant_id, dossier_id),
        ).fetchall()
        correction_rows = conn.execute(
            """SELECT correction_id,tender_id,line_key,revision,previous_values,corrected_values,
                      reason,status,changed_by,reviewed_by,reviewed_at,review_reason,created_at
               FROM customer_dossier_line_corrections
               WHERE tenant_id=? AND dossier_id=? ORDER BY line_key,revision DESC""",
            (tenant_id, dossier_id),
        ).fetchall()
    documents, lines, requirements = [], [], []
    correction_map: dict[str, list[dict]] = {}
    for correction in correction_rows:
        correction_map.setdefault(correction["line_key"], []).append(_json_row(correction))
    for row in rows:
        analysis = row["analysis_json"] or {}
        doc_type = str(analysis.get("document_type") or "unknown")
        documents.append({
            "document_id": row["tender_id"], "source_name": row["source_name"],
            "source_sha256": row["source_sha256"], "document_type": doc_type,
            "line_count": len(row["extracted_lines"] or []),
            "requirement_count": len(analysis.get("requirements") or []),
            "confidence": analysis.get("confidence"), "extractor": analysis.get("extractor"),
        })
        for line_index, source_line in enumerate(row["extracted_lines"] or [], 1):
            line_key = source_line.get("line_key") or hashlib.sha256(f"{row['tender_id']}:{line_index}".encode()).hexdigest()[:32]
            revisions = correction_map.get(line_key, [])
            latest = revisions[0] if revisions else None
            effective = next((entry for entry in revisions if entry["status"] != "rejected"), None)
            line = {
                **source_line, "line_key": line_key, "document_id": row["tender_id"],
                "source_name": row["source_name"], "document_type": doc_type,
                "original_values": {key: source_line.get(key) for key in ("designation", "quantity", "unit", "scope")},
                "correction_status": latest["status"] if latest else "extracted",
                "correction_revision": latest["revision"] if latest else None,
                "correction_reason": latest["reason"] if latest else None,
                "reviewed_by": latest["reviewed_by"] if latest else None,
            }
            if effective:
                line.update(effective["corrected_values"])
            lines.append(line)
        for source_requirement in analysis.get("requirements") or []:
            requirement = dict(source_requirement)
            metadata = dict(requirement.get("metadata") or {})
            metadata.setdefault("source_file", row["source_name"])
            metadata.setdefault("document_type", doc_type)
            metadata.setdefault("document_id", row["tender_id"])
            requirement["metadata"] = metadata
            requirements.append(requirement)
    return {
        "dossier_id": parent["dossier_id"], "name": parent["name"],
        "documents": documents, "lines": lines, "requirements": requirements,
        "relationships": _dossier_relationships(requirements, lines),
    }


def save_customer_estimate_snapshot(
    tenant_id: str, dossier_id: str, *, created_by: str, created_by_name: str, estimate: dict[str, Any],
) -> dict:
    """Persist an immutable, tenant-owned estimate revision with source evidence."""
    snapshot_id = uuid.uuid4().hex
    with get_connection() as conn:
        dossier = conn.execute(
            "SELECT dossier_id FROM customer_dossiers WHERE tenant_id=? AND dossier_id=? FOR UPDATE",
            (tenant_id, dossier_id),
        ).fetchone()
        if dossier is None:
            raise LookupError("Dossier not found")
        version = int(conn.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM customer_estimate_snapshots WHERE tenant_id=? AND dossier_id=?",
            (tenant_id, dossier_id),
        ).fetchone()[0])
        conn.execute(
            """INSERT INTO customer_estimate_snapshots
               (snapshot_id,tenant_id,dossier_id,version,created_by,created_by_name,currency,auto_priced_lines,
                unresolved_lines,subtotal_priced_ht,source_manifest,estimate_payload)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (snapshot_id,tenant_id,dossier_id,version,created_by,created_by_name,
             str(estimate.get("currency") or "MAD"),int(estimate.get("auto_priced_lines") or 0),
             int(estimate.get("unresolved_lines") or 0),Decimal(str(estimate.get("subtotal_priced_ht") or 0)),
             Json(estimate.get("documents") or []),Json(estimate)),
        )
        row = conn.execute(
            """SELECT snapshot_id,version,currency,auto_priced_lines,unresolved_lines,
                      subtotal_priced_ht,created_by,created_by_name,created_at
               FROM customer_estimate_snapshots WHERE snapshot_id=? AND tenant_id=?""",
            (snapshot_id,tenant_id),
        ).fetchone()
    return _json_row(row)


def list_customer_estimate_snapshots(tenant_id: str, dossier_id: str) -> list[dict] | None:
    if not get_customer_dossier(tenant_id,dossier_id):
        return None
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT snapshot_id,version,currency,auto_priced_lines,unresolved_lines,
                      subtotal_priced_ht,created_by,created_by_name,created_at
               FROM customer_estimate_snapshots WHERE tenant_id=? AND dossier_id=? ORDER BY version DESC""",
            (tenant_id,dossier_id),
        ).fetchall()
    return [_json_row(row) for row in rows]


def get_customer_estimate_snapshot(tenant_id: str, dossier_id: str, version: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT snapshot_id,version,currency,auto_priced_lines,unresolved_lines,
                      subtotal_priced_ht,created_by,created_by_name,created_at,source_manifest,estimate_payload
               FROM customer_estimate_snapshots WHERE tenant_id=? AND dossier_id=? AND version=?""",
            (tenant_id,dossier_id,version),
        ).fetchone()
    if row is None:
        return None
    result = _json_row(row)
    result["estimate"] = result.pop("estimate_payload")
    return result


def create_dossier_line_correction(
    tenant_id: str, dossier_id: str, line_key: str, *, changed_by: str,
    corrected_fields: dict, reason: str,
) -> dict:
    allowed_fields = {"designation", "quantity", "unit"}
    if not corrected_fields or set(corrected_fields) - allowed_fields:
        raise ValueError("A correction must update designation, quantity, or unit only")
    if not reason.strip():
        raise ValueError("A correction reason is required")
    dossier = get_customer_dossier(tenant_id, dossier_id)
    if dossier is None:
        raise LookupError("Dossier not found")
    line = next((entry for entry in dossier["lines"] if entry["line_key"] == line_key), None)
    if line is None:
        raise LookupError("BOQ line not found")
    if "designation" in corrected_fields and (not isinstance(corrected_fields["designation"], str) or not corrected_fields["designation"].strip()):
        raise ValueError("Corrected designation cannot be blank")
    if "unit" in corrected_fields and corrected_fields["unit"] is not None and (not isinstance(corrected_fields["unit"], str) or not corrected_fields["unit"].strip()):
        raise ValueError("Corrected unit must be nonblank or null")
    if "quantity" in corrected_fields and corrected_fields["quantity"] is not None and Decimal(str(corrected_fields["quantity"])) <= 0:
        raise ValueError("Corrected quantity must be positive or null")
    previous_values = {key: line.get(key) for key in ("designation", "quantity", "unit", "scope")}
    next_values = {**previous_values, **corrected_fields}
    if all(previous_values.get(key) == next_values.get(key) for key in corrected_fields):
        raise ValueError("Correction does not change any values")
    correction_id = uuid.uuid4().hex
    with get_connection() as conn:
        next_revision = conn.execute(
            "SELECT COALESCE(MAX(revision),0)+1 FROM customer_dossier_line_corrections WHERE tenant_id=? AND line_key=?",
            (tenant_id, line_key),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO customer_dossier_line_corrections
               (correction_id,tenant_id,dossier_id,tender_id,line_key,revision,previous_values,corrected_values,reason,changed_by)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (correction_id, tenant_id, dossier_id, line["document_id"], line_key, next_revision,
             Json(previous_values), Json(next_values), reason.strip(), changed_by),
        )
        conn.execute("UPDATE customer_dossiers SET updated_at=NOW() WHERE tenant_id=? AND dossier_id=?", (tenant_id, dossier_id))
        correction = conn.execute(
            """SELECT correction_id,line_key,revision,previous_values,corrected_values,reason,status,
                      changed_by,reviewed_by,reviewed_at,review_reason,created_at
               FROM customer_dossier_line_corrections WHERE correction_id=?""",
            (correction_id,),
        ).fetchone()
    return _json_row(correction)


def list_dossier_line_corrections(tenant_id: str, dossier_id: str, line_key: str) -> list[dict] | None:
    dossier = get_customer_dossier(tenant_id, dossier_id)
    if dossier is None or not any(line["line_key"] == line_key for line in dossier["lines"]):
        return None
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT correction_id,line_key,revision,previous_values,corrected_values,reason,status,
                      changed_by,reviewed_by,reviewed_at,review_reason,created_at
               FROM customer_dossier_line_corrections WHERE tenant_id=? AND dossier_id=? AND line_key=?
               ORDER BY revision""",
            (tenant_id, dossier_id, line_key),
        ).fetchall()
    return [_json_row(row) for row in rows]


def review_dossier_line_correction(
    tenant_id: str, dossier_id: str, line_key: str, *, reviewer_id: str, action: str, reason: str,
) -> dict | None:
    if action not in {"approve", "reject"} or not reason.strip():
        raise ValueError("Review action and reason are required")
    with get_connection() as conn:
        row = conn.execute(
            """WITH latest AS (
                   SELECT correction_id FROM customer_dossier_line_corrections
                   WHERE tenant_id=? AND dossier_id=? AND line_key=? ORDER BY revision DESC LIMIT 1
               )
               UPDATE customer_dossier_line_corrections c
               SET status=?,reviewed_by=?,reviewed_at=NOW(),review_reason=?
               FROM latest WHERE c.correction_id=latest.correction_id AND c.status='pending'
               RETURNING c.correction_id,c.line_key,c.revision,c.status,c.reviewed_by,c.reviewed_at,c.review_reason""",
            (tenant_id, dossier_id, line_key, "approved" if action == "approve" else "rejected", reviewer_id, reason.strip()),
        ).fetchone()
    return _json_row(row) if row else None


def _tender_document_type(filename: str, *, fallback: str) -> str:
    tokens = set(normalize_search_text(Path(filename).stem).split())
    for kind in ("CCTP", "DPGF", "BPU", "CPS", "RC"):
        if kind.lower() in tokens:
            return kind
    return fallback


def import_tender_boq(tenant_id: str, filename: str, content: bytes, *, dossier_id: str | None = None) -> dict:
    """Extract a tender document into tenant-only storage, never global projects."""
    if not content or len(content) > 10 * 1024 * 1024:
        raise ValueError("Tender file must be nonempty and at most 10 MiB")
    name = Path(filename).name
    suffix = Path(name).suffix.lower()
    if suffix not in {".pdf", ".xls", ".xlsx", ".csv"}:
        raise ValueError("Customer tender upload supports PDF, .xls, .xlsx and .csv")
    digest = hashlib.sha256(content).hexdigest()
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT tender_id,dossier_id FROM customer_tender_uploads WHERE tenant_id=? AND source_sha256=?",
            (tenant_id, digest),
        ).fetchone()
    if existing:
        if dossier_id and str(existing["dossier_id"]) != dossier_id:
            return {"status": "duplicate", "tender_id": existing["tender_id"], "existing_dossier_id": existing["dossier_id"]}
        return {"status": "duplicate", "tender_id": existing["tender_id"], "dossier_id": existing["dossier_id"]}
    if dossier_id:
        with get_connection() as conn:
            exists = conn.execute("SELECT 1 FROM customer_dossiers WHERE tenant_id=? AND dossier_id=?", (tenant_id, dossier_id)).fetchone()
            document_count = conn.execute("SELECT COUNT(*) FROM customer_tender_uploads WHERE tenant_id=? AND dossier_id=?", (tenant_id, dossier_id)).fetchone()[0] if exists else 0
        if not exists:
            raise LookupError("Dossier not found")
        if document_count >= 25:
            raise ValueError("A dossier is limited to 25 source documents")
    analysis: dict[str, Any] = {"document_type": "unknown", "requirements": []}
    if suffix == ".pdf":
        from .pipeline.orchestrator import extract_cps_requirements_from_result, run_pipeline

        with tempfile.TemporaryDirectory(prefix="bunivera-customer-tender-") as directory:
            path = Path(directory) / name
            path.write_bytes(content)
            pipeline = run_pipeline(path, persist=False)
        extracted = pipeline.get("extracted") or {}
        classification = pipeline.get("classification") or {}
        analysis.update({
            "document_type": _tender_document_type(name, fallback="PDF"),
            "classification": classification,
            "confidence": extracted.get("confidence"),
            "extractor": extracted.get("extractor"),
            "summary": pipeline.get("summary") or "",
            "requirements": extract_cps_requirements_from_result(extracted),
        })
        raw_lines = extracted.get("lignes") or []
        warnings = list(extracted.get("warnings") or [])
    elif suffix == ".csv":
        analysis["document_type"] = _tender_document_type(name, fallback="DPGF")
        parsed, rejected = parse_tabular(name, content, kind="supplier_catalogue")
        raw_lines = [
            {"designation": row["designation"], "quantite": row["quantity"],
             "unite": row["unit"], "row_no": row["source_row"], "sheet_name": None}
            for row in parsed
        ]
        warnings = [f"row {issue['row']}: {issue['reason']}" for issue in rejected]
    else:
        analysis["document_type"] = _tender_document_type(name, fallback="DPGF")
        from .extractors.devise_excel import extract_devise_excel

        with tempfile.TemporaryDirectory(prefix="bunivera-customer-boq-") as directory:
            path = Path(directory) / ("source" + suffix)
            path.write_bytes(content)
            extracted = extract_devise_excel(path)
        raw_lines = extracted.get("lignes") or []
        warnings = str((extracted.get("devis") or {}).get("parse_warnings") or "").split("; ")
        warnings = [warning for warning in warnings if warning]
    if len(raw_lines) > 500:
        raise ValueError("Pilot BOQ upload is limited to 500 extracted lines")
    lines = []
    for line_index, line in enumerate(raw_lines, 1):
        designation = str(line.get("designation") or "").strip()
        if not designation:
            continue
        quantity = line.get("quantite")
        unit = line.get("unite")
        scope = pricing_scope_for_line(designation, "product", unit)
        lines.append({
            "designation": designation,
            "quantity": float(quantity) if quantity is not None else None,
            "unit": unit,
            "scope": "installed_work" if scope == "construction_work_ratebook" else "product",
            "source_row": line.get("row_no"),
            "source_sheet": line.get("sheet_name"),
            "source_file": name,
            "document_type": analysis["document_type"],
            "line_key": hashlib.sha256(f"{digest}:{line.get('sheet_name') or ''}:{line.get('row_no') or line_index}:{line_index}".encode()).hexdigest()[:32],
        })
    if not lines and not analysis.get("requirements"):
        raise ValueError("No BOQ rows or source-grounded requirements extracted")
    # Keep source references on every extracted BOQ line when parser metadata exists.
    analysis["requirements"] = analysis.get("requirements") or []
    analysis["requirement_count"] = len(analysis["requirements"])
    analysis["line_count"] = len(lines)
    tender_id = uuid.uuid4().hex
    dossier_id = dossier_id or uuid.uuid4().hex
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO customer_dossiers (dossier_id,tenant_id,name) VALUES (?,?,?) ON CONFLICT (dossier_id) DO NOTHING",
            (dossier_id, tenant_id, Path(name).stem[:240] or "Tender dossier"),
        )
        conn.execute(
            """INSERT INTO customer_tender_uploads
               (tender_id,tenant_id,dossier_id,source_name,source_sha256,source_bytes,extracted_lines,analysis_json)
               VALUES (?,?,?,?,?,?,?,?)""",
            (tender_id, tenant_id, dossier_id, name, digest, content, Json(lines), Json(analysis)),
        )
        conn.execute("UPDATE customer_dossiers SET updated_at=NOW() WHERE tenant_id=? AND dossier_id=?", (tenant_id, dossier_id))
    return {"status": "parsed", "tender_id": tender_id, "dossier_id": dossier_id, "source_name": name,
            "source_sha256": digest, "document_type": analysis["document_type"],
            "line_count": len(lines), "requirement_count": analysis["requirement_count"], "warnings": warnings[:10]}


def get_tender_boq(tenant_id: str, tender_id: str, *, include_bytes: bool = False) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT tender_id,dossier_id,source_name,source_sha256,extracted_lines,source_bytes,analysis_json
               FROM customer_tender_uploads WHERE tenant_id=? AND tender_id=?""",
            (tenant_id, tender_id),
        ).fetchone()
    if row is None:
        return None
    result = {"tender_id": row["tender_id"], "dossier_id": row["dossier_id"], "source_name": row["source_name"],
              "source_sha256": row["source_sha256"], "lines": row["extracted_lines"],
              "analysis": row["analysis_json"]}
    if include_bytes:
        result["source_bytes"] = bytes(row["source_bytes"])
    return result
