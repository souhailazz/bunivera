"""Tenant-scoped scheduled synchronization for saved customer connectors."""
from __future__ import annotations

import asyncio
import hashlib

from . import customer_knowledge as kb


async def enqueue_due_customer_connector_syncs(ctx: dict) -> dict:
    """Claim a bounded set of due connectors and enqueue deduplicated jobs."""
    claimed = await asyncio.to_thread(kb.claim_due_connector_syncs, limit=10)
    queued = 0
    for state in claimed:
        tenant_id = str(state["tenant_id"])
        connector_key = str(state["connector_key"])
        slot = str(state["updated_at"])
        job_id = "customer-sync-" + hashlib.sha256(
            f"{tenant_id}|{connector_key}|{slot}".encode(),
        ).hexdigest()
        job = await ctx["redis"].enqueue_job(
            "sync_saved_customer_connector", tenant_id, state["connector_type"], connector_key,
            _job_id=job_id,
        )
        queued += int(job is not None)
    return {"claimed": len(claimed), "queued": queued}


def _sync_saved_connector(tenant_id: str, connector_type: str, connector_key: str) -> dict:
    state = kb.get_connector_state(tenant_id, connector_key)
    if state is None or state["connector_type"] != connector_type:
        raise LookupError("Scheduled connector state is unavailable")
    config = kb.get_connector_credentials(tenant_id, connector_key, connector_type=connector_type)
    if config is None:
        raise LookupError("Scheduled connector credentials are unavailable")

    cursor_in = state.get("cursor_value")
    if connector_type == "odoo":
        from .connectors.odoo_readonly import OdooReadOnlyConnector
        connector = OdooReadOnlyConnector(
            config["base_url"], config["database"], config["username"], config["api_key"],
        )
        result = connector.sync_customer_data(
            tenant_id, cursor=cursor_in, limit=int(config.get("limit", 500)), connector_key=connector_key,
        )
    elif connector_type == "rest":
        from .connectors.rest_readonly import RestReadOnlyConnector
        connector = RestReadOnlyConnector(config["endpoint"], config.get("bearer_token"))
        result = connector.sync(
            tenant_id, field_map=config["field_map"], kind=config["kind"], cursor=cursor_in,
            cursor_parameter=config.get("cursor_parameter", "modified_after"), connector_key=connector_key,
            record_id_field=config.get("record_id_field", "id"),
        )
    elif connector_type == "sql":
        from .connectors.sql_readonly import SqlReadOnlyConnector
        connector = SqlReadOnlyConnector(
            config["dsn"], config["view"], field_map=config["field_map"],
            updated_at_column=config["updated_at_column"], primary_key_column=config["primary_key_column"],
        )
        result = connector.sync(
            tenant_id, kind=config["kind"], cursor=cursor_in,
            limit=int(config.get("limit", 500)), connector_key=connector_key,
        )
    else:
        raise ValueError("Unsupported saved connector type")

    cursor_out = result.get("next_cursor") or cursor_in
    run_id = result.get("run_id")
    if run_id:
        kb.annotate_connector_sync_run(
            tenant_id, run_id, connector_key=connector_key,
            cursor_in=cursor_in, cursor_out=cursor_out,
        )
    else:
        kb.record_connector_sync_run(
            tenant_id, connector_key=connector_key, connector_type=connector_type,
            status=str(result.get("status") or "completed"), cursor_in=cursor_in, cursor_out=cursor_out,
            rows_seen=int(result.get("rows_seen") or 0),
            rows_imported=int(result.get("rows_imported") or 0),
            rows_rejected=int(result.get("rows_rejected") or 0),
        )
    field_map_hash = state.get("field_map_sha256")
    kb.save_connector_state(
        tenant_id, connector_key=connector_key, connector_type=connector_type,
        source_url=str(state["source_url"]), kind=str(state["knowledge_kind"]),
        cursor=cursor_out, field_map_sha256=field_map_hash,
    )
    return {"connector_type": connector_type, "connector_key": connector_key,
            "status": str(result.get("status") or "completed"),
            "rows_imported": int(result.get("rows_imported") or 0)}


async def sync_saved_customer_connector(_ctx: dict, tenant_id: str, connector_type: str, connector_key: str) -> dict:
    try:
        return await asyncio.to_thread(_sync_saved_connector, tenant_id, connector_type, connector_key)
    except Exception as exc:
        state = kb.get_connector_state(tenant_id, connector_key)
        cursor = state.get("cursor_value") if state else None
        kb.record_connector_sync_run(
            tenant_id, connector_key=connector_key, connector_type=connector_type,
            status="failed", cursor_in=cursor, cursor_out=None,
            error_summary=f"Scheduled connector failure ({type(exc).__name__})",
        )
        return {"connector_type": connector_type, "connector_key": connector_key, "status": "failed"}
