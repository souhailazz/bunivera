from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    project_root: Path
    storage_root: Path
    database_url: str
    redis_url: str
    gemini_api_key: str | None
    gemini_model: str
    groq_api_key: str | None
    groq_model: str
    llm_provider: str
    ollama_base_url: str
    local_code_model: str
    local_code_heavy_model: str
    local_chat_model: str
    local_embedding_model: str
    local_context_size: int
    ocr_enabled: bool
    ocr_engine: str
    ocr_device: str
    ocr_pdf_dpi: int
    ocr_detection_batch_size: int
    ocr_recognition_batch_size: int
    ocr_page_router_enabled: bool
    ocria_enabled: bool
    ocr_min_native_chars: int
    ocr_min_result_chars: int
    layoutlmv3_enabled: bool
    layoutlmv3_model: str
    layoutlmv3_device: str
    layoutlmv3_min_table_markers: int
    customer_mode: bool
    customer_ui_origins: tuple[str, ...]


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STORAGE_ROOT = Path(os.environ.get("DOSSIER_BACKEND_STORAGE", _PROJECT_ROOT / "backend_data")).resolve()


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} must be configured before starting Bunivera")
    return value


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_origins(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    origins = tuple(dict.fromkeys(item.strip().rstrip("/") for item in raw.split(",") if item.strip()))
    if "*" in origins:
        raise ValueError(f"{name} must contain explicit origins; wildcard CORS is not allowed")
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise ValueError(f"Invalid browser origin in {name}: {origin}")
    return origins


def _validate_customer_ui_origins(origins: tuple[str, ...], *, customer_mode: bool) -> None:
    if not customer_mode:
        return
    loopback = {"localhost", "127.0.0.1", "::1"}
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" and (parsed.hostname or "").lower() not in loopback:
            raise ValueError("Customer workspace origins must use HTTPS outside loopback")


_customer_mode = _env_bool("CUSTOMER_MODE", False)
_customer_ui_origins = _env_origins("CUSTOMER_UI_ORIGINS", ("http://127.0.0.1:38502", "http://localhost:38502"))
_validate_customer_ui_origins(_customer_ui_origins, customer_mode=_customer_mode)

settings = Settings(
    project_root=_PROJECT_ROOT,
    storage_root=_STORAGE_ROOT,
    database_url=os.environ.get("DATABASE_URL") or _required_env("DATABASE_URL"),
    redis_url=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
    gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
    gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
    groq_api_key=os.environ.get("GROQ_API_KEY") or None,
    groq_model=os.environ.get("GROQ_MODEL", "llama-3.1-8b-instant"),
    llm_provider=os.environ.get("LLM_PROVIDER", "ollama").strip().lower(),
    ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
    local_code_model=os.environ.get("LOCAL_CODE_MODEL", "qwen2.5-coder:7b"),
    local_code_heavy_model=os.environ.get("LOCAL_CODE_HEAVY_MODEL", "qwen2.5-coder:14b"),
    local_chat_model=os.environ.get("LOCAL_CHAT_MODEL", "gemma3:12b"),
    local_embedding_model=os.environ.get("LOCAL_EMBEDDING_MODEL", "bge-m3"),
    local_context_size=_env_int("LOCAL_CONTEXT_SIZE", 8192),
    ocr_enabled=_env_bool("OCR_ENABLED", True),
    ocr_engine=os.environ.get("OCR_ENGINE", "surya"),
    ocr_device=os.environ.get("OCR_DEVICE", "cuda"),
    ocr_pdf_dpi=_env_int("OCR_PDF_DPI", 144),
    ocr_detection_batch_size=_env_int("OCR_DETECTION_BATCH_SIZE", 2),
    ocr_recognition_batch_size=_env_int("OCR_RECOGNITION_BATCH_SIZE", 32),
    ocr_page_router_enabled=_env_bool("OCR_PAGE_ROUTER_ENABLED", False),
    ocria_enabled=_env_bool("OCRIA_ENABLED", False),
    ocr_min_native_chars=_env_int("OCR_MIN_NATIVE_CHARS", 80),
    ocr_min_result_chars=_env_int("OCR_MIN_RESULT_CHARS", 80),
    layoutlmv3_enabled=_env_bool("LAYOUTLMV3_ENABLED", True),
    layoutlmv3_model=os.environ.get("LAYOUTLMV3_MODEL", "microsoft/layoutlmv3-base"),
    layoutlmv3_device=os.environ.get("LAYOUTLMV3_DEVICE", os.environ.get("OCR_DEVICE", "cuda")),
    layoutlmv3_min_table_markers=_env_int("LAYOUTLMV3_MIN_TABLE_MARKERS", 4),
    customer_mode=_customer_mode,
    customer_ui_origins=_customer_ui_origins,
)
