from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Protocol

from ..config import settings
from .gemini import GeminiService
from .ollama import OllamaService


class TextProvider(Protocol):
    api_key: str | None

    def generate(self, prompt: str, **kwargs) -> str:
        ...


class GroqService:
    def __init__(self, *, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key or settings.groq_api_key
        self.model = model or settings.groq_model

    def generate(self, prompt: str, *, temperature: float = 0.1, max_tokens: int = 8192, **_: object) -> str:
        if not self.api_key:
            return ""
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        last_error: Exception | None = None
        for attempt in range(3):
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                    choices = raw.get("choices") or []
                    return str(choices[0].get("message", {}).get("content", "")).strip() if choices else ""
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code == 429 and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
                raise RuntimeError(f"Groq HTTP {exc.code}: {body}") from exc
            except Exception as exc:
                last_error = exc
                raise
        raise RuntimeError(f"Groq: max retries exceeded: {last_error}")


class FallbackTextService:
    def __init__(self, primary: TextProvider | None, fallback: TextProvider | None) -> None:
        self.primary = primary
        self.fallback = fallback
        self.api_key = getattr(primary, "api_key", None) or getattr(fallback, "api_key", None)
        self.last_provider = "none"

    def generate(self, prompt: str, **kwargs) -> str:
        if self.primary and getattr(self.primary, "api_key", None):
            try:
                text = self.primary.generate(prompt, **kwargs)
                if text:
                    self.last_provider = self.primary.__class__.__name__
                    return text
            except Exception as exc:
                if not is_rate_limit_or_quota(exc):
                    raise
        if self.fallback:
            self.last_provider = self.fallback.__class__.__name__
            return self.fallback.generate(prompt, **kwargs)
        return ""


def is_rate_limit_or_quota(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in ("429", "rate limit", "quota", "resource exhausted", "too many requests"))


def build_ollama_chat_service(*, model: str | None = None) -> OllamaService:
    return OllamaService(
        base_url=settings.ollama_base_url,
        model=model or settings.local_chat_model,
        embedding_model=settings.local_embedding_model,
        context_size=settings.local_context_size,
    )


def build_chat_service(*, api_key: str | None = None) -> TextProvider:
    if settings.llm_provider == "ollama":
        return build_ollama_chat_service()
    if settings.llm_provider == "groq":
        return FallbackTextService(GroqService(api_key=settings.groq_api_key), build_ollama_chat_service())
    primary = GeminiService(api_key=api_key or settings.gemini_api_key, model=settings.gemini_model)
    return FallbackTextService(primary, build_ollama_chat_service())


def build_structured_service(*, api_key: str | None = None) -> TextProvider:
    if settings.llm_provider == "ollama":
        return build_ollama_chat_service()
    if settings.llm_provider == "groq":
        return FallbackTextService(GroqService(api_key=settings.groq_api_key), build_ollama_chat_service())
    return FallbackTextService(
        GeminiService(api_key=api_key or settings.gemini_api_key, model=settings.gemini_model),
        build_ollama_chat_service(),
    )


def build_code_service(*, heavy: bool = False) -> OllamaService:
    return OllamaService(
        base_url=settings.ollama_base_url,
        model=settings.local_code_heavy_model if heavy else settings.local_code_model,
        embedding_model=settings.local_embedding_model,
        context_size=settings.local_context_size,
    )


def build_embedding_provider():
    if settings.llm_provider != "ollama":
        return None, "normalized-text-only"
    service = build_ollama_chat_service()
    return service.embed, settings.local_embedding_model

