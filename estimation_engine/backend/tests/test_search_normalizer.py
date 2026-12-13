from app.search.normalizer import normalize_search_text, search_tokens


def test_normalize_search_text_strips_accents_and_punctuation():
    text = "Pompes à chaleur - d'incendie Ø50, 2 unités, 12 m²"

    normalized = normalize_search_text(text)

    assert "pompe" in normalized
    assert "chaleur" in normalized
    assert "incendie" in normalized
    assert "dn" in normalized
    assert "50" in normalized
    assert "2" in normalized
    assert "u" in normalized
    assert "m2" in normalized


def test_normalize_pluralish_french_product_names():
    assert normalize_search_text("Vannes motorisées") == "vanne motorise"
    assert normalize_search_text("Tubes PVC pression") == "tube pvc pression"


def test_search_tokens_preserve_useful_numbers():
    tokens = search_tokens("CTA 2500 m3/h - filtre G4")

    assert "cta" in tokens
    assert "2500" in tokens
    assert "m3" in tokens
    assert "h" in tokens
    assert "g4" in tokens

