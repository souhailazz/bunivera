from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.search import router
from app.search.schemas import ProductSearchResult


def test_product_search_api_basic_flow(monkeypatch):
    captured = {}

    def fake_search_products(*args, **kwargs):
        captured.update(kwargs)
        return [
            ProductSearchResult(
                product_id="p1",
                supplier_id="s1",
                designation="Pompe de relevage",
                supplier_name="Supplier",
                score=88.0,
                match_reasons=["exact normalized match"],
            )
        ]

    monkeypatch.setattr("app.api.search.product_search.search_products", fake_search_products)
    app = FastAPI()
    app.include_router(router, prefix="/search")

    response = TestClient(app).get("/search/products", params={"query": "pompe relevage"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    assert payload["items"][0]["product_id"] == "p1"
    assert payload["items"][0]["match_reasons"] == ["exact normalized match"]
    assert captured["supplier_only"] is True
    assert captured["include_historical_quotes"] is False


def test_product_search_api_can_explicitly_request_mixed_diagnostic_search(monkeypatch):
    captured = {}

    def fake_search_products(*args, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("app.api.search.product_search.search_products", fake_search_products)
    app = FastAPI()
    app.include_router(router, prefix="/search")

    response = TestClient(app).get(
        "/search/products",
        params={
            "query": "pompe relevage",
            "supplier_only": "false",
            "include_historical_quotes": "true",
        },
    )

    assert response.status_code == 200
    assert captured["supplier_only"] is False
    assert captured["include_historical_quotes"] is True
    assert response.json()["supplier_only"] is False


def test_reindex_api_dry_run_returns_quality_counts(monkeypatch):
    def fake_reindex(**kwargs):
        assert kwargs["dry_run"] is True
        assert kwargs["clear_existing"] is True
        return {
            "dry_run": True,
            "clear_existing": True,
            "products_scanned": 3,
            "embeddings_deleted": 2,
            "products_indexed": 0,
            "specs_accepted": 4,
            "specs_rejected": 5,
            "aliases_skipped": 0,
            "warnings": ["Dry run only: 3 products would be reindexed."],
        }

    monkeypatch.setattr("app.api.search.purge_or_replace_polluted_embeddings", fake_reindex)
    app = FastAPI()
    app.include_router(router, prefix="/search")

    response = TestClient(app).post("/search/reindex?dry_run=true&clear_existing=true")

    assert response.status_code == 200
    payload = response.json()
    assert payload["products_scanned"] == 3
    assert payload["products_indexed"] == 0
    assert payload["specs_rejected"] == 5
