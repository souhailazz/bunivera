from app.search import product_search
from app.search.schemas import ProductSearchResult


def test_search_products_can_include_historical_quote_rates(monkeypatch):
    monkeypatch.setattr(product_search.alias_memory, "get_aliases", lambda *args, **kwargs: [])

    def fake_candidates(_query, **kwargs):
        assert kwargs["include_historical_quotes"] is True
        return [{
            "product_id": "historical_quote:line-1",
            "designation": "Béton de propreté",
            "unite": "m3",
            "prix_unitaire_ht": 850,
            "devise": "MAD",
            "source_type": "historical_quote",
            "price_type": "historical_quote_ht",
            "source_file": "quote-2026.xlsx",
        }]

    monkeypatch.setattr(product_search.repo_unified, "search_product_candidates", fake_candidates)

    results = product_search.search_products(
        "Béton de propreté",
        supplier_only=True,
        include_historical_quotes=True,
        limit=5,
    )

    assert len(results) == 1
    assert results[0].source_type == "historical_quote"
    assert results[0].price == 850
    assert results[0].raw["price_type"] == "historical_quote_ht"


def test_match_requirement_retries_with_technical_boq_suffix(monkeypatch):
    calls = []

    def fake_search(query, **_kwargs):
        calls.append(query)
        if query.startswith("Connecteur RJ45"):
            return [
                ProductSearchResult(
                    product_id="exact-connector",
                    supplier_id="supplier-1",
                    designation="Connecteur RJ45 CAT6A blindé",
                    unit="u",
                    price=38.15,
                    currency="MAD",
                    score=55.0,
                )
            ]
        return [
            ProductSearchResult(
                product_id="weak-result",
                supplier_id="supplier-1",
                designation="Produit générique",
                unit="u",
                price=10.0,
                currency="MAD",
                score=12.0,
            )
        ]

    monkeypatch.setattr(product_search, "search_products", fake_search)

    results = product_search.match_requirement(
        {
            "designation": "PRECABLAGE VDI . Connecteur RJ45 cat 6A blindé",
            "unit": "u",
        },
        limit=5,
        supplier_only=True,
        include_unit=False,
    )

    assert len(calls) == 2
    assert calls[1] == "Connecteur RJ45 cat 6A blindé"
    assert results[0].product_id == "exact-connector"
    assert results[0].score == 55.0


def test_match_requirement_keeps_best_result_when_full_and_focus_queries_overlap(monkeypatch):
    def fake_search(query, **_kwargs):
        return [
            ProductSearchResult(
                product_id="p1",
                supplier_id="s1",
                designation="Câble CAT6A",
                score=20.0 if "." in query else 45.0,
            )
        ]

    monkeypatch.setattr(product_search, "search_products", fake_search)

    results = product_search.match_requirement(
        {"designation": "VDI . Câble CAT6A", "unit": "m"},
        limit=5,
        supplier_only=True,
        include_unit=False,
    )

    assert len(results) == 1
    assert results[0].score == 45.0


def test_match_requirement_uses_product_suffix_when_prefix_has_another_family(monkeypatch):
    calls = []

    def fake_search(query, **_kwargs):
        calls.append(query)
        if query == "Tube rigide isolant apparent":
            return [
                ProductSearchResult(
                    product_id="tube-product",
                    supplier_id="supplier-1",
                    designation="Tube rigide isolant apparent",
                    unit="m",
                    price=12.0,
                    currency="MAD",
                    score=45.0,
                )
            ]
        return [
            ProductSearchResult(
                product_id="rj45-product",
                supplier_id="supplier-1",
                designation="Prise RJ45 CAT6A",
                unit="u",
                price=38.0,
                currency="MAD",
                score=60.0,
            )
        ]

    monkeypatch.setattr(product_search, "search_products", fake_search)

    results = product_search.match_requirement(
        {
            "designation": "Distribution prise RJ45 VDI . Tube rigide isolant apparent",
            "unit": "m",
        },
        limit=5,
        supplier_only=True,
        include_unit=False,
    )

    assert calls == [
        "Distribution prise RJ45 VDI . Tube rigide isolant apparent",
        "Tube rigide isolant apparent",
    ]
    assert results[0].product_id == "tube-product"
