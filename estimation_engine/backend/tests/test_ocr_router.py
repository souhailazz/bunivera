from pathlib import Path

from app.extractors.ocr_router import complex_mixed_pages, route_pages


def test_native_preserved_and_mixed_page_routed():
    pages, meta = route_pages(Path("sample.pdf"), ["A" * 100, ""],
                              surya_page=lambda _path, page: "B" * 100)
    assert pages == ["A" * 100, "B" * 100]
    assert meta["ocr_route"][0]["page"] == 2


def test_ocria_disabled_by_default():
    pages, meta = route_pages(Path("sample.pdf"), [""],
                              ocria_page=lambda *_: "X" * 100,
                              surya_page=lambda *_: "Y" * 100)
    assert pages == ["Y" * 100]
    assert meta["ocr_route"][0]["engine"] == "surya"


def test_blank_ocria_uses_surya():
    pages, meta = route_pages(Path("sample.pdf"), [""], ocria_enabled=True,
                              ocria_page=lambda *_: "", surya_page=lambda *_: "Z" * 100)
    assert pages == ["Z" * 100]
    assert meta["ocr_route"][0]["ocria_reason"] == "insufficient_text"


def test_price_text_requires_fallback_review():
    pages, meta = route_pages(Path("sample.pdf"), [""], ocria_enabled=True,
                              ocria_page=lambda *_: "Prix unitaire " + "1" * 100,
                              surya_page=lambda *_: "Prix unitaire " + "2" * 100)
    assert pages[0].endswith("2" * 100)
    assert meta["review_required"]
    assert meta["ocr_route"][0]["high_risk"]


def test_failed_engines_mark_review():
    def fail(*_args):
        raise RuntimeError("offline")
    pages, meta = route_pages(Path("sample.pdf"), [""], ocria_enabled=True,
                              ocria_page=fail, surya_page=fail)
    assert pages == [""]
    assert meta["ocr_route"][0]["review_required"]
    assert meta["ocr_route"][0]["surya_reason"] == "RuntimeError"


def test_long_mixed_table_page_keeps_native_and_records_fallback():
    native = "Prix unitaire quantité " + "native text " * 15
    pages, meta = route_pages(Path("sample.pdf"), [native], high_risk_pages={1},
                              ocria_enabled=True, ocria_page=lambda *_: "OCRia text " * 20,
                              surya_page=lambda *_: "Surya text " * 20)
    assert pages[0] == native
    assert meta["ocr_route"][0]["reason"] == "complex_mixed_table"
    assert meta["ocr_route"][0]["ocria_reason"] == "critical_table_or_price_terms"
    assert meta["ocr_route"][0]["candidate_engine"] == "surya"
    assert meta["ocr_route"][0]["decision"] == "retain_native_pending_review"
    assert meta["ocr_attempted"] is True
    assert meta["ocr_used"] is False


def test_complex_mixed_page_detection(tmp_path):
    import io
    import fitz
    from PIL import Image

    image = io.BytesIO()
    Image.new("RGB", (10, 10), "white").save(image, format="PNG")
    path = tmp_path / "mixed.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((40, 40), "Prix unitaire quantité " + "A " * 50)
    page.insert_image(fitz.Rect(40, 60, 60, 80), stream=image.getvalue())
    pdf.save(path)
    pdf.close()
    assert complex_mixed_pages(path, ["Prix unitaire quantité " + "A " * 50]) == {1}


def test_ocria_adapter_stages_long_windows_path(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.extractors import local_ocr

    seen = {}
    def fake_copy(_source, destination):
        destination.write_bytes(b"pdf")
        seen["staged"] = destination
    def fake_run(command, **_kwargs):
        seen["input"] = Path(command[2])
        Path(command[command.index("--output") + 1]).write_text(
            json.dumps({"pages": [{"page": 1, "text": "verified output"}]}), encoding="utf-8")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(local_ocr.shutil, "copyfile", fake_copy)
    monkeypatch.setattr(local_ocr.subprocess, "run", fake_run)
    assert local_ocr.ocria_page(Path("x" * 241 + ".pdf"), 1) == "verified output"
    assert seen["input"] == seen["staged"]
