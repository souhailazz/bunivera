from __future__ import annotations

from types import SimpleNamespace

from app.ai import providers
from app.api import chat
from app.diagrams import generator
from app.search import maintenance
from app.search.schemas import ChatRecommendationRequest, ProductSearchResult


class _RateLimited:
    api_key = "remote"

    def generate(self, *args, **kwargs):
        raise RuntimeError("Groq HTTP 429: rate limit")


class _Local:
    api_key = "local"

    def __init__(self):
        self.calls = []

    def generate(self, prompt: str, **kwargs):
        self.calls.append((prompt, kwargs))
        return '{"requirements":[{"designation":"pompe circulation","confidence":0.9}]}'


def test_groq_429_triggers_ollama_fallback():
    local = _Local()
    service = providers.FallbackTextService(_RateLimited(), local)

    response = service.generate("extract json", temperature=0.0, json_mode=True)

    assert "requirements" in response
    assert service.last_provider == "_Local"
    assert local.calls


def test_local_chat_rag_uses_mocked_provider_and_trusted_context(monkeypatch):
    messages = []
    local = _Local()
    monkeypatch.setattr(chat, "build_chat_service", lambda **kwargs: local)
    monkeypatch.setattr(chat.repo_unified, "create_chat_session", lambda **kwargs: {"id": "local-session"})
    monkeypatch.setattr(chat.repo_unified, "add_chat_message", lambda **kwargs: messages.append(kwargs) or kwargs)
    monkeypatch.setattr(
        chat.product_search,
        "match_requirement",
        lambda *args, **kwargs: [
            ProductSearchResult(
                product_id="p1",
                designation="Pompe circulation EI120S",
                score=90,
                raw={"specifications": {"fire_rating": "EI120S", "flow_rate": "1000 m3/h"}},
            )
        ],
    )

    response = chat.build_recommendation_response(
        ChatRecommendationRequest(message="pompe circulation EI120S", session_id="local-session")
    )

    assert response["context_used"] is True
    assert "11090510" not in str(messages[-1]["metadata"])
    assert local.calls


def test_local_diagram_generation_prompt_and_exports(monkeypatch, tmp_path):
    class FakeCode:
        def generate(self, prompt: str, **kwargs):
            assert kwargs["temperature"] == 0.1
            assert "A4" in prompt
            return "flowchart LR\n  A[Upload] --> B[Validation]"

    monkeypatch.setattr(generator, "build_code_service", lambda: FakeCode())
    monkeypatch.setattr(generator, "exports_root", lambda: tmp_path)
    monkeypatch.setattr(
        generator,
        "settings",
        SimpleNamespace(local_code_model="qwen2.5-coder:7b"),
    )

    result = generator.generate_a4_diagram("upload to validation", title="Quality")

    assert result["source"].startswith("flowchart LR")
    assert result["source_path"].endswith(".mmd")
    assert (tmp_path / "a4-diagrams").exists()


def test_local_embedding_call_is_used_for_reindex(monkeypatch):
    calls = []
    monkeypatch.setattr(
        maintenance.repo_unified,
        "list_products_for_indexing",
        lambda **kwargs: [{"product_id": "p1", "designation": "Pompe", "specifications": {}}],
    )
    monkeypatch.setattr(maintenance, "build_embedding_provider", lambda: (lambda text: calls.append(text) or [0.1, 0.2], "bge-m3"))
    monkeypatch.setattr(maintenance.product_index, "refresh_product", lambda product_id, **kwargs: kwargs["embedding_provider"]("Pompe") or {"id": product_id})

    result = maintenance.rebuild_product_search_index(dry_run=False, clear_existing=False)

    assert result["products_indexed"] == 1
    assert calls == ["Pompe"]

