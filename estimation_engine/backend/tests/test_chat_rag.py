from app.api import chat
from app.search.schemas import ChatRecommendationRequest, ProductSearchResult


def test_chat_rag_flow_persists_and_uses_grounded_products(monkeypatch):
    messages = []

    monkeypatch.setattr(
        chat.repo_unified,
        "create_chat_session",
        lambda **kwargs: {"id": kwargs.get("session_id") or "s1"},
    )
    monkeypatch.setattr(
        chat.repo_unified,
        "add_chat_message",
        lambda **kwargs: messages.append(kwargs) or {"id": f"m{len(messages)}", **kwargs},
    )
    monkeypatch.setattr(
        chat.product_search,
        "match_requirement",
        lambda *args, **kwargs: [
            ProductSearchResult(
                product_id="p1",
                supplier_id="sup1",
                designation="Pompe de relevage",
                supplier_name="Supplier",
                score=77.0,
                match_reasons=["normalized token match"],
            )
        ],
    )

    response = chat.build_recommendation_response(
        ChatRecommendationRequest(message="Je cherche une pompe de relevage", session_id="s1")
    )

    assert response["session_id"] == "s1"
    assert response["context_used"] is True
    assert response["matched_products"][0]["product_id"] == "p1"
    assert "Pompe de relevage" in response["reply"]
    assert [message["role"] for message in messages] == ["user", "assistant"]

