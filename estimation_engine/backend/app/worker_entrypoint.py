"""Start the ARQ worker with legacy tasks gated by customer mode."""
from __future__ import annotations

import os
import sys

from .config import settings


def worker_command(customer_mode: bool) -> list[str]:
    return [sys.executable, "-m", "arq", "app.worker.WorkerSettings"]


def main() -> None:
    command = worker_command(settings.customer_mode)
    if settings.customer_mode:
        print("Legacy global-data jobs disabled; tenant-scoped connector sync remains active", flush=True)
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
