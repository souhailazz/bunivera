from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


@dataclass(frozen=True)
class Settings:
    project_root: Path
    storage_root: Path
    database_path: Path
    redis_url: str
    gemini_model: str
    customer_mode: bool


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STORAGE_ROOT = Path(os.environ.get("DOSSIER_BACKEND_STORAGE", _PROJECT_ROOT / "backend_data")).resolve()
_DATABASE_PATH = Path(os.environ.get("DOSSIER_BACKEND_DB", _STORAGE_ROOT / "app.db")).resolve()

settings = Settings(
    project_root=_PROJECT_ROOT,
    storage_root=_STORAGE_ROOT,
    database_path=_DATABASE_PATH,
    redis_url=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
    gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-lite"),
    customer_mode=_env_bool("CUSTOMER_MODE"),
)
