from __future__ import annotations

from arq.connections import RedisSettings
from arq import cron

from .config import settings
from .db_unified import init_db_unified
from .storage import ensure_storage_layout
from .tasks import import_devise, import_fournisseur, process_pipeline_job
from .customer_connector_tasks import enqueue_due_customer_connector_syncs, sync_saved_customer_connector


def configured_worker_functions(customer_mode: bool):
    """Keep customer connector work available while excluding legacy global-data jobs."""
    customer_functions = [sync_saved_customer_connector]
    return customer_functions if customer_mode else [import_fournisseur, import_devise, process_pipeline_job, *customer_functions]


async def startup(_ctx: dict) -> None:
    init_db_unified()
    ensure_storage_layout()


class WorkerSettings:
    functions = configured_worker_functions(settings.customer_mode)
    cron_jobs = [cron(enqueue_due_customer_connector_syncs, minute=set(range(60)), run_at_startup=True)]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    on_startup = startup
    max_jobs = 1
    job_timeout = 1800
