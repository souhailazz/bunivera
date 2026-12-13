from __future__ import annotations

from arq.connections import RedisSettings

from .config import settings
from .db import init_db
from .storage import ensure_storage_layout
from .tasks import run_enrichment, run_synthesis


async def startup(_ctx: dict) -> None:
    init_db()
    ensure_storage_layout()


def configured_worker_functions(customer_mode: bool):
    """Do not register legacy global-data jobs in customer deployments."""
    return [] if customer_mode else [run_synthesis, run_enrichment]


class WorkerSettings:
    functions = configured_worker_functions(settings.customer_mode)
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    on_startup = startup
