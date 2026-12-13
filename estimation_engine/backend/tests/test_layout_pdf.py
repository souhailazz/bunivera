from dataclasses import replace
from pathlib import Path

from app.extractors.pdf import layout_ai


def test_layout_enrichment_failure_preserves_native_pdf_extraction(monkeypatch, tmp_path):
    source = tmp_path / "structured.pdf"
    source.write_bytes(b"%PDF-test")

    monkeypatch.setattr(
        layout_ai,
        "settings",
        replace(layout_ai.settings, layoutlmv3_enabled=True),
    )
    monkeypatch.setattr(
        layout_ai,
        "_analyze_layout",
        lambda _path: (_ for _ in ()).throw(ModuleNotFoundError("No module named 'transformers'")),
    )
    monkeypatch.setattr(
        layout_ai,
        "extract_devise_pdf",
        lambda _path, **_kwargs: {
            "devis": {"currency": "MAD"},
            "lignes": [{"designation": "Native row", "quantity": 1}],
        },
    )

    result = layout_ai.extract_layout_pdf(Path(source))

    assert result["lignes"][0]["designation"] == "Native row"
    assert result["extractor"]["name"] == "layoutlmv3_pdf"
    assert result["extractor"]["gpu_used"] is False
    assert result["extractor"]["layout_available"] is False
    assert result["extractor"]["layout_error"] == "optional_dependency_missing"
