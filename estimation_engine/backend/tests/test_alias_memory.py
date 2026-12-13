from app.search import alias_memory


def test_record_alias_normalizes_queries(monkeypatch):
    seen = {}

    def fake_upsert(**kwargs):
        seen.update(kwargs)
        return {"id": "a1", **kwargs, "hit_count": 1}

    monkeypatch.setattr(alias_memory.repo_unified, "upsert_search_alias", fake_upsert)

    alias = alias_memory.record_alias(
        failed_query="pompe à chaler",
        successful_query="pompe a chaleur",
        product_id="p1",
    )

    assert alias["id"] == "a1"
    assert seen["normalized_failed_query"] == "pompe a chaler"
    assert seen["normalized_successful_query"] == "pompe a chaleur"


def test_alias_boosts_include_product_and_supplier():
    boosts = alias_memory.alias_boosts(
        [{"product_id": "p1", "supplier_id": "s1", "hit_count": 3}]
    )

    assert boosts["product:p1"] > boosts["supplier:s1"]
    assert boosts["product:p1"] > 14


def test_alias_rejects_noise_and_phone_numbers(monkeypatch):
    called = False

    def fake_upsert(**kwargs):
        nonlocal called
        called = True
        return kwargs

    monkeypatch.setattr(alias_memory.repo_unified, "upsert_search_alias", fake_upsert)

    try:
        alias_memory.record_alias(failed_query="05 22 35 21 40", successful_query="copie")
    except ValueError:
        pass
    else:
        raise AssertionError("expected noisy alias to be rejected")

    assert called is False
